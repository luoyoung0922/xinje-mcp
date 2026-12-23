"""Small, explicit common subset of LD, IL, ST, FBD, SFC and C."""

import re, ast
from logic import split
from html import escape


def infix(s):
    if re.search(r"[^A-Za-z0-9_ \t\r\n!<>=()&|+-]", s):
        raise ValueError("表达式包含不支持的字符")
    s = " ".join(s.split())
    if len(s) > 1200:
        raise ValueError("表达式过长")
    t = re.sub(
        r"\b(AND|OR|NOT)\b", lambda m: m[0].lower(), s.upper().replace("&&", " AND ").replace("||", " OR ")
    )
    t = re.sub("!(?!=)", " not ", t).replace("<>", "!=")
    t = re.sub("(?<![=<>!])=(?!=)", "==", t).strip()

    def convert(x):
        if isinstance(x, ast.Name):
            if x.id in ("TRUE", "FALSE"):
                return ("bit", "SM0" if x.id == "TRUE" else "SM1")
            return ("bit", x.id)
        if isinstance(x, ast.BoolOp):
            a = convert(x.values[0])
            for z in x.values[1:]:
                a = ("AND" if isinstance(x.op, ast.And) else "OR", a, convert(z))
            return a
        if isinstance(x, ast.UnaryOp) and isinstance(x.op, ast.Not):
            return ("not", convert(x.operand))
        if isinstance(x, ast.Compare) and len(x.ops) == 1:
            op = {ast.Eq: "=", ast.NotEq: "<>", ast.Gt: ">", ast.Lt: "<", ast.GtE: ">=", ast.LtE: "<="}.get(
                type(x.ops[0])
            )

            def val(v):
                a = ast.unparse(v)
                if re.fullmatch("-?[0-9]+", a):
                    return "K" + a
                if isinstance(v, ast.Name):
                    return a
                raise ValueError("比较操作数须为字寄存器或整数")

            if op:
                return ("cmp", op, val(x.left), val(x.comparators[0]))
        raise ValueError("只接受触点、与或非和比较表达式")

    try:
        return convert(ast.parse(t, mode="eval").body)
    except SyntaxError as ex:
        raise ValueError(f"表达式错误 {s}") from ex


def to_il(e):
    k = e[0]
    if k == "bit":
        return ["LD " + e[1]]
    if k == "cmp":
        return ["LD" + e[1] + " " + " ".join(e[2:])]
    if k == "not":
        if e[1][0] == "bit":
            return ["LDI " + e[1][1]]
        return to_il(e[1]) + ["INV"]
    if k in ("P", "F"):
        return to_il(e[1]) + ["ME" + k]
    if k not in ("AND", "OR"):
        raise ValueError("未知运算 " + k)
    left = to_il(e[1])
    right = to_il(e[2])
    if len(right) == 1 and right[0].startswith("LD"):
        op = k + right[0][2:]
        if op.startswith("ANDI "):
            op = "ANI " + op[5:]
        return left + [op]
    return left + right + ["ANB" if k == "AND" else "ORB"]


def source_to_il(language, source):
    if len(source) > 65536:
        raise ValueError("源码过长")
    if language == "IL":
        return source
    if language not in ("ST", "C"):
        raise ValueError("源码仅支持 IL、ST 和 C 子集")
    if re.search(r"[^A-Za-z0-9_ \t\r\n!<>=():;&|+-]", source):
        raise ValueError("请仅传入无注释的赋值语句")
    out = []
    for idx, line in enumerate(source.split(";"), 1):
        if not line.strip():
            continue
        s = line.strip().upper()
        try:
            m = re.fullmatch(
                r"([A-Z]+[0-9]+)\s*" + (":=" if language == "ST" else "=(?!=)") + r"\s*(.+)", s, re.S
            )
            if not m:
                raise ValueError("仅接受赋值语句")
            dest, rhs = m.groups()
            if split(dest)[0] in ("D", "HD", "QD"):
                v = re.fullmatch(r"([A-Z]+\d+|-?\d+)(?:\s*([+-])\s*([A-Z]+\d+|-?\d+))?", rhs.strip())
                if not v:
                    raise ValueError("仅支持 MOV 或加减赋值")

                def num(t):
                    return "K" + t if re.fullmatch(r"-?\d+", t) else t

                out += [
                    "LD SM0",
                    (
                        "MOV " + num(v[1])
                        if not v[2]
                        else ("ADD " if v[2] == "+" else "SUB ") + num(v[1]) + " " + num(v[3])
                    )
                    + " "
                    + dest,
                ]
            else:
                if language == "C" and re.search(r"(?<![=<>!])=(?!=)", rhs):
                    raise ValueError("C 比较请用 ==")
                if rhs.strip() in ("1", "0") and language == "C":
                    rhs = "TRUE" if rhs.strip() == "1" else "FALSE"
                out.extend(to_il(infix(rhs)) + ["OUT " + dest])
        except ValueError as ex:
            raise ValueError(f"语句 {idx} {ex}") from ex
    return "\n".join(out)


