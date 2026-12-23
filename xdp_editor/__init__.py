"""Backend for XDPPro 3.8.0b. No keyboard, mouse, screenshots or device commands."""

import hashlib
import time
from uuid import uuid4
from .project import make_copy, verify_ladder
import json
import re
import subprocess
import threading
from pathlib import Path

import win32gui as gui
import win32process as proc
import win32api
from .native_dialog import FileDialog, file_command

EXE = Path(__file__).with_name("XdpAccessible.exe")
DOC = "PLC1 - 梯形图"
TOGGLE = "命令语/梯形图显示"
CHECK = "语法检查"


def children(hwnd):
    result = []
    gui.EnumChildWindows(hwnd, lambda h, _: result.append(h) or True, None)
    return result


def one(seq, what):
    seq = list(seq)
    if len(seq) != 1:
        raise ValueError(f"{what} 数量为 {len(seq)}，无法确定当前编辑页")
    return seq[0]


def pid_of(hwnd):
    return proc.GetWindowThreadProcessId(hwnd)[1]


def path_of(pid):
    p = win32api.OpenProcess(0x1000, False, pid)
    try:
        return Path(proc.GetModuleFileNameEx(p, 0))
    finally:
        p.Close()


class Editor:
    def __init__(self):
        windows = []

        def collect(h, _):
            if gui.IsWindowVisible(h) and "信捷PLC编程工具软件" in gui.GetWindowText(h):
                if path_of(pid_of(h)).name.lower() == "xdppro.exe":
                    windows.append(h)
            return True

        gui.EnumWindows(collect, None)
        self.hwnd = one(windows, "信捷 XDPPro 主窗口")
        self.pid = pid_of(self.hwnd)
        self._lock = threading.RLock()
        self._target = {"pid": self.pid}
        self.dialog = FileDialog(self.pid)

    def status(self):
        self.guard()
        return {"attached": True}

    def guard(self):
        if (
            not gui.IsWindow(self.hwnd)
            or pid_of(self.hwnd) != self.pid
            or not gui.IsWindowEnabled(self.hwnd)
            or self.dialog.dialogs()
        ):
            raise ValueError("窗口已变化或有对话框，停止操作")
        if re.search(r"在线|监控|下装|下载|online|monitor|download", gui.GetWindowText(self.hwnd), re.I):
            raise ValueError("窗口状态不适合离线编辑")

    def native(self, h, *args):
        self.guard()
        if not gui.IsChild(self.hwnd, h) or pid_of(h) != self.pid:
            raise ValueError("控件已变化")
        run = subprocess.run(
            [str(EXE), str(h), str(self.pid), *args],
            capture_output=True,
            timeout=20,
            encoding="utf8",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if run.returncode:
            raise ValueError(run.stderr.strip()[:300] or "XDPPro 未回应")
        if not args:
            return json.loads(run.stdout)

    def menu(self):
        return one((h for h in children(self.hwnd) if gui.GetWindowText(h) == "menuStrip1"), "菜单")

    def document(self):
        self.guard()
        hs = children(self.hwnd)
        mdi = one((h for h in hs if "MDICLIENT" in gui.GetClassName(h).upper()), "文档容器")
        doc = one((h for h in hs if gui.GetParent(h) == mdi and gui.GetWindowText(h) == DOC), "PLC1 梯形图")
        if gui.SendMessageTimeout(mdi, 0x229, 0, 0, 2, 1500)[1] != doc:
            raise ValueError("当前页不是 PLC1 - 梯形图")
        return doc

    def _run(self, action, name):
        if action != "invoke_menu" or name not in (TOGGLE, CHECK, "打开工程", "工程另存为"):
            raise ValueError("非编辑器命令")
        self.document()
        self.native(self.menu(), name)

    def named(self, name):
        return one((h for h in children(self.hwnd) if gui.GetWindowText(h) == name), name)

    def inspect(self):
        doc = self.document()
        menu = self.native(self.menu())
        monitor = one((i for i in menu if i["name"] == "监控" and i["role"] == 12), "监控状态")
        status = [n["name"].strip() for n in self.native(self.named("statusStrip1"))]
        if monitor["state"] & (16 | 32 | 1) or re.search(
            "在线|监控|下装|下载|运行中|调试|online|monitor", " ".join(status), re.I
        ):
            raise ValueError("监控或编辑状态不明确，已拒绝写入")
        model = one((s for s in status if s.startswith("PLC1:")), "机型")
        hs = [h for h in children(doc) if gui.IsWindowVisible(h) and gui.GetParent(h) == doc]
        views = [self.native(h) for h in hs]
        view = one((v for v in views if any(n["name"] == "DataGridView" for n in v)), "编辑区")
        if len(view) >= 6000:
            raise ValueError("编辑区域过大，不能完整回读")
        cells = [n for n in view if n["role"] == 29]
        if not cells:
            raise ValueError("没有读取到编辑区单元格")
        rows = [n for n in cells if re.fullmatch(r"指令 行 [0-9]+", n["name"])]

        def val(node):
            x = node["value"]
            return "" if x in ("(null)", None) else " ".join(x.upper().split())

        if not rows and not all(re.fullmatch(r" *行 [0-9]+", n["name"]) for n in cells):
            raise ValueError("未知的编辑区格式")
        mode = "il" if rows else "ladder"
        steps = next((s for s in status if s.startswith("步数")), None)
        return dict(
            pid=self.pid,
            window=self.hwnd,
            document=doc,
            page=DOC,
            model=model,
            title=gui.GetWindowText(self.hwnd),
            mode=mode,
            steps=steps,
            values=[val(n) for n in (rows or cells) if val(n)],
            cells=len(cells),
        )

    def _errors(self):
        self.guard()
        h = one(
            (
                h
                for h in children(self.hwnd)
                if gui.GetWindowText(gui.GetParent(h)) == "错误列表" and "SysListView32" in gui.GetClassName(h)
            ),
            "错误列表",
        )
        nodes = self.native(h)
        if not nodes or len(nodes) >= 6000 or not any(n["role"] == 33 for n in nodes):
            raise ValueError("无法验证语法检查结果")
        errors = [(n["name"] + " " + str(n.get("description") or ""))[:512] for n in nodes if n["role"] == 34]
        return errors

    def syntax(self):
        self._run("invoke_menu", CHECK)
        deadline = time.monotonic() + 12
        prior = None
        stable = 0
        while time.monotonic() < deadline:
            time.sleep(0.4)
            errors = self._errors()
            stable = stable + 1 if prior == errors else 1
            prior = errors
            if stable >= 3:
                break
        if stable < 3:
            raise ValueError("语法检查结果未稳定")
        if errors:
            raise ValueError("语法检查报告错误 " + str(errors[:5]))


ROOT = Path(__file__).resolve().parents[1] / "editor_jobs"


def blank(state):
    if state["values"] or state["steps"] not in ("步数:0", "步数：0"):
        raise ValueError("当前页不是可确认的空白页，未写入")


def revision(state, lines):
    return hashlib.sha256(json.dumps([state, lines], sort_keys=True).encode()).hexdigest()


def current_page(lines, apply=False, expected_revision=None, model="XD1-10"):
    import win32event

    mutex = win32event.CreateMutex(None, False, "Local\\XinjeXdpproOfflineWrite")
    if win32event.WaitForSingleObject(mutex, 0) not in (0, 128):
        mutex.Close()
        raise ValueError("另一个写入正在执行")
    try:
        editor = Editor()
        if editor.inspect()["model"] != "PLC1:" + model:
            raise ValueError("目标窗口机型不匹配")
        return run(editor, lines, apply, expected_revision, model)
    finally:
        win32event.ReleaseMutex(mutex)
        mutex.Close()


def run(editor, lines, apply, expected_revision, model=None):
    state = editor.inspect()
    if model and state["model"] != "PLC1:" + model:
        raise ValueError("目标窗口机型不匹配")
    rev = revision(state, lines)
    result = dict(page=state, revision=rev, instructions=lines, changed=False, plc_commands=False)
    if not apply:
        try:
            blank(state)
            result["candidate_blank"] = True
        except ValueError:
            result["candidate_blank"] = False
        return dict(result, ok=True, phase="preview")
    if expected_revision != rev:
        raise ValueError("页面或指令发生变化，请重新预览")
    blank(state)
    directory = ROOT / uuid4().hex
    directory.mkdir(parents=True)
    original = directory / "before.xdp"
    generated = directory / "instructions.xdp"
    final = directory / "ladder.xdp"
    result.update(directory=str(directory), phase="snapshot", ok=False)
    try:
        if editor.inspect() != state:
            raise ValueError("页面已变化")
        file_command(editor, "工程另存为", str(original))
        result.update(snapshot=str(original), phase="prepare")
        make_copy(original, generated, lines)
        before_open = editor.inspect()
        blank(before_open)
        if (
            before_open["document"] != state["document"]
            or before_open["model"] != state["model"]
            or str(original) not in before_open["title"]
        ):
            raise ValueError("快照所属工程无法核实")
        result.update(phase="open_copy", changed=None, generated=str(generated))
        file_command(editor, "打开工程", str(generated))
        deadline = time.monotonic() + 10
        while True:
            try:
                review = editor.inspect()
                if str(generated) in review["title"] and review["model"] == state["model"]:
                    break
            except ValueError:
                pass
            if time.monotonic() >= deadline:
                raise ValueError("未确认载入副本，不重复打开")
            time.sleep(0.25)
        result.update(phase="readback", changed=True, readback=review)
        if review["mode"] != "il" or review["values"] != lines:
            raise ValueError("编辑器指令与草稿不一致")
        result["phase"] = "syntax"
        editor.syntax()
        result["vendor_errors"] = 0
        result["phase"] = "convert"
        inspected = editor.inspect()
        if any(inspected[k] != review[k] for k in ("title", "document", "model", "mode", "values")):
            raise ValueError("语法检查后编辑区有变化")
        editor._run("invoke_menu", TOGGLE)
        time.sleep(0.6)
        ladder = editor.inspect()
        result["ladder"] = ladder
        if ladder["mode"] != "ladder" or ladder["title"] != review["title"]:
            raise ValueError("未确认切换到梯形图")
        result["phase"] = "save_ladder"
        file_command(editor, "工程另存为", str(final))
        verify_ladder(final)
        saved = editor.inspect()
        if saved["mode"] != "ladder" or str(final) not in saved["title"]:
            raise ValueError("未确认已打开最终梯形图副本")
        from live_edit import record

        record(final, "\n".join(lines))
        result.update(active_page=saved)
        result.update(ok=True, phase="complete", output_path=str(final))
    except Exception as exc:
        result.update(error=str(exc), automatic_retry=False)
    (directory / "report.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf8")
    return result
