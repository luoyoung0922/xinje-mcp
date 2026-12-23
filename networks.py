"""Round-trip structured ladder networks and ordered SFC transitions."""

import json, re
from html import escape
from logic import limits, addr, COMPARE
from languages import infix, to_il


def loads(source):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("JSON 字段重复")
        return result

    return json.loads(source, object_pairs_hook=unique)


def ladder(ns):
    def tree(e):
        k = e[0]
        if k == "bit":
            return e[1]
        if k == "cmp":
            return ["CMP", *e[1:]]
        if k in ("P", "F", "not"):
            return [k.upper(), tree(e[1])]
        return ["series" if k == "AND" else "parallel", tree(e[1]), tree(e[2])]

    return json.dumps(
        {
            "format": "LD1",
            "rungs": [
                dict(circuit=tree(n.expr) if n.expr else None, action=n.code[-1], comment=n.comment) for n in ns
            ],
        },
        ensure_ascii=False,
    )


def note(msg):
    if not isinstance(msg, str) or len(msg.splitlines()) > 1 or any(not c.isprintable() for c in msg):
        raise ValueError("梯级注释需要单行可打印文本")
    return ["; " + msg] if msg else []


def decode_ld(doc):
    if set(doc) != {"format", "rungs"} or doc["format"] != "LD1" or not 1 <= len(doc["rungs"]) <= 1000:
        raise ValueError("需要 LD1 梯级列表")

    def expr(e, depth=0):
        if depth > 160:
            raise ValueError("梯级嵌套过深")
        if isinstance(e, str) and re.fullmatch("[A-Z]+[0-9]+", e):
            return ("bit", e)
        if not isinstance(e, list) or not e:
            raise ValueError("无效线路")
        op, *xs = e
        if (
            op == "CMP"
            and len(xs) == 3
            and xs[0] in COMPARE
            and all(re.fullmatch("[A-Z]+-?[0-9]+", x) for x in xs[1:])
        ):
            return ("cmp", *xs)
        if op in ("NOT", "P", "F") and len(xs) == 1:
            return ("not" if op == "NOT" else op, expr(xs[0], depth + 1), 0)
        if op in ("series", "parallel") and len(xs) == 2:
            return ("AND" if op == "series" else "OR", *(expr(x, depth + 1) for x in xs))
        raise ValueError("未知线路运算或参数错误")

    rows = []
    for r in doc["rungs"]:
        if set(r) - {"circuit", "action", "comment"} or not re.fullmatch(
            "[A-Z0-9_]+( [A-Z]+-?[0-9]+)*", r["action"]
        ):
            raise ValueError("无效梯级动作")
        rows += note(r.get("comment", ""))
        if r["circuit"] is not None:
            rows += to_il(expr(r["circuit"]))
        elif not re.fullmatch("END|SRET|FEND|P[0-9]+", r["action"]):
            raise ValueError("缺少条件")
        rows.append(r["action"])
    return "\n".join(rows)


def routes(s):
    if "transitions" in s:
        if "next" in s or "when" in s:
            raise ValueError("两种转移写法不能混用")
        return s["transitions"]
    if "when" in s and not s.get("next"):
        raise ValueError("转移缺少下一步")
    return [dict(when=s["when"], next=s["next"])] if s.get("next") else []