def fbd_il(blocks):
    """Networks are evaluated in order. Connections within one network form a DAG."""
    rows = []
    if not 1 <= len(blocks) <= 256:
        raise ValueError("FBD 网络数错误")
    for net in blocks:
        nodes = net["nodes"]
        used = set()
        if len(nodes) > 128:
            raise ValueError("FBD 网络过大")
        budget = 512

        def visit(key, path):
            nonlocal budget
            budget -= 1
            if budget < 0 or len(path) > 64:
                raise ValueError("展开过大")
            if key in path:
                raise ValueError("FBD 存在组合环")
            if key not in nodes:
                if not re.fullmatch("[A-Z]+[0-9]+", key):
                    raise ValueError("未定义 FBD 端子")
                return ("bit", key)
            used.add(key)
            op, *args = nodes[key]
            if op == "CMP" and len(args) == 3:
                if args[0] not in ("=", "<>", "<", ">", ">=", "<=") or not all(
                    re.fullmatch("[A-Z]+-?[0-9]+", x) for x in args[1:]
                ):
                    raise ValueError("比较块参数错误")
                return ("cmp", *args)
            if op in ("NOT", "P", "F") and len(args) == 1:
                return (op.lower() if op == "NOT" else op, visit(args[0], path + [key]), 0)
            if op in ("AND", "OR") and len(args) == 2:
                return (op, *(visit(x, path + [key]) for x in args))
            raise ValueError("FBD 块的类型或输入数错误")

        expr = visit(net["root"], [])
        if used != set(nodes):
            raise ValueError("FBD 有未连接的块")
        end = net["action"]
        if not re.fullmatch("[A-Z0-9_]+( [A-Z]+-?[0-9]+)*", end):
            raise ValueError("FBD 动作格式错误")
        from networks import note

        if set(net) - {"nodes", "root", "action", "comment"}:
            raise ValueError("未知 FBD 字段")
        rows += note(net.get("comment", "")) + to_il(expr) + [end]
    return "\n".join(rows)


def graph(n):
    nodes = {}

    def add(e):
        k = e[0]
        if k == "bit":
            return e[1]
        if k == "cmp":
            node = ["CMP", *e[1:]]
        elif k in ("not", "P", "F"):
            node = [k.upper(), add(e[1])]
        else:
            node = [k, add(e[1]), add(e[2])]
        key = "b" + str(len(nodes))
        nodes[key] = node
        return key

    root = add(n.expr)
    return {"nodes": nodes, "root": root, "action": n.code[-1], "comment": n.comment}


def sequence(*args, **kwargs):
    from networks import sequence as compile_steps

    return compile_steps(*args, **kwargs)


