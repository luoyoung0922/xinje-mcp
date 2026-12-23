"""Build a new instruction-form project from a verified, empty 3.8 project."""

from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET

MAIN = "plc1/ladmodules.xmd"
LEGACY = "plc1/ladnodes_instlist.xmd"


def read_archive(path):
    if Path(path).stat().st_size > 32 * 1024 * 1024:
        raise ValueError("工程文件过大")
    with ZipFile(path) as z:
        entries = z.infolist()
        names = [i.filename.casefold() for i in entries]
        if (
            len(set(names)) != len(names)
            or len(names) > 2000
            or sum(i.file_size for i in entries) > 64 * 1024 * 1024
            or any(i.flag_bits & 1 for i in entries)
        ):
            raise ValueError("工程体积或格式不支持")
        return {i.filename: z.read(i) for i in entries}


def xml(content):
    if b"<!" in content.upper() or b"\x00" in content:
        raise ValueError("XML 格式不支持")
    return ET.fromstring(content)


def ladder_parts(files):
    info = xml(files["prjinfo.xmd"])
    if (
        info.findtext("FileVersion") != "5"
        or info.findtext("PLCCount") != "1"
        or info.findtext("PLCNames/string") != "PLC1"
        or not info.findtext("XDPProVer", "").startswith("3.8.0b")
    ):
        raise ValueError("仅支持 XDPPro 3.8.0b、单 PLC1、格式 5")
    root = xml(files[MAIN])
    modules = root.findall("LadModuleInfos/LadModuleInfo")
    if len(modules) != 1 or modules[0].findtext("ID") != "1" or modules[0].findtext("Caption") != "梯形图":
        raise ValueError("仅支持单个名为梯形图的主模块")
    legacy = xml(files[LEGACY])
    return [(MAIN, root, modules[0]), (LEGACY, legacy, legacy)]


def make_copy(snapshot, output, lines):
    files = read_archive(snapshot)
    for key, root, target in ladder_parts(files):
        nodes = target.find("LadNodes")
        if (
            nodes is None
            or target.findtext("LadNodes_InstList") not in ("true", "false")
            or target.find("InstList") is None
            or (target.findtext("InstList") or "").strip()
            or target.findall("InstDataZoneList/*")
            or any(
                el.tag not in ("CurRowIndex", "CurColIndex")
                and (len(el) or (el.text or "").strip() or el.attrib)
                for el in nodes
            )
        ):
            raise ValueError("工程存在逻辑或无法确认空白，已拒绝覆盖")
        target.find("LadNodes_InstList").text = "false"
        target.find("InstList").text = "\r\n".join(lines) + "\r\n"
        files[key] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with ZipFile(snapshot) as z, ZipFile(output, "x") as dest:
        dest.comment = z.comment
        for entry in z.infolist():
            dest.writestr(entry, files[entry.filename])
    check = read_archive(output)
    if check != files:
        raise ValueError("写入后工程数据不一致")
    for _, _, target in ladder_parts(check):
        if target.findtext("InstList").splitlines() != lines:
            raise ValueError("指令表回读失败")


def verify_ladder(path):
    parts = ladder_parts(read_archive(path))
    target = parts[0][2]
    if target.findtext("LadNodes_InstList") != "true" or not (
        (target.findtext("LadNodes/CompressLadNodes") or "").strip() or target.findall("LadNodes/LadNodesArr/*")
    ):
        raise ValueError("未确认转换后的梯形图")
