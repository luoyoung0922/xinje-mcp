"""Local IL parser, model-aware diagnostics and deterministic scan tests."""

import re, json, operator
from collections import defaultdict, Counter
from pathlib import Path
from dataclasses import dataclass

MODELS = json.loads(Path(__file__).with_name("models.json").read_text("utf8"))


def limits(model="XD1-10"):
    if model not in MODELS:
        raise ValueError("未建立该机型的本体地址表，使用 capabilities 查看机型")
    big = model.startswith(("XD5-", "XDM-"))
    x, y = MODELS[model]
    if model.startswith("XDH-"):
        # Installed XD/XL basic instructions manual, XDH table, pp. 24–26.
        words = {"XDH-60A32": 1000000, "XDH-60A64": 2000000}.get(model, 500000)
        return dict(
            X=x,
            Y=y,
            M=200000,
            HM=20000,
            D=words,
            HD=words // 10,
            C=20000,
            T=20000,
            SM=50000,
            S=20000,
            ID=100,
            QD=100,
            P=10000,
        )
    return dict(
        X=x,
        Y=y,
        M=70000 if big else 8000,
        HM=12000 if big else 960,
        D=(60000 if model.startswith("XD5-") else 70000) if big else 8000,
        HD=25000 if big else 1000,
        C=5000 if big else 576,
        T=5000 if big else 576,
        SM=5000 if big else 2048,
        S=8000 if big else 1024,
        ID=100,
        QD=100,
        P=10000,
    )


def split(a):
    m = re.fullmatch(r"([A-Z]+)([0-9]{1,7})", a)
    if not m:
        raise ValueError(f"地址格式错误 {a[:48]}")
    k, n = m.groups()
    if k in ("X", "Y") and re.search("[89]", n):
        raise ValueError(f"{a} 不是八进制地址")
    return k, int(n, 8 if k in ("X", "Y") else 10)


def addr(a, lim, allowed=None, width=1):
    k, n = split(a.strip().upper())
    if allowed and k not in allowed.split():
        raise ValueError(f"{a} 应使用 {allowed}")
    if k not in lim or n + width > lim[k]:
        raise ValueError(f"{a} 超出所选机型本体范围或未支持该区域")
    return k + (format(n, "o") if k in ("X", "Y") else str(n))


def span(a, width):
    k, n = split(a)
    return [k + (format(x, "o") if k in ("X", "Y") else str(x)) for x in range(n, n + width)]


B = "X Y M HM SM T C S"
W = "D HD ID QD"
DEST = "M Y HM S"
COMPARE = {
    "=": operator.eq,
    "<>": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
}
SHIFTS = {"SHL", "SHR", "LSL", "LSR", "ROL", "ROR"}
MATH = {"ADD", "SUB", "MUL", "DIV", "WAND", "WOR", "WXOR"}
DATA = MATH | {"MOV", "INC", "DEC"} | SHIFTS
CONTACTS = {"LD", "LDI", "LDP", "LDF", "AND", "ANI", "ANDP", "ANDF", "OR", "ORI", "ORP", "ORF"}
COMPARE_OPS = {k + op for k in ["LD", "AND", "OR"] for op in COMPARE}
OPS = (
    CONTACTS
    | COMPARE_OPS
    | {
        "ORB",
        "ANB",
        "INV",
        "MEP",
        "MEF",
        "OUT",
        "PLS",
        "PLF",
        "ALT",
        "SET",
        "RST",
        "TMR",
        "TMR_A",
        "CNT",
        "CALL",
        "SRET",
        "FEND",
        "END",
        "SFTL",
        "SFTR",
    }
    | DATA
    | {"D" + k for k in ["MOV", "ADD", "SUB", "MUL", "DIV", "INC", "DEC"]}
)


def op_info(op):
    double = op.startswith("D") and op[1:] in DATA
    return (op[1:], 2) if double else (op, 1)


@dataclass
class Net:
    lineno: int
    code: list
    expr: tuple
    op: str
    args: list
    reads: set
    writes: set
    comment: str
    scope: str


