"""Versioned offline edits. Never replace the input file."""

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from copy import deepcopy
import hashlib, json, difflib, re, uuid
from logic import parse, text, inspect, addr, limits
from xdp_editor.project import xml, read_archive, MAIN, LEGACY

HOME = Path(__file__).resolve().parent
JOBS = HOME / "editor_jobs"
TEMPLATES = HOME / "templates"
REG = "plc1/regcomment.xmd"


def digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def local(path):
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("只读取本机文件")
    p = Path(path).resolve(strict=True)
    if (
        p.suffix.lower() not in (".xdp", ".bak")
        or not p.is_file()
        or str(p).startswith("\\\\")
        or p.stat().st_size > 32 * 1024**2
    ):
        raise ValueError("需要本机 xdp 或 bak 文件")
    return p


def tags(files):
    root = xml(files[REG])
    result = {}
    for x in root.findall("RegComments/RegComment"):
        result[x.findtext("RegName")] = x.findtext("Comment", "")
    for line in root.findtext("CompressRegComments", "").splitlines():
        if line.strip():
            key, sep, value = line.partition(":")
            if not sep:
                raise ValueError("无法无损读取多行注释")
            result[key] = value
    return result


def load(path):
    p = local(path)
    rev = digest(p)
    f = read_archive(p)
    if digest(p) != rev:
        raise ValueError("工程正在变化")
    info = xml(f["prjinfo.xmd"])
    if (
        info.findtext("FileVersion") != "5"
        or info.findtext("PLCCount") != "1"
        or info.findtext("PLCNames/string") != "PLC1"
    ):
        raise ValueError("仅支持格式 5 的单 PLC1 工程")
    model = xml(f["plc1/plcinfo.xmd"]).findtext("VerInfo/SelInfo/ModelName")
    root = xml(f[MAIN])
    mods = root.findall("LadModuleInfos/LadModuleInfo")
    if not mods or len({m.findtext("ID") for m in mods}) != len(mods):
        raise ValueError("模块 ID 缺失或重复")
    return p, rev, f, model, root, mods


def get_module(mods, key):
    m = next((m for m in mods if m.findtext("ID") == str(key)), None)
    if m is None:
        raise ValueError("模块不存在")
    return m


def nodes_info(m):
    nodes = m.find("LadNodes")
    if nodes is None:
        raise ValueError("缺少节点列表")
    return nodes, any(
        (v.text or "").strip() or len(v) or v.attrib
        for v in nodes
        if v.tag not in ("CurRowIndex", "CurColIndex")
    )


def get_il(m, rev):
    flag = m.findtext("LadNodes_InstList")
    if flag == "false":
        return m.findtext("InstList", "")
    if flag != "true":
        raise ValueError("未知的程序存储模式")
    nodes, used = nodes_info(m)
    if not used and not m.findtext("InstList", "").strip():
        return ""
    if m.findtext("ID") == "1":
        for file in (JOBS / "verified" / f"{rev}.json",):
            if file.is_file():
                source = json.loads(file.read_text("utf8")).get(rev)
                if source:
                    return source
    # Decode simple chains and seal-in networks only.
    if any(
        len(el) or (el.text or "").strip()
        for el in nodes
        if el.tag not in ("CurRowIndex", "CurColIndex", "CompressLines", "CompressLadNodes")
    ):
        return None
    from ladder_decode import decode

    return decode(nodes)


def notes_path(p):
    return p.with_name(p.name + ".notes.json")


def read_notes(p, h):
    side = notes_path(p)
    if not side.exists():
        return {}
    if side.is_symlink() or side.stat().st_size > 4 * 1024**2:
        raise ValueError("梯级注释文件异常")
    data = json.loads(side.read_text("utf8"))
    if data["sha256"] != h:
        raise ValueError("工程与配套梯级注释版本不同，请核对 .notes.json")
    return data["modules"]


def save_notes(p, h, modules):
    payload = json.dumps({"sha256": h, "modules": modules}, ensure_ascii=False, indent=2).encode("utf8")
    if len(payload) > 4 * 1024**2:
        raise ValueError("梯级注释过长")
    with notes_path(p).open("xb") as stream:
        stream.write(payload)


def annotate(il, model, notes):
    if not notes:
        return il
    if not il:
        raise ValueError("梯级注释无法匹配程序")
    ns = parse(il, model)
    for i, v in notes.items():
        if not i.isdecimal() or not 1 <= int(i) <= len(ns) or not isinstance(v, str) or not v.isprintable():
            raise ValueError("无效梯级注释")
        ns[int(i) - 1].comment = v
    return text(ns)


