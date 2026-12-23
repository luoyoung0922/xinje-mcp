"""Unprotected ST function block source in XDPPro 3.8.0b SerialPOU v1."""

from pathlib import Path
import re
from xml.etree import ElementTree as ET
from xdp_editor.project import xml
from structured import body_to_il
from logic import inspect

KEY = "plc1/poulist.xmd"
SAMPLE = Path(__file__).with_name("templates") / "st_block.xml"


def plain(el):
    return (
        el.tag == "POUInfo"
        and el.findtext("Language") == "ST"
        and el.findtext("EncryptInfo/IsEncrypt") == "false"
        and el.find("SourceCode") is not None
        and not len(el.find("SourceCode"))
    )


def summary(files):
    if not files.get(KEY):
        return dict(occupied=False, st=[], other=0, protected=0)
    root = xml(files[KEY])
    if root.tag != "SerialPOU" or root.findtext("Version") != "1":
        return dict(occupied=True, st=[], unknown=True)
    st = []
    protected = len(root.findall("EncryPOUList/*"))
    other = len(root.findall("POUList/*"))
    for item in root.findall("STPOUList/*"):
        if not plain(item):
            protected += 1
            continue
        entry = dict(
            name=item.findtext("Name"), id=item.findtext("ID"), type=item.findtext("Type"), language="ST"
        )
        source = item.findtext("SourceCode", "")
        if len(source) <= 131072:
            entry["source"] = source
        else:
            entry["omitted"] = "源码过长"
        st.append(entry)
    unknown = any(x.tag not in ("Version", "POUList", "STPOUList", "EncryPOUList") for x in root)
    return dict(
        occupied=bool(st or other or protected or unknown),
        st=st,
        other=other,
        protected=protected,
        unknown=unknown,
    )


def modify(files, model, name, source, operation):
    if model != "XDH-60A32":
        raise ValueError("当前仅有 XDH-60A32 的 ST 功能块结构样本")
    if not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,30}", name) or re.fullmatch("[A-Za-z]+[0-9]+", name):
        raise ValueError("请使用独立的英文功能块名，避免软元件地址")
    if operation not in ("create", "replace"):
        raise ValueError("请选择 create 或 replace")
    if not 1 <= len(source) <= 65536 or re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f]|\b(?:PROGRAM|FUNCTION_BLOCK|END_FUNCTION_BLOCK|VAR|END_VAR)\b",
        source,
        re.I,
    ):
        raise ValueError("只接受 ST 语句体")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    il = body_to_il("ST", source, model)
    analysis = inspect(il, model)
    if not analysis["ok"]:
        raise ValueError("ST 语句体存在多处写入冲突")
    info = summary(files)
    if not files.get(KEY) or info.get("unknown") or info["protected"] or info["other"]:
        raise ValueError("仅支持明文 ST 功能块工程，无其他类型或受保护的 POU")
    root = xml(files[KEY])
    sample = xml(SAMPLE.read_bytes())
    if operation == "create":
        if info["occupied"]:
            raise ValueError("仅可在无 POU 的工程新建首个 ST 功能块")
        if root.find("STPOUList") is None:
            if [el.tag for el in root] != ["Version", "POUList", "EncryPOUList"]:
                raise ValueError("未知 POU 列表结构")
            root.insert(2, ET.Element("STPOUList"))
        item = sample.find("STPOUList/POUInfo")
        item.find("Name").text = name
        root.find("STPOUList").append(item)
    else:
        matched = [el for el in root.findall("STPOUList/POUInfo") if el.findtext("Name") == name]
        if len(matched) != 1:
            raise ValueError("需指定唯一的已有 ST 功能块")
        item = matched[0]
        if (
            not plain(item)
            or item.findtext("Type") != "FunctionBlock"
            or item.findtext("IsInternalEnable") != "false"
        ):
            raise ValueError("不支持该功能块结构")
        for k in ("ParamVars", "ResultCode", "MarkerList"):
            el = item.find(k)
            if el is None or len(el) or (el.text or "").strip() or el.attrib:
                raise ValueError("仅可更新无参数、无编译缓存、无标记的功能块源码")
    item.find("SourceCode").text = source
    files[KEY] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return dict(
        operation=operation,
        name=name,
        source=source,
        analysis=analysis,
        il_preview=il,
        note="仅将 ST 语句体保存为工程中的功能块源码。未编译，未创建实例或主程序调用。IL 仅供独立仿真。",
    )