def render_code(ns, lang):
    c = lang == "C"
    decl = {}
    body = []

    def declare(a, typ="BOOL"):
        if a.startswith("K"):
            return a[1:]
        if a in decl and decl[a] != typ:
            raise ValueError("类型冲突 " + a)
        decl[a] = typ
        return a

    def cond(e):
        k = e[0]
        if k == "bit":
            return declare(e[1])
        if k == "cmp":
            cmp = {"=": "==", "<>": "!="}.get(e[1], e[1]) if c else e[1]
            return f"({declare(e[2], 'INT')} {cmp} {declare(e[3], 'INT')})"
        if k == "not":
            return ("!" if c else "NOT ") + "(" + cond(e[1]) + ")"
        if k in ("P", "F"):
            name = "edge" + str(e[2])
            v = cond(e[1])
            declare(name)
            declare(name + "_q")
            neg, conj = ("!", " && ") if c else ("NOT ", " AND ")
            rhs = f"({v}){conj}{neg}{name}" if k == "P" else f"{neg}({v}){conj}{name}"
            body.extend([assign(name + "_q", rhs), assign(name, "(" + v + ")")])
            return name + "_q"
        op = {"AND": "&&", "OR": "||"}[k] if c else k
        return "(" + cond(e[1]) + " " + op + " " + cond(e[2]) + ")"

    def assign(a, b):
        return a + (" = " if c else " := ") + b + ";"

    def when(q, stmt):
        return f"if ({q}) {{ {stmt} }}" if c else f"IF {q} THEN {stmt} END_IF;"

    owners = {n.args[0]: n.op for n in ns if n.op in ("TMR", "CNT")}
    for n in ns:
        if n.op == "END":
            continue
        if not n.expr:
            raise ValueError(f"{lang} 暂不能转换第 {n.lineno} 行 {n.op}")
        q = (
            cond(("F" if n.op == "PLF" else "P", n.expr, n.lineno))
            if n.op in ("PLS", "PLF", "ALT", "CNT")
            else cond(n.expr)
        )
        op = n.op
        args = n.args
        if op in ("OUT", "SET", "RST") and not (op == "RST" and args[0][0] in "TC"):
            dst = declare(args[0])
            body.append(
                assign(dst, q)
                if op == "OUT"
                else when(q, assign(dst, ("1" if c else "TRUE") if op == "SET" else ("0" if c else "FALSE")))
            )
        elif op in ("PLS", "PLF", "ALT"):
            dst = declare(args[0])
            body.append(when(q, assign(dst, ("!" if c else "NOT ") + dst)) if op == "ALT" else assign(dst, q))
        elif op == "CNT" and args[1].startswith("K"):
            dst = declare(args[0])
            cv = declare("count_" + dst, "INT")
            body.append(when(q + (" && " if c else " AND ") + "(" + cv + " < 32767)", assign(cv, cv + " + 1")))
            body.append(assign(dst, "(" + cv + " >= " + args[1][1:] + ")"))
        elif op == "RST" and args[0] in owners:
            dst = declare(args[0])
            if owners[dst] == "CNT":
                reset = assign(declare("count_" + dst, "INT"), "0")
            else:
                tm = declare("timer_" + dst, "uint32_t" if c else "TON")
                reset = assign(tm, "0") if c else f"{tm}(IN := FALSE, PT := T#0ms);"
            body.append(when(q, reset + " " + assign(dst, "false" if c else "FALSE")))
        elif op == "TMR" and args[1].startswith("K"):
            dst = declare(args[0])
            ms = int(args[1][1:]) * int(args[2][1:])
            tm = "timer_" + dst
            if c:
                declare(tm, "uint32_t")
                body.append(
                    f"if (!({q})) {{ {tm}=0; }} else if (!{tm}) {{ {tm}=1; }} else if ({tm}<={ms}u) {{ {tm}+=scan_ms; }}"
                )
                body.append(f"{dst} = ({tm} > {ms}u);")
            else:
                declare(tm, "TON")
                body.extend([f"{tm}(IN := {q}, PT := T#{ms}ms);", assign(dst, tm + ".Q")])
        elif op in ("MOV", "ADD", "SUB", "INC", "DEC"):
            dest = declare(args[-1], "INT")
            rhs = declare(args[0], "INT")
            if op != "MOV":
                rhs += (" + " if op in ("ADD", "INC") else " - ") + (
                    declare(args[1], "INT") if len(args) > 1 else "1"
                )
            body.append(when(q, assign(dest, rhs)))
        else:
            raise ValueError(f"第 {n.lineno} 行 {op} 无等价 {lang} 导出，未省略")

    def typ(t):
        return {"BOOL": "bool", "INT": "int16_t"}.get(t, t)

    if any(v.startswith("SM") and v not in ("SM0", "SM1", "SM2", "SM3") for v in decl):
        raise ValueError("只建模 SM0 至 SM3")
    if set(decl) & {"SM0", "SM1", "SM2", "SM3"}:
        declare("initial_scan")
        prefix = []
        for a, v, u in [
            ("SM0", "true", "TRUE"),
            ("SM1", "false", "FALSE"),
            ("SM2", "!initial_scan", "NOT initial_scan"),
            ("SM3", "initial_scan", "initial_scan"),
        ]:
            if a in decl:
                prefix.append(assign(a, v if c else u))
        body = prefix + body + [assign("initial_scan", "true" if c else "TRUE")]
    if c:
        return "\n".join(
            ["#include <stdint.h>", "#include <stdbool.h>", "/* Offline scan model. Inputs set by caller. */"]
            + [f"{typ(t)} {k};" for k, t in decl.items()]
            + ["void plc_scan(uint32_t scan_ms) {", "    (void)scan_ms;"]
            + ["    " + x for x in body]
            + ["}"]
        )
    return "\n".join(
        ["PROGRAM PlcDemo", "VAR"]
        + [f"    {k} : {t};" for k, t in decl.items()]
        + ["END_VAR"]
        + body
        + ["END_PROGRAM"]
    )


