"""Offline project workflow. Never invokes XDPPro or a user-supplied executable."""

import json
from pathlib import Path
from collections import defaultdict
import projects as p
import logic as lg


def cross_reference(path, addresses):
    info = p.read(path)
    lim = lg.limits(info["model"])
    refs = defaultdict(lambda: dict(read=[], write=[]))
    skipped = []
    for mod in info["modules"]:
        if mod["il"] is None or "unsupported" in mod:
            skipped.append(mod["id"])
            continue
        if not mod["il"].strip():
            continue
        for i, n in enumerate(lg.parse(mod["il"], info["model"]), 1):
            loc = dict(
                module=mod["id"],
                network=i,
                op=n.op,
                scope=n.scope,
                comment=mod["network_comments"].get(str(i), n.comment),
            )
            for field, group in [("read", n.reads), ("write", n.writes)]:
                for key in group:
                    refs[key][field].append(loc)
    all_keys = sorted(refs, key=lg.split) if not addresses else [lg.addr(x, lim) for x in addresses]
    if len(all_keys) > 2000 or sum(len(refs[a][k]) for a in all_keys for k in ("read", "write")) > 12000:
        raise ValueError("引用过多，请指定 addresses 筛选")
    return dict(
        model=info["model"],
        sha256=info["sha256"],
        skipped_modules=skipped,
        other_sources=info["other_sources"],
        pous_excluded=info["pous"]["occupied"],
        references={k: dict(comment=info["comments"].get(k, ""), **refs[k]) for k in all_keys},
        multiple_module_writers=[k for k in all_keys if len({a["module"] for a in refs[k]["write"]}) > 1],
    )


def module_source(path, module, revision):
    info = p.read(path)
    if revision and info["sha256"] != revision:
        raise ValueError("工程版本已变化")
    mod = next((m for m in info["modules"] if m["id"] == module), None)
    if not mod or not mod["il"]:
        raise ValueError("模块不存在、为空或无法无损解析")
    return info, mod["il"]


def bundle(source, language, model, comments, scans, scan_ms, interlocks, signals, create_project):
    from api import translate_program, simulate_il

    src = translate_program(source, language, model=model)
    il = src["il"]
    if not src["analysis"]["ok"]:
        raise ValueError("多重写入冲突，未创建文件")
    if not scans and (signals or interlocks or scans == []):
        raise ValueError("需要非空扫描场景")
    if comments and not create_project:
        raise ValueError("写入软元件注释需启用 create_project")
    if scans and len(scans) > 10000:
        raise ValueError("导出对照最多 10000 拍")

    def run(body):
        return simulate_il(
            body,
            scans,
            scan_ms=scan_ms,
            model=model,
            interlocks=interlocks,
            trace_limit=len(scans),
            wave_signals=signals,
        )

    data = {}
    if scans:
        sim = run(il)
        if not sim["ok"]:
            return dict(
                ok=False, created=False, violations=sim["violations"], violation_count=sim["violation_count"]
            )
        if "svg" in sim:
            data["Timing.svg"] = sim.pop("svg")
        data["Scans.json"] = json.dumps(
            dict(scan_ms=scan_ms, scans=scans, interlocks=interlocks, result=sim), ensure_ascii=False
        )
    if language == "SFC":
        data["Steps.svg"] = src["sfc_svg"]
        data["Steps.sfc.json"] = source
    data["Original." + language.lower() + ".txt"] = source
    data["Program.il"] = il
    omitted = {}
    checked = []
    for lang, ext in [("LD", "ld.json"), ("FBD", "fbd.json"), ("ST", "st"), ("C", "c")]:
        try:
            converted = translate_program(il, "IL", lang, model)
            back = translate_program(converted["source"], lang, "IL", model)
            if not back["analysis"]["ok"]:
                raise ValueError("回读后存在写入冲突")
            if scans:
                result = run(back["il"])
                if result["trace"] != sim["trace"] or not result["ok"]:
                    raise ValueError("回读轨迹有差异")
        except (ValueError, RecursionError) as err:
            omitted[lang] = str(err)
            continue
        checked.append(lang)
        data["Program." + ext] = converted["source"]
        if "svg" in converted:
            data[lang + ".svg"] = converted["svg"]
    project = None
    if create_project:
        project = p.build(model=model, il=il, comments=comments)
        info, body = module_source(project["output"], 1, project["sha256"])
        if lg.text(lg.parse(body, model), False) != lg.text(lg.parse(il, model), False):
            raise ValueError("工程回读不一致")
        for a, v in (comments or {}).items():
            if info["comments"].get(lg.addr(a, lg.limits(model)), "") != v:
                raise ValueError("工程注释回读不一致")
        folder = Path(project["output"]).parent
    else:
        import uuid

        folder = p.JOBS / uuid.uuid4().hex
        folder.mkdir(parents=True)
    files = {}
    for name, content in data.items():
        dest = folder / name
        with dest.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(content)
        files[name] = str(dest)
    result = dict(
        ok=not omitted,
        created=True,
        folder=str(folder),
        model=model,
        language=language,
        files=files,
        project=project,
        project_readback=bool(project),
        roundtrip=checked,
        omitted=omitted,
        scans_compared=len(scans or []),
        analysis=src["analysis"],
        sequence_warnings=src.get("sequence_warnings", []),
        note="内部子集解析器回读。未运行输入源码、厂商编译器或真实 PLC。省略项请查看 omitted。",
    )
    from report import page

    report_path = folder / "Preview.html"
    report_path.write_text(page(data, result), "utf8")
    files["Preview.html"] = str(report_path)
    (folder / "Manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf8")
    return result
