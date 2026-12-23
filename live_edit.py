"""Observe/edit the active document via XDPPro's own IL view, offline only."""

import time, json, uuid
from contextlib import contextmanager
from xdp_editor import Editor, TOGGLE, revision, file_command, ROOT
from xdp_editor.project import verify_ladder
from projects import digest, build, patch_il, read
from logic import text, parse, inspect
import win32event


@contextmanager
def exclusive():
    mutex = win32event.CreateMutex(None, False, "Local\\XinjeXdpproOfflineWrite")
    if win32event.WaitForSingleObject(mutex, 0) not in (0, 128):
        mutex.Close()
        raise ValueError("另一个编辑正在执行")
    try:
        yield
    finally:
        win32event.ReleaseMutex(mutex)
        mutex.Close()


def wait_view(e, mode, title):
    last = None
    for _ in range(8):
        time.sleep(0.2)
        state = e.inspect()
        if state["title"] != title:
            raise ValueError("工程变化")
        if state["mode"] == mode and state == last:
            return state
        last = state
    raise ValueError("编辑器模式未稳定")


def flip(e, src):
    if e.inspect() != src:
        raise ValueError("编辑位置或内容已变化")
    e._run("invoke_menu", TOGGLE)
    state = wait_view(e, "il" if src["mode"] == "ladder" else "ladder", src["title"])
    if state["document"] != src["document"]:
        raise ValueError("文档已切换")
    return state


def commands(state):
    if not state["values"] and state["steps"] not in ("步数:0", "步数：0"):
        raise ValueError("非空工程未能回读指令")
    return "\n".join(state["values"])


def capture(check=False):
    with exclusive():
        e = Editor()
        start = e.inspect()
        if check:
            try:
                e.syntax()
            except ValueError as error:
                return dict(page=start, ok=False, il=None, error=str(error), mode_changed=False)
        elif errors := e._errors():
            return dict(
                page=start,
                ok=False,
                il=None,
                error=errors,
                mode_changed=False,
                note="错误列表非空，保留现场。可通过 project_read 单独读取已保存文件。",
            )
        view = flip(e, start) if start["mode"] == "ladder" else start
        try:
            il = commands(view)
            result = dict(
                ok=True, page=start, il=il, revision=revision(start, view["values"]), syntax_checked=check
            )
            if il:
                try:
                    result["analysis"] = inspect(il, start["model"].split(":", 1)[1])
                except ValueError as ex:
                    result["unsupported"] = str(ex)
        finally:
            if start["mode"] == "ladder":
                flip(e, view)
        return result


def live_patch(edits, comments, expected_revision, apply):
    with exclusive():
        e = Editor()
        start = e.inspect()
        e.syntax()
        view = flip(e, start) if start["mode"] == "ladder" else start
        restore = start["mode"] == "ladder"
        try:
            before = commands(view)
            model = start["model"].split(":", 1)[1]
            after = patch_il(before, edits, model)
            if not after:
                raise ValueError("不支持清空当前页")
            review = inspect(after, model)
            if not review["ok"] or review["instructions"] > 256:
                raise ValueError("存在重复写入或超过实时编辑上限 256 行")
            rev = revision(start, [before, after, comments])
            if not apply:
                import difflib

                return dict(
                    apply=False,
                    revision=rev,
                    after=after,
                    comments=comments,
                    diff="\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="")),
                    review=review,
                )
            if expected_revision != rev or e.inspect() != view:
                raise ValueError("预览后内容发生变化，未写入")
            folder = ROOT / uuid.uuid4().hex
            folder.mkdir(parents=True)
            snap = folder / "original.xdp"
            restore = False
            file_command(e, "工程另存为", str(snap))
            current = e.inspect()
            if (
                not current["title"].endswith(str(snap))
                or current["mode"] != "il"
                or current["values"] != view["values"]
            ):
                raise ValueError("快照发生变化，停止")
            info = read(snap)
            if len(info["modules"]) != 1 or info["modules"][0]["id"] != 1:
                raise ValueError("窗口增量编辑仅适配单主模块；多模块请用 project_edit")
            orig = info["modules"][0]["il"]
            if orig is None or (text(parse(orig, model), False) if orig.strip() else "") != (
                text(parse(before, model), False) if before else ""
            ):
                raise ValueError("磁盘快照与编辑器不一致")
            output = build(snap, info["sha256"], model, edits=edits, comments=comments)
            generated = output["output"]
            if e.inspect() != current or digest(generated) != output["sha256"]:
                raise ValueError("窗口或生成文件变化")
            file_command(e, "打开工程", generated)
            end = time.monotonic() + 15
            while True:
                try:
                    loaded = e.inspect()
                    if loaded["title"].endswith(generated) and loaded["mode"] == "il":
                        break
                except ValueError:
                    pass
                if time.monotonic() > end:
                    raise ValueError("工程载入未完成，禁止盲重试")
                time.sleep(0.35)
            if text(parse(commands(loaded), model), False) != text(parse(after, model), False):
                raise ValueError("回读不一致")
            e.syntax()
            flip(e, loaded)
            final = folder / "ladder.xdp"
            file_command(e, "工程另存为", str(final))
            verify_ladder(final)
            if not e.inspect()["title"].endswith(str(final)):
                raise ValueError("保存结果未核实")
            record(final, after)
            return dict(output=output, verified_ladder=str(final), readback=True, errors=0, plc_commands=False)
        finally:
            if restore:
                flip(e, view)


def record(file, il):
    h = digest(file)
    cache = ROOT / "verified"
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / (h + ".json")
    if not dest.exists():
        with dest.open("x", encoding="utf8") as f:
            json.dump({h: il}, f, ensure_ascii=False)