def diagram(nets, fbd=False):
    # SVG flow geometry computed from the parsed networks; branches join explicitly.
    parts = []

    def line(x, y, X, Y):
        parts.append(f'<path d="M{x} {y}L{X} {Y}" stroke="#38628c" stroke-width="2"/>')

    def box(x, y, label, w=142):
        w = max(w, 16 + len(label) * 8)
        parts.append(
            f'<rect x="{x}" y="{y - 17}" width="{w}" height="34" rx="5" fill="#e7f6f1" stroke="#327c72"/><text x="{x + w / 2}" y="{y + 5}" text-anchor="middle">{escape(label)}</text>'
        )
        return w

    def layout(e, x, y):
        k = e[0]
        if k in ("AND", "OR"):
            a, h = layout(e[1], x, y)
            if not fbd and k == "AND":
                return merge(a, h, e[2], y)
            b, j = layout(e[2], x, y + h)
            end = max(a, b) + 20
            line(a, y, end, y)
            line(b, y + h, end, y + h)
            if fbd:
                line(end, y, end + 20, y + h / 2 - 6)
                line(end, y + h, end + 20, y + h / 2 + 6)
                stop = end + 20 + box(end + 20, y + h / 2, k, 70)
                line(stop, y + h / 2, stop + 12, y + h / 2)
                line(stop + 12, y + h / 2, stop + 12, y)
                return stop + 12, h + j
            line(x, y, x, y + h)
            line(end, y, end, y + h)
            return end, h + j
        if k == "not" and e[1][0] == "bit" and not fbd:
            label = "─|/|─ " + e[1][1]
        elif k in ("not", "P", "F"):
            stop, h = layout(e[1], x, y)
            line(stop, y, stop + 14, y)
            return stop + 14 + box(stop + 14, y, k.upper(), 72), h
        elif k == "bit":
            label = ("" if fbd else "─| |─ ") + e[1]
        else:
            label = e[2] + " " + e[1] + " " + e[3]
        line(x, y, x + 14, y)
        return x + 14 + box(x + 14, y, label), 56

    def merge(a, h, e, y):
        t, j = layout(e, a, y)
        return t, max(h, j)

    y = 38
    width = 640
    for i, n in enumerate(nets, 1):
        parts.append(f'<text x="14" y="{y + 5}">{i:02d}</text>')
        x, h = layout(n.expr, 60, y) if n.expr else (60, 56)
        line(x, y, x + 28, y)
        width = max(width, x + 50 + box(x + 28, y, n.code[-1], 200))
        y += h + 14
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {y}" width="{width}" height="{y}" style="background:white;font:14px monospace;fill:#193552">'
        + "".join(parts)
        + "</svg>"
    )
