"""Import a bounded set of ST and C scan statements without evaluating code."""

import re
from statements import clean, statements
from logic import parse
from languages import to_il


def body_to_il(language, source, model="XD1-10"):
    c = language == "C"
    s = clean(c, source)
    wrapped = s.startswith("#include") if c else s.upper().startswith("PROGRAM")
    if not wrapped:
        return statements(c, s)
    if wrapped:
        if c:
            pre, sep, s = s.partition("void plc_scan(uint32_t scan_ms) {")
            if (
                not sep
                or not s.endswith("}")
                or any(
                    not re.fullmatch(
                        r"#include <std(int|bool)\.h>|/\* Offline scan model\. Inputs set by caller\. \*/|(?:bool|int16_t|uint32_t) [A-Za-z_0-9]+;",
                        v.strip(),
                    )
                    for v in pre.splitlines()
                    if v.strip()
                )
            ):
                raise ValueError("不支持的 C 程序头或函数")
            s = s[:-1].strip().removeprefix("(void)scan_ms;")
        else:
            m = re.fullmatch(
                r"PROGRAM\s+\w+\s+VAR\s+((?:\w+\s*:\s*(?:INT|BOOL|TON|CTU|F_TRIG|R_TRIG)\s*;\s*)*)END_VAR\s+(.*?)\s*END_PROGRAM",
                s,
                re.I | re.S,
            )
            if not m:
                raise ValueError("不支持的 ST 声明或程序体")
            s = m[2]
    if not re.search(r"\b(timer_|count_|edge\d+_|initial_scan\b|SM[0-3]\s*:?=(?!=))", s, re.I):
        return statements(c, s)
    lines = [v.strip() for v in s.strip().splitlines() if v.strip()]
    code = []
    skip = set()
    aliases = {}
    seen = set()

    def condition(q):
        expr = parse(statements(c, "M0" + (" = " if c else " := ") + q + ";", aliases), model)[0].expr
        aliases.clear()
        return expr

    def set_line(name, rhs):
        return name + (" = " if c else " := ") + rhs + ";"

    def conditional(q, stmt):
        return f"if ({q}) {{ {stmt} }}" if c else f"IF {q} THEN {stmt} END_IF;"

    for i, line in enumerate(lines):
        if i in skip:
            continue
        try:
            if wrapped and line in (
                [
                    "SM0 = true;",
                    "SM1 = false;",
                    "SM2 = !initial_scan;",
                    "SM3 = initial_scan;",
                    "initial_scan = true;",
                ]
                if c
                else [
                    "SM0 := TRUE;",
                    "SM1 := FALSE;",
                    "SM2 := NOT initial_scan;",
                    "SM3 := initial_scan;",
                    "initial_scan := TRUE;",
                ]
            ):
                continue
            edge = re.fullmatch(r"(edge\d+)_q (?:=|:=) (.+);", line)
            if edge:
                name = edge[1]
                if name in seen:
                    raise ValueError("边沿标识重复")
                seen.add(name)
                nxt = lines[i + 1]
                v = re.fullmatch(name + r" (?:=|:=) \((.+)\);", nxt)
                if not v or nxt != set_line(name, "(" + v[1] + ")"):
                    raise ValueError("边沿更新不匹配")
                neg, conj = ("!", " && ") if c else ("NOT ", " AND ")
                k = "P" if line == set_line(name + "_q", f"({v[1]}){conj}{neg}{name}") else "F"
                if k == "F" and line != set_line(name + "_q", f"{neg}({v[1]}){conj}{name}"):
                    raise ValueError("边沿逻辑不匹配")
                # Keep sibling edge outputs until their common consumer.
                names = {a: aliases.pop(a) for a in list(aliases) if re.search(r"\b" + a + r"\b", v[1], re.I)}
                sub = parse(statements(c, set_line("M0", v[1]), names), model)[0].expr
                aliases[name.upper() + "_Q"] = (k, sub, i)
                skip.add(i + 1)
                continue
            counter = re.search(r"\b(edge\d+_q) (?:&&|AND) \(count_(C\d+) < 32767\)", line)
            if counter:
                e, d = counter.groups()
                cv = "count_" + d
                expected = conditional(
                    e + (" && " if c else " AND ") + "(" + cv + " < 32767)", set_line(cv, cv + " + 1")
                )
                pv = re.search(r">= (\d+)\);$", lines[i + 1])
                if line != expected or not pv or lines[i + 1] != set_line(d, f"({cv} >= {pv[1]})"):
                    raise ValueError("计数器结构不一致")
                expr = condition(e)
                if expr[0] != "P":
                    raise ValueError("计数器必须使用上升沿")
                code += to_il(expr[1]) + [f"CNT {d} K{pv[1]}"]
                skip.add(i + 1)
                continue
            reset = re.fullmatch(
                r"if \((.+)\) \{ (?:timer_|count_)([TC]\d+) = 0; \2 = false; \}"
                if c
                else r"IF (.+) THEN (?:timer_|count_)([TC]\d+)(?: := 0|\(IN := FALSE, PT := T#0ms\)); \2 := FALSE; END_IF;",
                line,
            )
            if reset:
                q, d = reset.groups()
                reset_stmt = (
                    set_line("count_" + d, "0")
                    if d.startswith("C")
                    else (set_line("timer_" + d, "0") if c else f"timer_{d}(IN := FALSE, PT := T#0ms);")
                )
                if line != conditional(q, reset_stmt + " " + set_line(d, "false" if c else "FALSE")):
                    raise ValueError("复位结构错误")
                code += to_il(condition(q)) + ["RST " + d]
                continue
            timer = (
                re.fullmatch(
                    r"if \(!\((.+)\)\) \{ timer_(T\d+)=0; \} else if \(!timer_\2\) \{ timer_\2=1; \} else if \(timer_\2<=(\d+)u\) \{ timer_\2\+=scan_ms; \}",
                    line,
                )
                if c
                else re.fullmatch(r"timer_(T\d+)\(IN := (.+), PT := T#(\d+)ms\);", line, re.I)
            )
            if timer:
                cond, dest = (timer[1], timer[2]) if c else (timer[2], timer[1])
                ms = int(timer[3])
                output = f"{dest} = (timer_{dest} > {ms}u);" if c else f"{dest} := timer_{dest}.Q;"
                if lines[i + 1] != output:
                    raise ValueError("定时器输出不匹配")
                skip.add(i + 1)
                base = next(b for b in [100, 10, 1] if ms % b == 0)
                code += to_il(condition(cond)) + [f"TMR {dest} K{ms // base} K{base}"]
                continue
            code += statements(c, line, aliases).splitlines()
            aliases.clear()
        except (ValueError, IndexError) as err:
            raise ValueError(f"程序体第 {i + 1} 行无法转换：{err}") from err
    if aliases:
        raise ValueError("未使用边沿输出")
    return "\n".join(code)
