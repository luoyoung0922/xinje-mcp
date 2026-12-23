"""Explicit offline experiments. No serial, networking or vendor commands."""

from logic import addr, limits, span
from offline_tools import specialist, profile, numeric
from scan import signed


def run(model, steps, words, remote):
    if not 1 <= len(steps) <= 256 or len(words) + len(remote) > 4096:
        raise ValueError("实验规模超限")
    lim = limits(model)
    mem = {}
    bus = {}
    log = []
    axes = {}
    points = 0

    def word(v):
        if type(v) != int or not -32768 <= v <= 65535:
            raise ValueError("寄存器需为 16 位整数")
        return signed(v)

    for a, v in words.items():
        key = addr(a, lim, "D HD")
        if key in mem:
            raise ValueError("地址重复")
        mem[key] = word(v)
    for r in remote:
        if set(r) != {"port", "station", "address", "value"}:
            raise ValueError("从站样本需指定 port, station, address, value")
        port, station, idx = (r[k] for k in ("port", "station", "address"))
        key = (port, station, idx)
        if (
            any(type(x) != int for x in key)
            or not (1 <= port <= 255 and 1 <= station <= 247 and 0 <= idx <= 65535)
            or key in bus
        ):
            raise ValueError("无效或重复的从站样本")
        bus[key] = word(r["value"]) & 65535

    def get(a):
        if a not in mem:
            raise ValueError("缺少初始值 " + a)
        return mem[a]

    for i, step in enumerate(steps, 1):
        op = step["op"]
        raw = step["args"]
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise ValueError("args 需要字符串列表")
        if len(raw) != {"REGR": 5, "REGW": 4, "PID": 4, "DRVI": 5, "DRVA": 5}.get(op, -1):
            raise ValueError("指令或参数数目错误")
        inst = specialist(op, raw, model)["instruction"]
        a = inst.split()[1:]
        extra = set(step) - {"op", "args"}
        rec = dict(step=i, instruction=inst, ok=True)
        if op in ("REGR", "REGW"):
            if extra - {"fault"}:
                raise ValueError("通信参数错误")
            key = (int(a[-1][1:]), int(a[0][1:]), int(a[1][1:]))
            fault = step.get("fault")
            if fault not in (None, "timeout", "exception"):
                raise ValueError("故障类型错误")
            if fault:
                rec.update(ok=False, fault=fault)
            elif op == "REGW":
                bus[key] = get(a[2]) & 65535
                rec.update(value=bus[key])
            else:
                count = int(a[2][1:])
                keys = [(*key[:2], key[2] + j) for j in range(count)]
                if not all(k in bus for k in keys):
                    rec.update(ok=False, fault="unmapped")
                else:
                    writes = dict(zip(span(a[3], count), (signed(bus[k]) for k in keys)))
                    mem.update(writes)
                    rec.update(writes=writes)
        else:
            samples = step["samples"]
            points += len(samples)
            if points > 20000:
                raise ValueError("总采样点过多")
            if op == "PID":
                if extra != {"samples", "parameters"} or set(step["parameters"]) != {
                    "kp",
                    "ki",
                    "kd",
                    "dt",
                    "minimum",
                    "maximum",
                }:
                    raise ValueError("PID 需要测量样本和 kp,ki,kd,dt,minimum,maximum")
                par = dict(step["parameters"], target=get(a[0]))
                readings = [word(x) for x in samples]
                v = profile("pid", par, readings)["values"]
                mem[a[1]] = readings[-1]
                mem[a[3]] = word(round(numeric(v[-1])))
                rec.update(mv=v, written=mem[a[3]])
            else:
                if extra - {"samples", "start"} or samples != sorted(samples):
                    raise ValueError("运动实验需要递增的时间点")
                key = a[3]
                if key not in axes and "start" not in step:
                    raise ValueError("首次实验需给出轴起点 start")
                start = numeric(step.get("start", axes.get(key)))
                distance, speed, ramp = (int(x[1:]) for x in a[:3])
                if op == "DRVA":
                    distance -= start
                v = profile(
                    "motion", dict(distance=distance, speed=speed, acceleration=speed * 1000 / ramp), samples
                )["values"]
                for frame in v:
                    frame["position"] = numeric(start + frame["position"])
                axes[key] = v[-1]["position"]
                rec.update(trajectory=v, at_target=axes[key] == start + distance and v[-1]["velocity"] == 0)
        log.append(rec)
    return dict(
        ok=all(x["ok"] for x in log),
        log=log,
        words=mem,
        axes=axes,
        remote=[dict(port=p, station=s, address=i, value=v) for (p, s, i), v in sorted(bus.items())],
        scope="纯内存实验。通信故障不改目的区。每段 PID 重置积分并以样本为测量值，末值四舍六入五取偶。运动按每段静止起步、速度单位每秒、斜坡毫秒、样本秒建模。未模拟固件、特殊标志及硬件。",
    )