def read(path):
    import pou

    p, h, f, model, root, mods = load(path)
    notes = read_notes(p, h)
    details = []
    for m in mods:
        il = get_il(m, h)
        item = dict(
            id=int(m.findtext("ID")),
            name=m.findtext("Caption"),
            il=il,
            network_comments=notes.get(m.findtext("ID"), {}),
            representation="LD" if m.findtext("LadNodes_InstList") == "true" else "IL",
        )
        if il is None:
            item.update(
                raw_nodes=m.findtext("LadNodes/CompressLadNodes", "")[:60000],
                note="复杂梯形图请通过 read_current_program 回读，不猜测支路",
            )
        elif il:
            try:
                item["analysis"] = inspect(il, model)
                item["annotated_il"] = annotate(il, model, item["network_comments"])
            except ValueError as error:
                item["unsupported"] = str(error)
        details.append(item)
    return dict(
        path=str(p),
        sha256=h,
        model=model,
        modules=details,
        comments=tags(f),
        pous=pou.summary(f),
        other_sources=[k for k in f if k.lower().endswith((".c", ".h", ".st", ".sfc", ".pou"))],
    )


def patch_il(il, changes, model):
    if len(changes) > 500:
        raise ValueError("一次最多 500 项变更")
    rows = parse(il, model) if il.strip() else []
    for req in changes:
        action = req["op"]
        pos = req.get("at", 1) - 1
        if action == "append":
            pos = len(rows)
            if rows and rows[-1].op == "END":
                pos -= 1
        if not 0 <= pos <= len(rows) or (action not in ("insert", "append") and pos == len(rows)):
            raise ValueError("梯级序号越界，序号从 1 起")
        if action == "delete":
            rows.pop(pos)
        elif action == "comment":
            msg = req["text"]
            if not isinstance(msg, str) or len(msg) > 512 or len(msg.splitlines()) > 1:
                raise ValueError("梯级注释只允许一行")
            rows[pos].comment = msg
        elif action in ("insert", "append", "replace"):
            new = parse(req["il"], model)
            rows[pos : pos + int(action == "replace")] = new
        else:
            raise ValueError("未知编辑操作")
    after = text(rows)
    if after:
        parse(after, model)
    return after


def update_target(t, il, model):
    if t.find("InstList") is None or t.find("LadNodes_InstList") is None or t.findall("InstDataZoneList/*"):
        raise ValueError("模块结构不支持无损转换")
    t.find("LadNodes_InstList").text = "false"
    t.find("InstList").text = ("\r\n".join(text(parse(il, model), False).splitlines()) + "\r\n") if il else ""
    nodes = t.find("LadNodes")
    for child in nodes:
        if child.tag not in (
            "CurRowIndex",
            "CurColIndex",
            "LadNodesLineArr",
            "LadNodesArr",
            "LadNodesExtendDataArr",
            "LadNodesInstExInfoArr",
            "CompressLines",
            "CompressLadNodes",
            "CompressExtendData",
        ):
            raise ValueError("未知的梯形图附加数据")
        child.clear()
        if child.tag in ("CurRowIndex", "CurColIndex"):
            child.text = "0"