def parse(il, model="XD1-10"):
    if not isinstance(il, str) or not il.strip() or len(il) > 131072:
        raise ValueError("请输入非空 IL，最多 131072 字符")
    lim = limits(model)
    nets = []
    st = []
    rd = set()
    wr = set()
    code = []
    comments = []
    scope = "main"
    labels = set()
    calls = defaultdict(set)
    finished = False

    def reg(a, area, access="r", width=1):
        val = addr(a, lim, area, width)
        if "r" in access:
            rd.update(span(val, width))
        if "w" in access:
            wr.update(span(val, width))
        return val

    def value(a, w=1):
        if re.fullmatch("K-?[0-9]{1,10}", a):
            v = int(a[1:])
            if not -(1 << (w * 16 - 1)) <= v < (1 << (w * 16 - 1)):
                raise ValueError(f"{a} 超出有符号字宽")
            return "K" + str(v)
        return reg(a, W, "r", w)

    def const(a, lo, hi):
        if not re.fullmatch("K[0-9]{1,6}", a) or not lo <= int(a[1:]) <= hi:
            raise ValueError(f"{a} 需要 K{lo} 至 K{hi}")
        return "K" + str(int(a[1:]))

    def need(n):
        if len(args) != n:
            raise ValueError(f"{op} 需要 {n} 个操作数")

    def finish(expr, op, args):
        nonlocal code, comments, rd, wr
        nets.append(Net(i, code + [" ".join([op] + args)], expr, op, args, rd, wr, " / ".join(comments), scope))
        code = []
        rd = set()
        wr = set()
        comments = []

    for i, line in enumerate(il.splitlines(), 1):
        raw, _, c = line.replace("//", ";", 1).partition(";")
        if c.strip():
            comments.append(c.strip())
        if not raw.strip():
            continue
        try:
            if finished:
                raise ValueError("END 后不能再有指令")
            if len(nets) > 1000 or len(code) > 160:
                raise ValueError("超过 1000 梯级或单个梯级过长")
            op, *args = raw.upper().split()
            if op not in OPS and not re.fullmatch("P[0-9]+", op):
                raise ValueError("未支持指令 " + op[:40])
            if op in ("END", "FEND", "SRET") or re.fullmatch("P[0-9]+", op):
                need(0)
                if st:
                    raise ValueError("控制指令前缺少输出")
                if op == "END":
                    if scope not in ("main", "between"):
                        raise ValueError("缺少 SRET")
                    finished = True
                elif op == "FEND":
                    if scope != "main":
                        raise ValueError("重复 FEND")
                    scope = "between"
                elif op == "SRET":
                    if scope in ("main", "between"):
                        raise ValueError("孤立的 SRET")
                else:
                    op = addr(op, lim, "P")
                    if scope != "between" or op in labels:
                        raise ValueError("标号必须位于 FEND 或 SRET 之后且唯一")
                    scope = op
                    labels.add(op)
                finish(None, op, [])
                if op == "SRET":
                    scope = "between"
                continue
            if scope == "between":
                raise ValueError("此处需要子程序标号或 END")
            if op in CONTACTS or op in COMPARE_OPS:
                prefix = "LD" if op.startswith("LD") else "OR" if op.startswith("OR") else "AND"
                if op in CONTACTS:
                    need(1)
                    args = [reg(args[0], B)]
                    e = ("bit", args[0])
                    if op in ("LDI", "ANI", "ORI"):
                        e = ("not", e)
                    if op.endswith(("P", "F")):
                        e = (op[-1], e, i)
                else:
                    need(2)
                    args = [value(a) for a in args]
                    e = ("cmp", op[len(prefix) :], *args)
                if prefix == "LD":
                    st.append(e)
                else:
                    st.append((prefix, st.pop(), e))
            elif op in ("ANB", "ORB"):
                need(0)
                b = st.pop()
                a = st.pop()
                st.append(("AND" if op == "ANB" else "OR", a, b))
            elif op in ("INV", "MEP", "MEF"):
                need(0)
                e = st.pop()
                st.append(("not", e) if op == "INV" else (op[-1], e, i))
            else:
                if len(st) != 1:
                    raise ValueError("动作前缺少条件或分支未闭合")
                base, w = op_info(op)
                if op in ("OUT", "SET", "RST", "PLS", "PLF", "ALT"):
                    need(1)
                    args = [reg(args[0], DEST + (" C T" if op == "RST" else ""), "rw" if op == "ALT" else "w")]
                elif op in ("TMR", "TMR_A", "CNT"):
                    cnt = op == "CNT"
                    need(2 if cnt else 3)
                    a = reg(args[0], "C" if cnt else "T", "w")
                    v = const(args[1], 1, 32767) if args[1].startswith("K") else reg(args[1], "D HD")
                    if not cnt and args[2] not in ("K1", "K10", "K100"):
                        raise ValueError("时基限 K1、K10、K100")
                    args = [a, v] + args[2:]
                elif op == "CALL":
                    need(1)
                    args = [addr(args[0], lim, "P")]
                    calls[scope].add(args[0])
                elif op in ("SFTL", "SFTR"):
                    need(4)
                    n = const(args[2], 1, 256)
                    count = const(args[3], 1, int(n[1:]))
                    args = [
                        reg(args[0], "M HM X Y", "r", int(count[1:])),
                        reg(args[1], "M HM", "rw", int(n[1:])),
                        n,
                        count,
                    ]
                elif base in DATA:
                    if base in SHIFTS:
                        need(2)
                        args = [reg(args[0], "D HD", "rw"), const(args[1], 1, 15)]
                    elif base in ("INC", "DEC"):
                        need(1)
                        args = [reg(args[0], "D HD", "rw", w)]
                    else:
                        need(2 if base == "MOV" else 3)
                        args = [value(a, w) for a in args[:-1]] + [
                            reg(args[-1], "D HD QD", "w", w * (2 if base in ("MUL", "DIV") else 1))
                        ]
                else:
                    raise ValueError(op)
                finish(st.pop(), op, args)
                continue
            if len(st) > 16:
                raise ValueError("分支层数超过16")
            code.append(" ".join([op] + args))
        except (IndexError, ValueError) as err:
            raise ValueError(
                f"第 {i} 行 {err if isinstance(err, ValueError) else '缺少左侧触点或分支'}"
            ) from err
    if st or not any(n.expr for n in nets):
        raise ValueError("末尾缺少输出或没有梯级")
    if scope != "main" and not finished:
        raise ValueError("子程序需要 SRET 和 END")
    memo = {}

    def path(tag, chain):
        if tag in chain or len(chain) > 10:
            raise ValueError("子程序递归或超过 10 层")
        if len(chain) <= memo.get(tag, -1):
            return
        memo[tag] = len(chain)
        for x in calls.get(tag, ()):
            if x not in labels:
                raise ValueError("缺少子程序 " + x)
            path(x, chain + [tag])

    for tag in list(calls):
        path(tag, [])
    return nets


