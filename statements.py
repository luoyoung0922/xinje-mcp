"""Small scan-body parser. Source is data only. No external compiler invocation."""

import re
from languages import infix, to_il, source_to_il
from logic import split


def clean(c, s):
    comments = r"/\*.*?\*/|//[^\n]*" if c else r"\(\*.*?\*\)|//[^\n]*"
    s = re.sub(comments, lambda m: " " + "\n" * m[0].count("\n"), s, flags=re.S)
    if any(x in s for x in ("/*", "*/", "(*", "*)")):
        raise ValueError("注释未闭合或嵌套")
    return s.strip()


def statements(c, source, aliases=None):
    aliases = aliases or {}
    used = set()
    rows = []
    language = "C" if c else "ST"
    if len(source) > 131072:
        raise ValueError("程序过长")

    def read_expr(t):
        if re.search(r"[^A-Za-z0-9_ \t\r\n!<>=()&|+-]", t if c else re.sub(r"\.\s*Q\b", "", t, flags=re.I)):
            raise ValueError("表达式包含不支持的字符")
        if not c:
            t = re.sub(r"\b([TC]\d+)\s*\.\s*Q\b", r"\1", t, flags=re.I)
        if c and re.search(r"(?<![<>=!])=(?!=)|<>|\b(?:AND|OR|NOT)\b", t, re.I):
            raise ValueError("C 条件使用 ==、!=、&&、||、!")
        if c and re.search(r"!\s*[A-Za-z]+\d+\s*[!=<>]", t):
            raise ValueError("请用括号明确 C 取反范围")
        if not c and re.search("==|!=|&&|[|!]", t):
            raise ValueError("ST 条件使用 =、<>、AND、OR、NOT")

        def replace(e):
            if e[0] == "bit" and e[1] in aliases:
                name = e[1]
                if name in used:
                    raise ValueError("不允许多次引用边沿中间量")
                used.add(name)
                return aliases[name]
            return tuple(replace(x) if isinstance(x, tuple) else x for x in e)

        return replace(infix(t.strip()))

    def assignment(s, gate):
        if not c and gate is None:
            ton = re.fullmatch(
                r"\s*(T\d+)\s*\(\s*IN\s*:=\s*([^,;]+),\s*PT\s*:=\s*(?:T|TIME)#(\d+)(ms|s|m)\s*\)\s*", s, re.I
            )
            if ton:
                ms = int(ton[3]) * {"ms": 1, "s": 1000, "m": 60000}[ton[4].lower()]
                base = next((b for b in (100, 10, 1) if ms % b == 0 and 1 <= ms // b <= 32767), None)
                if not base:
                    raise ValueError("TON 时间无法精确表示")
                rows.extend(to_il(read_expr(ton[2])) + [f"TMR {ton[1].upper()} K{ms // base} K{base}"])
                return
            ctu = re.fullmatch(
                r"\s*(C\d+)\s*\(\s*CU\s*:=\s*([^,;]+),\s*R\s*:=\s*([^,;]+),\s*PV\s*:=\s*(\d+)\s*\)\s*", s, re.I
            )
            if ctu:
                counter = ctu[1].upper()
                if re.search(r"\bC0*" + str(int(counter[1:])) + r"\b", ctu[3], re.I):
                    raise ValueError("CTU 复位条件不可依赖自身")
                rows.extend(
                    to_il(read_expr(ctu[2]))
                    + [f"CNT {counter} K{ctu[4]}"]
                    + to_il(read_expr(ctu[3]))
                    + ["RST " + counter]
                )
                return
        m = re.fullmatch(r"\s*([a-zA-Z]+\d+)\s*" + ("=(?!=)" if c else ":=") + r"\s*(.*?)\s*", s, re.S)
        if not m:
            raise ValueError("仅支持地址赋值及 IF 分支，无法解析 " + s[:60])
        dst, rhs = m[1].upper(), m[2]
        if split(dst)[0] in ("D", "HD", "QD"):
            action = source_to_il(language, s).splitlines()
            if len(action) != 2 or action[0] != "LD SM0":
                raise ValueError("字运算仅支持赋值、加减")
            rows.extend((to_il(gate) if gate else ["LD SM0"]) + [action[1]])
        elif gate and rhs.upper() in ("TRUE", "FALSE", "1", "0"):
            rows.extend(to_il(gate) + [("SET " if rhs.upper() in ("TRUE", "1") else "RST ") + dst])
        elif gate and re.fullmatch((r"!\s*" if c else r"NOT\s+") + dst, rhs, re.I) and gate[0] == "P":
            rows.extend(to_il(gate[1]) + ["ALT " + dst])
        else:
            value = ("bit", "SM0" if rhs == "1" else "SM1") if c and rhs in ("0", "1") else read_expr(rhs)
            if gate:
                if any(x.startswith(("MEP", "MEF")) for x in to_il(gate)):
                    raise ValueError("条件保持赋值不能复制带边沿的使能")
                value = ("OR", ("AND", gate, value), ("AND", ("not", gate), ("bit", dst)))
            rows.extend(to_il(value) + ["OUT " + dst])
        return split(dst)

    s = source.strip()
    if not c:

        def cases(m):
            selector = m[1].upper()
            body = re.split(r"\bELSE\b", m[2], flags=re.I)
            if len(body) > 2 or re.search(r"\b(?:IF|CASE)\b", m[2], re.I):
                raise ValueError("暂不支持嵌套 CASE")
            values = re.split(r"(?<!\w)(-?\d+)\s*:(?!=)", body[0])
            if values[0].strip() or len(values) < 3:
                raise ValueError("CASE 需要整数标签")
            labels = set()
            parts = []
            for label, stmt in zip(values[1::2], values[2::2]):
                val = int(label)
                if val in labels or not stmt.strip():
                    raise ValueError("CASE 标签重复或语句为空")
                labels.add(val)
                parts.append(("IF" if not parts else "ELSIF") + f" {selector} = {val} THEN " + stmt)
            if len(body) == 2:
                parts.append("ELSE " + body[1])
            return " ".join(parts) + " END_IF;"

        s = re.sub(r"\bCASE\s+((?:D|HD|ID|QD)\d+)\s+OF\b(.*?)\bEND_CASE\s*;", cases, s, flags=re.S | re.I)
    cursor = 0

    def take(pat):
        nonlocal cursor
        m = re.compile(r"\s*" + pat, re.S | re.I).match(s, cursor)
        if m:
            cursor = m.end()
        return m

    def need(pat):
        m = take(pat)
        if not m:
            raise ValueError("分支结构不完整 " + s[cursor : cursor + 48])
        return m

    def block():
        prior = None
        branches = []
        while True:
            test = read_expr(need(r"\(([^;{}]+?)\)\s*\{" if c else r"([^;]+?)\bTHEN\b")[1])
            gate = ("AND", ("not", prior), test) if prior else test
            prior = ("OR", prior, test) if prior else test
            body = need(r"([^{}]+?)\}" if c else r"(.+?)\b(ELSIF|ELSE|END_IF)\b")
            branches.append((gate, body[1]))
            if c:
                if take(r"else\s+if\b"):
                    continue
                if take(r"else\s*\{"):
                    branches.append((("not", prior), need(r"([^{}]+?)\}")[1]))
            elif body[2].upper() == "ELSIF":
                continue
            elif body[2].upper() == "ELSE":
                branches.append((("not", prior), need(r"(.+?)\bEND_IF\b")[1]))
            if not c:
                need(";")
            break
        if len(branches) > 12:
            raise ValueError("IF 分支过多")
        actions = []
        for gate, body in branches:
            if not body.strip().endswith(";"):
                raise ValueError("条件体缺少分号")
            actions.extend((gate, x.strip()) for x in body.split(";") if x.strip())
        if not actions:
            raise ValueError("空条件体")
        if len(actions) > 1:
            gates = {
                split(x) for x in re.findall(r"\b[A-Z]+\d+\b", " ".join(to_il(prior))) if not x.startswith("K")
            }
            if any(x in ("MEP", "MEF") for x in to_il(prior)):
                raise ValueError("多语句分支不能复用边沿")
        for gate, stmt in actions:
            written = assignment(stmt, gate)
            if len(actions) > 1 and written in gates:
                raise ValueError("条件体改写了分支条件，请先保存条件到独立位")

    try:
        while cursor < len(s):
            if take(r"IF\b"):
                block()
            else:
                assignment(need(r"([^;{}]+);")[1], None)
    except ValueError as e:
        raise ValueError(f"程序体第 {s[:cursor].count(chr(10)) + 1} 行：{e}") from e
    if set(aliases) != used:
        raise ValueError("未使用边沿中间量")
    return "\n".join(rows)
