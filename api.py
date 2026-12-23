"""Xinje MCP expanded service."""

from typing import Any, Literal, Annotated
import difflib, json
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
import networks as nw
import logic as lg
from scan import simulate
import languages as lang
import projects as proj
import offline_tools as aux

from mcp.server.fastmcp.server import Settings

# MCP 1.29's Settings has a forward reference to FastMCP.
Settings.model_rebuild()

app = FastMCP(
    "xinje-xdppro",
    instructions="Local offline programming. Check capabilities and selected model. Do not invent physical addresses. Preview before edits. Use project copies. No automatic retry of failed editor operations. Never deploy a draft.",
)
RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
NEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
IO = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)


def tool(hint=RO):
    return app.tool(annotations=hint, structured_output=True)


class Rung(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branches: list[Annotated[list[str], Field(min_length=1, max_length=32)]] = Field(
        min_length=1, max_length=32
    )
    coil: str
    action: Literal["OUT", "SET", "RST", "TMR", "TMR_A", "CNT", "PLS", "PLF", "ALT"] = "OUT"
    ticks: StrictInt | None = None
    base_ms: StrictInt | None = None


class CheckScan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: dict[str, StrictBool | StrictInt]
    expect: dict[str, StrictBool | StrictInt]


@tool()
def capabilities(model: str = "XD1-10") -> dict[str, Any]:
    """List modeled instructions, built-in point counts, installed templates and explicit limitations."""
    return dict(
        version="0.5.1",
        model=model,
        point_counts=lg.limits(model),
        models=sorted(lg.MODELS),
        templates=[p.stem for p in proj.TEMPLATES.glob("*.xdp")],
        instructions=sorted(lg.OPS),
        languages={
            "IL": "XD subset",
            "LD": "branch or LD1 tree JSON / IL / schematic SVG / XDPPro",
            "ST": "assignments, multi-line IF/ELSIF/ELSE, TON, counter and edge subset / IEC-style source",
            "C": "assignments, if/else, timer, counter and edge subset / C99 scan source",
            "FBD": "ordered graphical networks JSON / SVG",
            "SFC": "single active step, ordered transitions and delay to IL / SVG",
        },
        specialized_drafts=["PID", "REGR", "REGW", "DRVI", "DRVA"],
        device="Opt-in read-only Modbus TCP/RTU. No firmware, RUN, STOP, program download or live writes.",
        limits="XDPPro 3.8.0b only. Single PLC1. Native window edits up to 256 IL lines. Uncompiled native ST first function block on XDH-60A32 only. No native C/FC import. Operator-controlled transfers are separate from MCP. XD5 D uses conservative 60000 count. Only installed templates create new projects.",
    )


@tool()
def draft_ladder(rungs: list[Rung], model: str = "XD1-10") -> dict[str, Any]:
    """LD branches: parallel lists of serial contacts. !X1 NC, ^X0 rising, ~X0 falling. CNT uses ticks."""
    if not 1 <= len(rungs) <= 500:
        raise ValueError("需要 1–500 梯级")
    rows = []
    visual = []
    for r in rungs:
        branches = []
        for branch in r.branches:
            expr = None
            for name in branch:
                name = name.upper().strip()
                symbol = name[:1]
                a = lg.addr(name[1:] if symbol in ("!", "^", "~") else name, lg.limits(model), lg.B)
                e = ("bit", a)
                if symbol == "!":
                    e = ("not", e)
                if symbol in ("^", "~"):
                    e = ("P" if symbol == "^" else "F", e, 0)
                expr = e if expr is None else ("AND", expr, e)
            branches.append(expr)
        expression = branches[0]
        for b in branches[1:]:
            expression = ("OR", expression, b)
        last = r.action + " " + lg.addr(r.coil, lg.limits(model))
        if r.action in ("TMR", "TMR_A", "CNT"):
            if r.ticks is None:
                raise ValueError("缺少 ticks")
            last += f" K{r.ticks}"
            if r.action != "CNT":
                last += f" K{r.base_ms}"
            elif r.base_ms is not None:
                raise ValueError("计数器不能指定时基")
        elif r.ticks is not None or r.base_ms is not None:
            raise ValueError("动作没有定时参数")
        rows += lang.to_il(expression) + [last]
        visual.append(" OR ".join("(" + " AND ".join(b) + ")" for b in r.branches) + " -> " + last)
    il = "\n".join(rows)
    info = lg.inspect(il, model)
    if not info["ok"]:
        raise ValueError(str(info["warnings"]))
    return dict(instruction_list=il, rung_preview=visual, note=info["note"])


@tool()
def review_il(il: str, model: str = "XD1-10") -> dict[str, Any]:
    """Validate model-specific IL, report duplicated writes, previous scan dependencies and unreferenced addresses."""
    try:
        return lg.inspect(il, model)
    except ValueError as ex:
        return dict(ok=False, error=str(ex))


@tool()
def simulate_il(
    il: str,
    scans: list[dict[str, Any]],
    initial: dict[str, Any] | None = None,
    scan_ms: StrictInt = 10,
    model: str = "XD1-10",
    interlocks: list[list[str]] | None = None,
    stalls: list[dict] | None = None,
    trace_limit: StrictInt = 1000,
    wave_signals: list[str] | None = None,
) -> dict[str, Any]:
    """Offline simulation up to 100000 scans. Each step is X/D/ID values or {inputs, power_cycle, force}. Interlocks [[M1,M2]], timeouts [{when,until,max_scans}]. wave_signals produces timing SVG."""
    if not 1 <= trace_limit <= 10000:
        raise ValueError("trace_limit 需要 1..10000")
    info = lg.inspect(il, model)
    if wave_signals:
        wave_signals = [lg.addr(a, lg.limits(model)) for a in wave_signals]
    result = simulate(il, scans, initial, scan_ms, model, interlocks, stalls, trace_limit, wave_signals)
    result["warnings"] = info["warnings"]
    if wave_signals:
        if result["truncated"]:
            raise ValueError("波形需要完整轨迹，请提高 trace_limit 或缩短场景")
        result["svg"] = aux.waveform(result["trace"], wave_signals)
    return result


@tool()
def verify_scenario(
    il: str,
    steps: list[CheckScan],
    scan_ms: StrictInt = 10,
    model: str = "XD1-10",
    interlocks: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Compare expected bit and word values with the simulated program."""
    result = simulate_il(
        il,
        [s.inputs for s in steps],
        scan_ms=scan_ms,
        model=model,
        trace_limit=len(steps),
        interlocks=interlocks,
    )
    failures = []
    n = 0
    for step, f in zip(steps, result["trace"]):
        for k, v in step.expect.items():
            a = lg.addr(k, lg.limits(model))
            actual = {**f["coils"], **f["words"]}
            if a not in actual or type(v) != type(actual[a]):
                raise ValueError(f"{a} 未写入或期望类型不正确")
            n += 1
            if v != actual[a]:
                failures.append(dict(scan=f["scan"], coil=a, expected=v, actual=actual[a]))
    if not n:
        raise ValueError("缺少断言")
    return dict(
        passed=not failures and result["ok"] and not result["warnings"],
        assertions=n,
        mismatches=failures,
        **result,
    )


@tool()
def diff_il(before: str, after: str, model: str = "XD1-10", compare_comments: bool = True) -> dict[str, Any]:
    """Compare normalized IL with optional comments."""

    def normalized(s):
        lines = lg.text(lg.parse(s, model), False).splitlines()
        if not compare_comments:
            return lines
        it = iter(lines)
        out = []
        for line in s.splitlines():
            code, _, msg = line.replace("//", ";", 1).partition(";")
            if code.strip() or msg.strip():
                out.append((next(it) if code.strip() else "") + (" ; " + msg.strip() if msg.strip() else ""))
        return out

    diff = "\n".join(
        difflib.unified_diff(
            normalized(before), normalized(after), fromfile="before", tofile="after", lineterm=""
        )
    )
    return dict(
        changed=bool(diff),
        diff=diff,
        before_warnings=lg.inspect(before, model)["warnings"],
        after_warnings=lg.inspect(after, model)["warnings"],
    )


@tool()
def prepare_editor_paste(il: str, model: str = "XD1-10") -> dict[str, Any]:
    """Validate and normalize IL. Does not send input or use the clipboard."""
    check = review_il(il, model)
    if not check["ok"]:
        return dict(ok=False, review=check)
    rows = lg.text(lg.parse(il, model), False).splitlines()
    return dict(ok=True, lines=rows, count=len(rows), text="\r\n".join(rows), note="指令文本，不含注释。")


@tool(EDIT)
def write_current_page(
    il: str, apply: StrictBool = False, expected_revision: str | None = None, model: str = "XD1-10"
) -> dict[str, Any]:
    """Preview then apply to blank offline PLC1 only. Use returned revision and explicit user intent to switch to a copy. Do not retry partial edits."""
    r = prepare_editor_paste(il, model)
    if not r["ok"] or r["count"] > 256:
        raise ValueError("仅支持预检通过的 1 至 256 行指令")
    from xdp_editor import current_page

    return current_page(r["lines"], apply, expected_revision, model)


@tool()
def allocate_addresses(
    il: str, requests: dict[str, StrictInt], model: str = "XD1-10", reserved: list[str] | None = None
) -> dict[str, Any]:
    """Find consecutive free slots like {M:3,T:1,D:4}. Only checks provided IL and explicit reservations."""
    return dict(free=lg.alloc(il, requests, model, reserved or []))


@tool()
def translate_program(
    source: str,
    language: Literal["IL", "LD", "ST", "C", "FBD", "SFC"],
    target: Literal["IL", "LD", "ST", "C", "FBD"] = "IL",
    model: str = "XD1-10",
) -> dict[str, Any]:
    """IL, LD1 tree JSON or list of Rung, ST/C assignment bodies, FBD JSON list {nodes,root,action} or SFC JSON {steps,state,shadow,reset}. Returns source, normalized IL, and SVG for graphs. No native POU compiler."""
    if len(source) > 131072:
        raise ValueError("输入过长")
    extras = {}
    if language == "LD":
        doc = nw.loads(source)
        il = (
            nw.decode_ld(doc)
            if isinstance(doc, dict)
            else draft_ladder([Rung.model_validate(r) for r in doc], model)["instruction_list"]
        )
    elif language == "FBD":
        il = lang.fbd_il(nw.loads(source))
    elif language == "SFC":
        s = nw.loads(source)
        if set(s) != {"steps", "state", "shadow", "reset"}:
            raise ValueError("请指定 steps,state,shadow,reset 四项")
        il, warnings = lang.sequence(s["steps"], s["state"], s["shadow"], s["reset"], model)
        extras = dict(sfc_svg=aux.seq_svg(s["steps"]), sequence_warnings=warnings)
    else:
        from structured import body_to_il

        il = (
            body_to_il(language, source, model)
            if language in ("ST", "C")
            else lang.source_to_il(language, source)
        )
    nets = lg.parse(il, model)
    code = lg.text(nets)
    if target == "LD":
        code = nw.ladder(nets)
    if target in ("ST", "C"):
        code = lang.render_code(nets, target)
    if target == "FBD":
        if any(not n.expr for n in nets):
            raise ValueError("FBD 暂不转换子程序控制语句")
        code = json.dumps([lang.graph(n) for n in nets], ensure_ascii=False, indent=2)
    if target in ("LD", "FBD"):
        extras["svg"] = lang.diagram(nets, target == "FBD")
    return dict(
        language=target,
        source=code,
        il=lg.text(nets),
        analysis=lg.inspect(il, model),
        native_pou=False,
        **extras,
    )


@tool()
def engineering_model(
    kind: Literal["scale", "pid", "motion"], parameters: dict[str, float], samples: list[float]
) -> dict[str, Any]:
    """Offline scale(raw_min,raw_max,out_min,out_max), pid(kp,ki,kd,dt,target,minimum,maximum), motion(distance,speed,acceleration) using time samples."""
    return aux.profile(kind, parameters, samples)


@tool()
def specialized_instruction(
    op: Literal["PID", "REGR", "REGW", "DRVI", "DRVA"], args: list[str], model: str
) -> dict[str, Any]:
    """Offline only. Draft one vendor-specific PID, serial or positioning instruction with explicit operands. No device execution."""
    return aux.specialist(op, args, model)


@tool()
def project_read(path: str) -> dict[str, Any]:
    """Read .xdp/.bak, modules, device comments, SHA256 and recoverable IL. Returns raw nodes for unsupported graphs."""
    return proj.read(path)


@tool(NEW)
def project_edit(
    model: str = "XD1-10",
    path: str | None = None,
    revision: str | None = None,
    module: int = 1,
    il: str | None = None,
    edits: list[dict] | None = None,
    comments: dict[str, str] | None = None,
    new_module: str | None = None,
) -> dict[str, Any]:
    """Create a NEW offline project copy. Omit path for matching model template. To edit supply project_read sha256, module, edits [{op:append|insert|replace|delete|comment,at:1,il:...,text:...}]. Positions are 1-based. Optional new_module or comments {M0:...}. Never overwrites or downloads."""
    return proj.build(path, revision, model, module, il, edits, comments, new_module)


@tool(NEW)
def project_restore(output: str) -> dict[str, Any]:
    """Recover a byte-verified snapshot of a project_edit job to a new file."""
    return proj.restore(output)


@tool(NEW)
def register_template(path: str) -> dict[str, Any]:
    """Register a local, trusted empty PLC1 template by actual model. Copies all settings, never replaces a template."""
    return proj.register_template(path)


@tool(EDIT)
def read_current_program(check_syntax: StrictBool = False) -> dict[str, Any]:
    """On request, read the current offline PLC1 program through XDPPro. Switches views and restores the view. No PLC access."""
    from live_edit import capture

    return capture(check_syntax)


@tool(EDIT)
def edit_current_program(
    edits: list[dict],
    comments: dict[str, str] | None = None,
    apply: StrictBool = False,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Preview named 1-based rung edits. Use only after user asks to change current software. apply=true with returned revision saves a copy, opens it, checks and converts to ladder. Does not alter an existing disk file."""
    from live_edit import live_patch

    return live_patch(edits, comments or {}, expected_revision, apply)


@tool(IO)
def device_monitor(
    action: Literal["status", "self_test", "connect", "disconnect", "read", "watch", "identify"] = "status",
    requests: list[dict] | None = None,
    samples: StrictInt = 5,
    interval: float = 1.0,
) -> dict[str, Any]:
    """Local loopback self_test or explicitly configured read-only TCP/RTU. Never connect without user authorization. Requests use {area,address,count} or {tag,count}."""
    return aux.telemetry(action, requests or [], samples, interval)


@tool(NEW)
def prepare_transfer(direction: Literal["upload", "download"], path: str) -> dict[str, Any]:
    """Create only a short-lived local operator ticket and backup. Upload=PLC to blank XDPPro, download=saved project to PLC. No device command is issued by MCP. Only a separately launched human-operated local program can request the vendor command."""
    from transfer import prepare

    return prepare(direction, path)


@tool()
def project_diff(before: str, after: str) -> dict[str, Any]:
    """Compare project modules, labels and binary member changes without editing either project."""
    a, b = proj.read(before), proj.read(after)
    f, g = proj.read_archive(proj.local(before)), proj.read_archive(proj.local(after))

    def summarize(info):
        return json.dumps(
            dict(
                model=info["model"],
                comments=info["comments"],
                pous=info["pous"],
                modules=[{k: v for k, v in m.items() if k != "analysis"} for m in info["modules"]],
            ),
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        ).splitlines()

    changes = [k for k in sorted(set(f) | set(g)) if f.get(k) != g.get(k)]
    return dict(
        changed=bool(changes),
        files=changes,
        program_diff="\n".join(difflib.unified_diff(summarize(a), summarize(b), lineterm="")),
        sha256=[a["sha256"], b["sha256"]],
    )


@tool()
def check_interlocks(
    il: str, interlocks: list[list[str]], model: str = "XD1-10", depth: StrictInt = 3, scan_ms: StrictInt = 100
) -> dict[str, Any]:
    """Bounded search from power-up over all X input combinations, returning the first violating trace. Not a safety proof."""
    import itertools

    info = lg.inspect(il, model)
    keys = [x for x in info["read"] if x.startswith("X")]
    if not interlocks or not all(len(q) == 2 and all(k in info["written"] for k in q) for q in interlocks):
        raise ValueError("请指定有效的互锁线圈对")
    if (
        not 1 <= depth <= 16
        or len(keys) * depth > 12
        or 2 ** (len(keys) * depth) * depth * info["instructions"] > 400000
    ):
        raise ValueError("搜索过大，请减少输入数量或搜索深度")
    trials = 0
    for values in itertools.product([False, True], repeat=len(keys) * depth):
        scans = [dict(zip(keys, values[i * len(keys) : (i + 1) * len(keys)])) for i in range(depth)]
        trial = simulate(il, scans, scan_ms=scan_ms, model=model, interlocks=interlocks)
        trials += 1
        if not trial["ok"]:
            return dict(
                conflict=True, scans=scans, trace=trial["trace"], errors=trial["violations"], trials=trials
            )
    return dict(
        conflict=False, depth=depth, trials=trials, scope="仅测试从全零启动的有限扫描范围，不证明所有时序均安全"
    )


@tool(NEW)
def program_bundle(
    source: str,
    language: Literal["IL", "LD", "ST", "C", "SFC", "FBD"],
    model: str = "XD1-10",
    comments: dict[str, str] | None = None,
    scans: list[dict[str, Any]] | None = None,
    scan_ms: StrictInt = 10,
    interlocks: list[list[str]] | None = None,
    wave_signals: list[str] | None = None,
    create_project: StrictBool = True,
) -> dict[str, Any]:
    """Build a new offline .xdp from a supported source via IL, read it back, export LD1/FBD/ST/C and compare re-imported scans if provided. See omitted for gaps. Set create_project=false for source files only. Does not open XDPPro."""
    from workflow import bundle

    return bundle(source, language, model, comments, scans, scan_ms, interlocks, wave_signals, create_project)


@tool()
def project_cross_reference(path: str, addresses: list[str] | None = None) -> dict[str, Any]:
    """Find per-module readers and writers with network numbers, address comments and shared writers. Check skipped_modules."""
    from workflow import cross_reference

    return cross_reference(path, addresses)


@tool()
def simulate_project(
    path: str,
    scans: list[dict[str, Any]],
    module: StrictInt = 1,
    revision: str | None = None,
    initial: dict[str, Any] | None = None,
    scan_ms: StrictInt = 10,
    interlocks: list[list[str]] | None = None,
    stalls: list[dict] | None = None,
    trace_limit: StrictInt = 1000,
    wave_signals: list[str] | None = None,
) -> dict[str, Any]:
    """Read a saved project and simulate only the requested module, never scheduling other modules. wave_signals accepts referenced X, D, bit and word addresses."""
    from workflow import module_source

    info, il = module_source(path, module, revision)
    result = simulate_il(
        il, scans, initial, scan_ms, info["model"], interlocks, stalls, trace_limit, wave_signals
    )
    return dict(
        **result,
        model=info["model"],
        sha256=info["sha256"],
        module=module,
        excluded_modules=[m["id"] for m in info["modules"] if m["id"] != module],
    )


@tool()
def editor_status() -> dict[str, Any]:
    """Read existing offline editor state and visible error list only. No view changes, syntax checks or PLC commands. Errors may be stale."""
    from live_edit import Editor, exclusive

    with exclusive():
        try:
            editor = Editor()
            page = editor.inspect()
            result = dict(ok=True, page=page, changed=False, syntax_checked=False, plc_commands=False)
            try:
                result["existing_errors"] = editor._errors()
            except (ValueError, RuntimeError, OSError) as e:
                result["unavailable"] = str(e)
            return result
        except (ValueError, RuntimeError, OSError) as e:
            return dict(ok=False, reason=str(e), changed=False, plc_commands=False)


@tool(EDIT)
def write_program_current(
    source: str,
    language: Literal["IL", "LD", "ST", "C", "FBD", "SFC"],
    model: str = "XD1-10",
    apply: StrictBool = False,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Convert the supported subset to IL. Preview first, then apply only on explicit request with matching revision to a blank offline XDPPro page via a copy. Never retry failed edits. No native POU or PLC write."""
    draft = translate_program(source, language, model=model)
    if draft.get("sequence_warnings"):
        raise ValueError(str(draft["sequence_warnings"]))
    return write_current_page(draft["il"], apply, expected_revision, model)


@tool()
def simulate_specialized(
    model: str,
    steps: list[dict[str, Any]],
    words: dict[str, StrictInt] | None = None,
    remote: list[dict[str, StrictInt]] | None = None,
) -> dict[str, Any]:
    """Isolated in-memory experiments. steps: {op,args} for REGR/REGW with optional fault timeout/exception, PID adds samples and parameters {kp,ki,kd,dt,minimum,maximum}, DRVI/DRVA adds start and samples in seconds. remote rows {port,station,address,value}. No device communication."""
    from bench import run

    return run(model, steps, words or {}, remote or [])


@tool(NEW)
def project_st_edit(
    name: str,
    source: str,
    model: str,
    operation: Literal["create", "replace"] = "create",
    path: str | None = None,
    revision: str | None = None,
) -> dict[str, Any]:
    """Offline copy only. Store a supported ST statement body in the first native XDH-60A32 ST FunctionBlock or replace a named plain uncompiled parameterless block. Existing path requires project_read SHA256. Readback only, no compile, instance, call, page or PLC change."""
    if operation == "replace" and not path:
        raise ValueError("替换需指定工程和校验值")
    return proj.build(path, revision, model, st=dict(name=name, source=source, operation=operation))