def sequence(steps, state, shadow, reset, model):
    lim = limits(model)
    state, shadow = (addr(v, lim, "D") for v in (state, shadow))
    if state == shadow or not 2 <= len(steps) <= 128:
        raise ValueError("需要两个不同的 D 寄存器和 2 至 128 步")
    names = [s["name"] for s in steps]
    if any(not isinstance(x, str) or not x.strip() or len(x) > 64 or not x.isprintable() for x in names) or len(
        set(names)
    ) != len(names):
        raise ValueError("步名非法或重复")
    warnings = []
    outputs = {}
    edges = {}
    timers = set()
    rows = ["LD SM2", f"MOV K0 {state}", "LD SM0", f"MOV {state} {shadow}"]
    for i, s in enumerate(steps):
        if set(s) - {"name", "outputs", "next", "when", "transitions", "delay"}:
            raise ValueError("未知步参数 " + s["name"])
        for o in s.get("outputs", []):
            ids = outputs.setdefault(addr(o, lim, "M Y"), [])
            if i in ids:
                raise ValueError("步输出重复")
            ids.append(i)
        active = ("cmp", "=", shadow, "K" + str(i))
        paths = routes(s)
        if not isinstance(paths, list) or len(paths) > 12:
            raise ValueError("每步最多 12 条转移")
        if not paths and i < len(steps) - 1:
            warnings.append("无后续转移 " + names[i])
        if "delay" in s:
            delay = s["delay"]
            if set(delay) != {"timer", "ms"} or type(delay["ms"]) != int or not paths:
                raise ValueError("延时应指定 timer 及毫秒数，且需要后续转移")
            timer = addr(delay["timer"], lim, "T")
            if timer in timers:
                raise ValueError("步定时器重复 " + timer)
            timers.add(timer)
            ms = delay["ms"]
            b = next((x for x in (100, 10, 1) if ms % x == 0 and 1 <= ms // x <= 32767), None)
            if not b:
                raise ValueError("延时无法精确表示")
            rows += (
                note(names[i] + " 延时")
                + to_il(("AND", active, ("not", infix(reset))))
                + [f"TMR {timer} K{ms // b} K{b}"]
            )
            active = ("AND", active, ("bit", timer))
        previous = None
        for j, p in enumerate(paths):
            if set(p) != {"next", "when"} or p["next"] not in names:
                raise ValueError("无效转移 " + names[i])
            target = names.index(p["next"])
            edges.setdefault(i, set()).add(target)
            if i == target:
                warnings.append("自循环 " + names[i])
            if any(addr(x, lim) == state for x in re.findall(r"\bD[0-9]+\b", p["when"].upper())):
                raise ValueError("步条件请使用步号快照 shadow，避免同拍改写 state 后重复转移")
            cond = infix(p["when"])
            gate = ("AND", active, ("not", previous)) if previous else active
            rows += (
                note(names[i] + " → " + names[target]) + to_il(("AND", gate, cond)) + [f"MOV K{target} {state}"]
            )
            previous = ("OR", previous, cond) if previous else cond
    rows += to_il(infix(reset)) + [f"MOV K0 {state}"]
    for o, ids in outputs.items():
        rows += [("LD=" if j == 0 else "OR=") + f" {state} K{v}" for j, v in enumerate(ids)] + ["OUT " + o]
    seen = set()
    todo = [0]
    while todo:
        i = todo.pop()
        if i in seen:
            continue
        seen.add(i)
        todo.extend(edges.get(i, ()))
    warnings += ["不可达 " + n for i, n in enumerate(names) if i not in seen]
    return "\n".join(rows), warnings


def chart(steps):
    items = []
    y = 55
    width = 800
    for i, s in enumerate(steps):
        title = f"{i}   {s['name']}    " + "  ".join(s.get("outputs", []))
        if "delay" in s:
            title += f"    {s['delay']['timer']} ≥ {s['delay']['ms']} ms"
        items.append((y, title, True))
        y += 32
        for j, t in enumerate(routes(s), 1):
            items.append((y, f"{j}.   {t['when']}   →   {t['next']}", False))
            y += 26
        y += 34
    width = max(width, 120 + max(len(v) * 16 for _, v, _ in items))
    g = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{y}" style="background:#f5fafc;font:15px sans-serif;fill:#18324f"><text x="22" y="22">单活动步   /   从上到下按优先级转移</text>'
    ]
    for y, v, head in items:
        if head:
            g.append(
                f'<rect x="18" y="{y - 22}" width="{width - 36}" height="32" rx="6" fill="#d7f1e7" stroke="#197f68"/>'
            )
        g.append(f'<text x="{32 if head else 65}" y="{y}">{escape(v)}</text>')
    return "".join(g) + "</svg>"
