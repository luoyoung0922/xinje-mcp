"""Opt-in handoff to the operator at the physical machine, never a headless PLC API."""

from pathlib import Path
import json, re, time, uuid
from projects import local, read, digest, JOBS
from xdp_editor import Editor
from live_edit import exclusive


def binding(e, direction, path):
    if direction not in ("upload", "download"):
        raise ValueError("方向不明确")
    p = local(path)
    if p.suffix.lower() != ".xdp":
        raise ValueError("需要已保存的 .xdp")
    state = e.inspect()
    if state["title"] != "信捷PLC编程工具软件 - " + str(p):
        raise ValueError("仅支持当前打开且已保存的工程")
    info = read(p)
    if state["model"] != "PLC1:" + info["model"]:
        raise ValueError("工程机型不符")
    if info["pous"]["occupied"] or info["other_sources"]:
        raise ValueError("存在未核实的 POU 或外部源码，不能准备传输")
    menu = e.native(e.menu())
    cmd = "上传用户程序" if direction == "upload" else "下载用户程序"
    for name in ("撤销", "重做", cmd):
        names = [n for n in menu if n["name"] == name and n["role"] == 12]
        if len(names) != 1 or bool(names[0]["state"] & 1) != (name != cmd):
            raise ValueError("请在独立已保存且未编辑的副本中核对命令可用性")
    if direction == "upload":
        if state["steps"] != "步数:0" or state["values"] or any(m["il"] != "" for m in info["modules"]):
            raise ValueError("读入 PLC 需要单独空白工程")
    else:
        if not info["modules"] or not all(m.get("analysis", {}).get("ok") for m in info["modules"]):
            raise ValueError("存在未核实或空模块，不能准备下载")
    status = [n["name"].strip() for n in e.native(e.named("statusStrip1")) if n["name"].strip()]
    return {
        "direction": direction,
        "menu": cmd,
        "path": str(p),
        "sha256": info["sha256"],
        "editor": state,
        "status": status,
        "device_identity_verified": False,
    }


def prepare(direction, path):
    with exclusive():
        e = Editor()
        if direction == "download":
            e.syntax()
        b = binding(e, direction, path)
        directory = JOBS / uuid.uuid4().hex
        directory.mkdir(parents=True)
        snapshot = directory / "before.xdp"
        with snapshot.open("xb") as f:
            f.write(local(path).read_bytes())
        if digest(snapshot) != b["sha256"]:
            raise ValueError("工程变化")
        plan = {"binding": b, "expires_at": time.time() + 300, "snapshot": str(snapshot)}
        ticket = directory / "operator.json"
        ticket.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf8")
        return dict(
            ticket=str(ticket),
            **plan,
            command_sent=False,
            note="仅创建任务单。现场人员在本机独立打开 Operator.cmd，核对实体目标和设备状态。任务单五分钟有效，仅可发起一次。",
        )


def operator():
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog

    root = tk.Tk()
    root.withdraw()
    selected = filedialog.askopenfilename(
        title="选择 MCP 本机操作单", initialdir=str(JOBS), filetypes=[("操作单", "operator.json")]
    )
    if not selected:
        return
    ticket = Path(selected).resolve()
    if (
        ticket.name != "operator.json"
        or ticket.parent.parent != JOBS
        or not re.fullmatch("[0-9a-f]{32}", ticket.parent.name)
    ):
        raise ValueError("任务单路径错误")
    data = json.loads(ticket.read_text("utf8"))
    b = data["binding"]
    direction = b["direction"]

    def check():
        if (
            not 0 < data["expires_at"] - time.time() <= 300
            or digest(ticket.parent / "before.xdp") != b["sha256"]
        ):
            raise ValueError("任务单失效或备份不符")
        e = Editor()
        if binding(e, direction, b["path"]) != b:
            raise ValueError("窗口、文件、机型或通讯显示已变化")
        return e

    with exclusive():
        check()
        name = (
            "软件 → PLC，可能停机或覆盖设备程序" if direction == "download" else "PLC → 软件，将读入到空白工程"
        )
        prompt = f"{name}\n{b['path']}\n{b['sha256']}\n{' / '.join(b['status'])}\n软件显示不能证明真实 PLC 身份。请在现场核对目标、备份、人员与设备状态；不确定请取消。\n仅在确认允许立即发起该操作时输入「{b['menu']}」。"
        if simpledialog.askstring("仅限现场授权操作员", prompt) != b["menu"]:
            return
        e = check()
        with (ticket.parent / "attempt.json").open("x", encoding="utf8") as f:
            json.dump(dict(at=time.time(), direction=direction, completion="unknown"), f)
        # Separate interactive entry only. Never operate confirmations, passwords, runtime control or retries.
        import subprocess

        exe = Path(__file__).parent / "xdp_editor" / "XdpOperator.exe"
        subprocess.run(
            [str(exe), str(e.menu()), str(e.pid), b["menu"], b["editor"]["title"]],
            check=True,
            timeout=90,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        messagebox.showinfo("已发起", "请在 XDPPro 检查结果，任务单不能证明传输完成。")


if __name__ == "__main__":
    try:
        operator()
    except Exception as exc:
        from tkinter import messagebox

        messagebox.showerror("操作未完成或结果未知，请勿重复操作", str(exc))