def text(nets, comments=True):
    return "\n".join(
        ("; " + n.comment + "\n" if comments and n.comment else "") + "\n".join(n.code) for n in nets
    )


def inspect(il, model="XD1-10"):
    ns = parse(il, model)
    reads = set()
    writers = defaultdict(list)
    warn = []
    order = []
    seen = set()
    for n in ns:
        reads.update(n.reads)
        for v in n.reads - seen:
            if v not in n.writes:
                order.append((n.lineno, v))
        for v in n.writes:
            writers[v].append((n.lineno, n.op))
        seen.update(n.writes)
    data_writes = []
    for v, refs in writers.items():
        ops = Counter(op for _, op in refs)
        if len(refs) > 1 and not (
            len(refs) == 2 and set(ops) in ({"SET", "RST"}, {"CNT", "RST"}, {"TMR_A", "RST"}, {"TMR", "RST"})
        ):
            (data_writes if split(v)[0] in ("D", "HD") else warn).append(f"{v} 多处写入 {refs[:10]}")
    previous = [f"第 {i} 行读取 {v} 上一扫描值" for i, v in order if v in writers]
    return dict(
        ok=not warn,
        model=model,
        instructions=sum(len(n.code) for n in ns),
        networks=len(ns),
        read=sorted(reads),
        written=sorted(writers),
        warnings=warn,
        word_writers=data_writes,
        previous_scan=previous,
        unread=sorted(set(writers) - reads),
        unassigned=sorted(v for v in reads - set(writers) if not v.startswith(("X", "SM", "ID"))),
        note="仅核对本体地址和支持的指令。未读取的位可供外部使用，需结合项目核实。",
    )


def alloc(il, requests, model="XD1-10", reserved=()):
    lim = limits(model)
    taken = {addr(a, lim) for a in reserved}
    if il.strip():
        s = inspect(il, model)
        taken.update(s["read"] + s["written"])
    result = {}
    for k, count in requests.items():
        if k not in ("M", "D", "T", "C", "HM", "HD", "S") or type(count) != int or not 1 <= count <= 256:
            raise ValueError("申请区域或数量不合法")
        run = []
        for i in range(lim[k]):
            a = k + str(i)
            if a in taken:
                run = []
            else:
                run.append(a)
            if len(run) == count:
                break
        if len(run) != count:
            raise ValueError(k + " 无连续空闲区")
        result[k] = run
        taken.update(run)
    return result
