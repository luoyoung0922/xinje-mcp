"""Bounded, offline scan interpreter. No device access."""

from logic import parse, split, COMPARE, SHIFTS, op_info, span, addr, limits, B
import operator


def signed(x, w=1):
    mask = 1 << (16 * w - 1)
    return ((int(x) + mask) % (mask * 2)) - mask


def simulate(
    il,
    scans,
    initial=None,
    scan_ms=10,
    model="XD1-10",
    interlocks=None,
    stalls=None,
    trace_limit=5000,
    watch=None,
):
    ns = parse(il, model)
    if any(v.startswith("SM") and v not in ("SM0", "SM1", "SM2", "SM3") for n in ns for v in n.reads):
        raise ValueError("仅支持模拟 SM0–SM3")
    if len(scans) * sum(len(n.code) for n in ns) > 8000000:
        raise ValueError("仿真程序与扫描组合过长")
    lim = limits(model)
    if not 1 <= scan_ms <= 10000 or not 1 <= len(scans) <= 100000:
        raise ValueError("扫描长度或间隔超出范围")
    groups = {}
    dirty = set()
    for n in ns:
        if n.expr:
            groups.setdefault(n.scope, []).append(n)
        dirty.update(n.writes)
    watches_set = {addr(k, lim, B + " D HD ID QD") for k in watch or []}
    if len(watches_set) > 32 or watches_set - set().union(*(n.reads | n.writes for n in ns)):
        raise ValueError("仅允许观察程序涉及的 1 至 32 个地址")
    dirty.update(watches_set)
    mem = {}
    timers = {}
    counts = {}
    edge = {}
    faults = {}
    stallcounts = {}
    trace = []
    errors = []

    def update(d, init=False):
        if not isinstance(d, dict) or len(d) > 2048:
            raise ValueError("需要地址值表")
        keys = set()
        for k, v in d.items():
            a = addr(k, lim)
            r = split(a)[0]
            if a in keys:
                raise ValueError("地址别名重复 " + a)
            keys.add(a)
            if r in ("C", "T", "P", "SM") or not init and r not in ("X", "ID", "D", "HD"):
                raise ValueError("输入或初始地址不合法 " + a)
            if r in B.split():
                if type(v) != bool:
                    raise ValueError(a + " 需要布尔值")
            elif type(v) != int or not -32768 <= v <= 65535:
                raise ValueError(a + " 需要整数")
            mem[a] = v if type(v) == bool else signed(v)

    update(initial or {}, True)

    def bit(a):
        return bool(faults.get(a, mem.get(a, False)))

    def val(a, w=1):
        if a.startswith("K"):
            return int(a[1:])
        return signed(sum((mem.get(v, 0) & 65535) << (16 * j) for j, v in enumerate(span(a, w))), w)

    def write(a, v, w=1):
        for j, b in enumerate(span(a, w)):
            mem[b] = signed(v >> (j * 16))

    def pulse(key, v, rising=True):
        prev = edge.get(key, False)
        edge[key] = v
        return v and not prev if rising else prev and not v

    def calc(e):
        k = e[0]
        if k == "bit":
            return bit(e[1])
        if k == "cmp":
            return COMPARE[e[1]](val(e[2]), val(e[3]))
        a = calc(e[1])
        if k == "not":
            return not a
        if k in ("P", "F"):
            return pulse(("contact", e[2]), a, k == "P")
        b = calc(e[2])
        return a and b if k == "AND" else a or b

    def execute(tag):
        nonlocal fuel
        for n in groups.get(tag, []):
            fuel -= 1
            if fuel < 0:
                raise ValueError("超出 3,000,000 次梯级计算预算，请减少扫描或调用次数")
            on = calc(n.expr)
            op = n.op
            a = n.args[0]
            r = split(a)[0] if not a.startswith("K") else "K"
            trig = pulse(n.lineno, on, op != "PLF")
            if op == "CALL":
                if on:
                    execute(a)
            elif op == "OUT":
                mem[a] = on
            elif op in ("PLS", "PLF"):
                mem[a] = trig
            elif op == "ALT":
                if trig:
                    mem[a] = not bit(a)
            elif op in ("SET", "RST"):
                if on:
                    mem[a] = op == "SET"
                    if r == "T":
                        timers.pop(a, None)
                    if r == "C":
                        counts.pop(a, None)
            elif op.startswith("TMR"):
                t = val(n.args[1]) * val(n.args[2])
                if t <= 0:
                    raise ValueError("定时值必须为正")
                if on:
                    prev = timers.get(a, 0)
                    timers[a] = min(
                        t, prev + (scan_ms if a in timers and (op == "TMR" or prev_on.get(n.lineno)) else 0)
                    )
                elif op == "TMR":
                    timers.pop(a, None)
                prev_on[n.lineno] = on
                mem[a] = timers.get(a, 0) >= t
            elif op == "CNT":
                preset = val(n.args[1])
                if preset < 1:
                    raise ValueError("计数预设须为正")
                if trig:
                    counts[a] = min(32767, counts.get(a, 0) + 1)
                mem[a] = counts.get(a, 0) >= preset
            elif op in ("SFTL", "SFTR"):
                if trig:
                    dst = span(n.args[1], val(n.args[2]))
                    size = val(n.args[3])
                    before = list(map(bit, dst))
                    xs = list(map(bit, span(a, size)))
                    mem.update(zip(dst, (xs + before[:-size]) if op == "SFTL" else (before[size:] + xs)))
            elif op in SHIFTS:
                if trig:
                    x = val(a) & 65535
                    shift = val(n.args[1])
                    write(
                        a,
                        {
                            "SHL": x << shift,
                            "LSL": x << shift,
                            "SHR": signed(x) >> shift,
                            "LSR": x >> shift,
                            "ROL": (x << shift) | (x >> (16 - shift)),
                            "ROR": (x >> shift) | (x << (16 - shift)),
                        }[op],
                    )
            elif on:
                base, w = op_info(op)
                x = val(a, w)
                dest = n.args[-1]
                if base in ("INC", "DEC", "MOV"):
                    write(dest, x + {"INC": 1, "DEC": -1, "MOV": 0}[base], w)
                else:
                    y = val(n.args[1], w)
                    if base == "DIV":
                        if not y:
                            raise ValueError(f"第 {i} 拍，第 {n.lineno} 行除数为 0")
                        q = abs(x) // abs(y) * (-1 if x * y < 0 else 1)
                        write(dest, q, w)
                        write(span(dest, 2 * w)[w], x - q * y, w)
                    else:
                        z = {
                            "ADD": operator.add,
                            "SUB": operator.sub,
                            "MUL": operator.mul,
                            "WAND": operator.and_,
                            "WOR": operator.or_,
                            "WXOR": operator.xor,
                        }[base](x, y)
                        write(dest, z, 2 * w if base == "MUL" else w)

    def paired(pair):
        if len(pair) != 2:
            raise ValueError("互锁需指定两个位地址")
        return tuple(addr(a, lim, B) for a in pair)

    pairs = [paired(p) for p in interlocks or []]
    watches = [(*paired((v["when"], v["until"])), int(v["max_scans"])) for v in stalls or []]
    referenced = set().union(*(n.reads | n.writes for n in ns))
    if any(
        a == b or any(not x.startswith("X") for x in {a, b} - referenced)
        for a, b in pairs + [v[:2] for v in watches]
    ):
        raise ValueError("互锁及超时检查需指定程序中的位或外部 X 输入")

    if any(t < 1 for _, _, t in watches):
        raise ValueError("超时阈值应为正扫描数")

    def issue(reason):
        nonlocal total
        total += 1
        if len(errors) < 200:
            errors.append({"scan": i, "reason": reason})

    boot = True
    prev_on = {}
    fuel = 3000000
    total = 0
    if len(dirty) * min(trace_limit, len(scans)) > 600000:
        raise ValueError("返回值过多，请降低 trace_limit")
    for i, s in enumerate(scans, 1):
        if "inputs" not in s and not any(k in s for k in ("force", "power_cycle")):
            s = {"inputs": s}
        if "power_cycle" in s and type(s["power_cycle"]) != bool:
            raise ValueError("power_cycle 需要布尔值")
        if set(s) - {"inputs", "power_cycle", "force"}:
            raise ValueError("未知仿真选项")
        if s.get("power_cycle"):
            mem = {k: v for k, v in mem.items() if k.startswith(("HM", "HD", "X", "ID"))}
            timers.clear()
            counts.clear()
            edge.clear()
            prev_on.clear()
            stallcounts.clear()
            faults.clear()
            boot = True
        update(s.get("inputs", {}))
        mem.update(SM0=True, SM1=False, SM2=boot, SM3=not boot)
        boot = False
        for k, v in s.get("force", {}).items():
            a = addr(k, lim, "X M HM Y")
            if v is None:
                faults.pop(a, None)
            elif type(v) == bool:
                faults[a] = v
            else:
                raise ValueError("离线故障注入需要布尔值或 null")
        execute("main")
        for a, b in pairs:
            if bit(a) and bit(b):
                issue(f"互锁冲突 {a} / {b}")
        for a, b, t in watches:
            key = (a, b)
            stallcounts[key] = stallcounts.get(key, 0) + 1 if bit(a) and not bit(b) else 0
            if stallcounts[key] == t + 1:
                issue(f"等待超时 {a} → {b}")
        if i <= trace_limit or i == len(scans):
            trace.append(
                dict(
                    scan=i,
                    time_ms=(i - 1) * scan_ms,
                    coils={k: bit(k) for k in sorted(dirty) if split(k)[0] in B.split()},
                    words={k: mem.get(k, 0) for k in sorted(dirty) if split(k)[0] not in B.split()},
                    active_timer_ms=timers.copy(),
                    counts=counts.copy(),
                )
            )
    return dict(
        trace=trace,
        scans=len(scans),
        truncated=len(trace) < len(scans),
        violations=errors,
        violation_count=total,
        ok=not total,
        note="离线离散模型。首拍定时从零起，计数饱和；只模拟 SM0–SM3，掉电仅保留 HM/HD。未模拟硬件响应及状态标志。",
    )