def serialize(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def build(
    path=None,
    revision=None,
    model="XD1-10",
    module=1,
    il=None,
    edits=None,
    comments=None,
    new_module=None,
    st=None,
):
    if path and not revision:
        raise ValueError("修改工程前先 project_read，传入 sha256")
    if not path:
        limits(model)
        path = TEMPLATES / (model + ".xdp")
        if not path.is_file():
            raise ValueError("此机型缺少匹配空白工程模板，请用 register_template 导入")
    p, h, files, actual, root, mods = load(path)
    existing = read_notes(p, h)
    if revision and revision != h:
        raise ValueError("工程版本变化，拒绝执行")
    if not xml(files["prjinfo.xmd"]).findtext("XDPProVer", "").startswith("3.8.0b"):
        raise ValueError("仅写入 3.8.0b 工程")
    if actual != model:
        raise ValueError("工程机型为 " + str(actual) + "，需明确使用相同机型")
    if not revision and not p.is_relative_to(TEMPLATES):
        raise ValueError("模板目录异常")
    if il is not None and edits:
        raise ValueError("不能同时替换和增量编辑")
    if new_module:
        if not re.fullmatch(r"[\w一-龥]{1,32}", new_module) or any(
            m.findtext("Caption") == new_module for m in mods
        ):
            raise ValueError("模块名不合法或重复")
        module = max(int(m.findtext("ID")) for m in mods) + 1
        m = deepcopy(get_module(mods, 1))
        m.find("ID").text = str(module)
        m.find("Caption").text = new_module
        root.find("LadModuleInfos").append(m)
        before = ""
    else:
        m = get_module(mods, module)
        before = annotate(get_il(m, h), model, existing.get(str(module), {}))
    if before is None:
        raise ValueError("无法无损解析梯形图，请先在原窗口回读另存")
    if il is not None and not il.strip():
        raise ValueError("不能传入空字符串")
    if il is not None and before.strip():
        raise ValueError("已有程序请按梯级编辑，不能覆盖整个模块")
    if before.strip():
        parse(before, model)
    after = patch_il(before, edits, model) if edits else (il if il is not None else before)
    if after and not inspect(after, model)["ok"]:
        raise ValueError("请先处理多重写入冲突")
    if after and (edits or il is not None or new_module):
        mine = set(inspect(after, model)["written"])
        for other in mods:
            if other is m:
                continue
            body = get_il(other, h)
            if body is None:
                raise ValueError("存在无法检查地址的模块")
            if not body:
                continue
            common = mine & set(inspect(body, model)["written"])
            if common:
                raise ValueError("跨模块写入冲突 " + str(sorted(common)[:12]))
    labels = tags(files)
    if comments:
        for a, v in comments.items():
            a = addr(a, limits(model))
            if not isinstance(v, str) or len(v) > 128 or re.search(r"[\x00-\x1f]", v):
                raise ValueError("软元件注释最多 128 字且为单行")
            if v:
                labels[a] = v
            else:
                labels.pop(a, None)
        t = xml(files[REG])
        t.find("RegComments").clear()
        t.find("CompressRegComments").text = ""
        for a, v in labels.items():
            el = ET.SubElement(t.find("RegComments"), "RegComment")
            ET.SubElement(el, "RegName").text = a
            ET.SubElement(el, "Comment").text = v
        files[REG] = serialize(t)
    if edits or il is not None or new_module:
        update_target(m, after, model)
        files[MAIN] = serialize(root)
        if module == 1:
            legacy = xml(files[LEGACY])
            update_target(legacy, after, model)
            files[LEGACY] = serialize(legacy)
    if st:
        import pou

        st_result = pou.modify(files, model, **st)
    folder = JOBS / uuid.uuid4().hex
    folder.mkdir(parents=True)
    snap = folder / "before.xdp"
    dest = folder / "instructions.xdp"
    with snap.open("xb") as stream:
        stream.write(p.read_bytes())
    if digest(snap) != h:
        raise ValueError("制作快照时文件变化，已停止")
    if existing:
        save_notes(snap, h, existing)
    with ZipFile(snap) as z, ZipFile(dest, "x") as destzip:
        for en in z.infolist():
            destzip.writestr(en, files[en.filename])
        destzip.comment = z.comment
    if read_archive(dest) != files:
        raise ValueError("回读字节不一致")
    (folder / "networks.il").write_text(after, encoding="utf8")
    persisted = dict(existing)
    entries = {str(i): n.comment for i, n in enumerate(parse(after, model), 1) if n.comment} if after else {}
    if entries:
        persisted[str(module)] = entries
    else:
        persisted.pop(str(module), None)
    if persisted:
        save_notes(dest, digest(dest), persisted)
    report = dict(
        output=str(dest),
        snapshot=str(snap),
        before_sha256=h,
        sha256=digest(dest),
        module=module,
        model=model,
        diff="\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="")),
        network_notes=str(folder / "networks.il"),
        comments_file=str(notes_path(dest)) if persisted else None,
        snapshot_notes_sha256=digest(notes_path(snap)) if existing else None,
        vendor_checked=False,
    )
    if st:
        report["st"] = st_result
        if not any(
            x.get("name") == st["name"] and x.get("source") == st_result["source"]
            for x in read(dest)["pous"]["st"]
        ):
            raise ValueError("ST 源码回读不一致")
    (folder / "changes.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return report


def restore(output):
    path = local(output)
    directory = path.parent
    if directory.parent != JOBS or not re.fullmatch("[a-f0-9]{32}", directory.name):
        raise ValueError("只能恢复本 MCP 管理的快照")
    report = json.loads((directory / "changes.json").read_text("utf8"))
    snap = directory / "before.xdp"
    if digest(snap) != report["before_sha256"]:
        raise ValueError("快照已变动")
    if report.get("snapshot_notes_sha256") and digest(notes_path(snap)) != report["snapshot_notes_sha256"]:
        raise ValueError("快照注释已变动")
    restored = directory / ("restored-" + uuid.uuid4().hex + ".xdp")
    with restored.open("xb") as f:
        f.write(snap.read_bytes())
    if digest(restored) != report["before_sha256"]:
        raise ValueError("恢复校验失败")
    if report.get("snapshot_notes_sha256"):
        save_notes(restored, digest(restored), read_notes(snap, digest(restored)))
    return dict(restored=str(restored), sha256=digest(restored), original_untouched=True)


def register_template(path):
    import pou

    p, h, f, model, root, mods = load(path)
    limits(model)
    if (
        len(mods) != 1
        or pou.summary(f)["occupied"]
        or get_il(mods[0], h) != ""
        or get_il(xml(f[LEGACY]), h) != ""
        or not xml(f["prjinfo.xmd"]).findtext("XDPProVer", "").startswith("3.8.0b")
    ):
        raise ValueError("需要 3.8.0b 单模块空白梯形图")
    dest = TEMPLATES / (model + ".xdp")
    with dest.open("xb") as fp:
        fp.write(p.read_bytes())
    return dict(model=model, template=str(dest), sha256=digest(dest))
