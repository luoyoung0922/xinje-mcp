"""Offline diagrams and profiles, plus opt-in read-only Modbus telemetry."""

import math, threading, re
from html import escape
from pathlib import Path
from logic import limits, addr, span
from plc_io.service import ReadRequest, PlcService
from plc_io.config import Settings
from plc_io.simulator import running_simulator


def waveform(frames, signals=None):
    keys = signals or sorted(frames[0]["coils"])[:24]
    if not set(keys) <= (frames[0]["coils"].keys() | frames[0].get("words", {}).keys()):
        raise ValueError("波形须使用程序中的地址")
    if not keys or len(keys) > 32 or len(frames) * len(keys) > 240000:
        raise ValueError("请选择 1 至 32 个位信号，最多 240000 个绘图点")
    t = max(1, frames[-1]["time_ms"])
    width = 1000
    ht = 80 + 46 * len(keys)
    g = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{ht}" viewBox="0 0 {width} {ht}" style="background:#f7fafc;font:14px monospace;fill:#152e49">'
    ]
    for j in range(11):
        x = 100 + j * 86
        g.append(
            f'<path d="M{x} 40 V{ht - 18}" stroke="#d3e1ec"/><text x="{x}" y="26" text-anchor="middle">{round(t * j / 10, 1):g}</text>'
        )
    g.append('<text x="24" y="26">ms</text>')
    for i, a in enumerate(keys):
        y = 76 + i * 46
        g.append(f'<text x="24" y="{y - 6}">{escape(a)}</text>')
        if a in frames[0].get("words", {}):
            values = [f["words"][a] for f in frames]
            lo, hi = min(values), max(values)
            g.append(f'<text x="24" y="{y + 9}" font-size="10">{lo}…{hi}</text>')
            points = []
            prev = None
            for frame, v in zip(frames, values):
                if prev == v:
                    continue
                yy = y - round(26 * (v - lo) / max(1, hi - lo), 2)
                points.append(
                    f"M100 {yy}" if prev is None else f"H{100 + 860 * frame['time_ms'] / t:.2f} V{yy}"
                )
                prev = v
            g.append(f'<path d="{" ".join(points)} H960" fill="none" stroke="#3159b4" stroke-width="2"/>')
            continue
        prev = None
        d = ""
        for f in frames:
            val = f["coils"][a]
            if val != prev:
                d += ("M100 " if prev is None else f" H{100 + 860 * f['time_ms'] / t:.2f} V") + str(
                    y - int(val) * 26
                )
                prev = val
        g.append(f'<path d="{d} H960" fill="none" stroke="#007a69" stroke-width="2.5"/>')
    return "".join(g) + "</svg>"


def seq_svg(steps):
    from networks import chart

    return chart(steps)


def numeric(v):
    if type(v) not in (int, float) or not math.isfinite(v):
        raise ValueError("参数需要有限数值")
    return v


def profile(kind, cfg, values):
    if not 1 <= len(values) <= 10000:
        raise ValueError("需要 1 至 10000 个采样点")
    for v in values:
        numeric(v)

    def number(k):
        return numeric(cfg[k])

    def restrict(v):
        return max(lo, min(hi, v))

    data = []
    if kind == "scale":
        a, b, lo, hi = map(number, ["raw_min", "raw_max", "out_min", "out_max"])
        if a == b:
            raise ValueError("输入量程为零")
        data = [lo + min(1, max(0, (x - a) / (b - a))) * (hi - lo) for x in values]
    elif kind == "pid":
        kp, ki, kd, dt, sv, lo, hi = map(number, ["kp", "ki", "kd", "dt", "target", "minimum", "maximum"])
        if dt <= 0 or lo >= hi:
            raise ValueError("PID 采样或输出范围错误")
        prev = values[0]
        integral = 0.0
        for pv in values:
            err = sv - pv
            delta = ki * dt * err
            base = kp * err - kd * (pv - prev) / dt + integral
            if not (base + delta > hi and delta > 0 or base + delta < lo and delta < 0):
                integral += delta
            data.append(restrict(kp * err - kd * (pv - prev) / dt + integral))
            prev = pv
    elif kind == "motion":
        distance, v, a = map(number, ["distance", "speed", "acceleration"])
        if v <= 0 or a <= 0 or min(values) < 0:
            raise ValueError("速度与加速度须为正，时间非负")
        L = abs(distance)
        sign = 1 if distance >= 0 else -1
        peak = min(v, math.sqrt(L * a))
        ta = peak / a
        cruise = (L - peak * ta) / peak if peak else 0
        total = 2 * ta + cruise
        for t in values:
            if t < ta:
                x = 0.5 * a * t * t
                u = a * t
            elif t < ta + cruise:
                x = 0.5 * a * ta**2 + peak * (t - ta)
                u = peak
            elif t < total:
                x = L - 0.5 * a * (total - t) ** 2
                u = a * (total - t)
            else:
                x = L
                u = 0
            data.append(dict(t=t, position=x * sign, velocity=u * sign))
    else:
        raise ValueError("仅支持 scale、pid、motion")
    return dict(
        kind=kind,
        values=data,
        scope="离线工程计算。PID 为带限幅的离散模型，运动为三角或梯形速度规划，未接设备。",
    )


def specialist(op, args, model):
    lim = limits(model)

    def k(a, lo, hi):
        if not re.fullmatch("K-?[0-9]{1,10}", a) or not lo <= int(a[1:]) <= hi:
            raise ValueError(f"常数需要 K{lo} 至 K{hi}")
        return a

    def word(a, size=1):
        return addr(a, lim, "D HD", size)

    if op == "PID":
        sv, pv, param, mv = args
        a = [word(sv), word(pv), word(param, 70), word(mv)]
        if len(set(span(a[2], 70) + [a[0], a[1], a[3]])) != 73:
            raise ValueError("PID 参数区与其他操作数重叠")
        note = "按顺序为目标、测量、参数首地址、结果。需另行配置 70 字参数区。"
    elif op in ("REGR", "REGW"):
        station = k(args[0], 1, 247)
        remote = k(args[1], 0, 65535)
        port = k(args[-1], 1, 255)
        if op == "REGR":
            if len(args) != 5:
                raise ValueError("REGR 需 5 个操作数")
            count = k(args[2], 1, 125)
            if int(count[1:]) + int(remote[1:]) > 65536:
                raise ValueError("远端范围越界")
            a = [station, remote, count, word(args[3], int(count[1:])), port]
        else:
            if len(args) != 4:
                raise ValueError("REGW 需 4 个操作数")
            a = [station, remote, word(args[2]), port]
        note = "仅生成通讯指令文本，需核对端口和从站地址。"
    elif op in ("DRVI", "DRVA"):
        pos, speed, ramp, pulse, direction = args
        if model.startswith(("XD1-", "XL1-")):
            raise ValueError("当前机型不提供该运动模板")
        a = [
            k(pos, -2147483647, 2147483647),
            k(speed, 1, 2147483647),
            k(ramp, 1, 32767),
            addr(pulse, lim, "Y"),
            addr(direction, lim, "Y"),
        ]
        if a[-2] == a[-1]:
            raise ValueError("脉冲和方向输出重复")
        note = "脉冲轴模板，未校验晶体管输出、轴组、行程或限位。"
    else:
        raise ValueError("可用 PID、REGR、REGW、DRVI、DRVA")
    return dict(instruction=" ".join([op] + a), note=note, offline_only=True, validated_by_vendor=False)


_device = None
lock = threading.RLock()


def telemetry(action, requests, samples, interval):
    global _device
    with lock:
        if action == "self_test":
            with running_simulator() as server:
                client = PlcService(Settings(host="127.0.0.1", port=server.server_address[1]))
                try:
                    client.connect()
                    return dict(
                        loopback=True,
                        read=client.read(ReadRequest(area="holding_registers", address=0, count=4)),
                        bits=client.read(ReadRequest(area="discrete_inputs", address=0, count=4)),
                    )
                finally:
                    client.disconnect()
        if action == "disconnect":
            if _device:
                _device.disconnect()
            _device = None
            return dict(handle_open=False)
        file = Path(__file__).with_name("device.local.json")
        if action == "status":
            return dict(configured=file.is_file(), device=_device.status() if _device else None, read_only=True)
        if not file.is_file():
            raise ValueError("未配置本地 device.local.json，不连接任何设备")
        if action == "connect":
            if _device:
                return _device.status()
            cfg = Settings.model_validate_json(file.read_text("utf-8-sig"))
            if cfg.allow_writes or cfg.write_ranges:
                raise ValueError("只允许只读配置")
            client = PlcService(cfg)
            try:
                result = client.connect()
            except Exception:
                client.disconnect()
                raise
            _device = client
            return result
        if not _device:
            raise ValueError("需要先明确调用 connect")
        reqs = [ReadRequest.model_validate(r) for r in requests]
        if not 1 <= len(reqs) <= 16:
            raise ValueError("需要 1 至 16 个地址请求")
        if action == "identify":
            if len(reqs) != 1 or reqs[0].count > 32:
                raise ValueError("需要一段明确映射的 ASCII 机型寄存器，最多 32 字")
            area, _ = _device.resolve(reqs[0])
            if area not in ("holding_registers", "input_registers"):
                raise ValueError("需要字寄存器")
            sample = _device.read(reqs[0])
            raw = b"".join(int(v).to_bytes(2, "big") for v in sample["values"])
            label = raw.strip(b"\0 ").decode("ascii")
            if not re.fullmatch("[A-Za-z0-9._/-]{2,64}", label):
                raise ValueError("非 ASCII 型号或映射错误")
            return dict(reported_label=label, readback=sample, verified_hardware_identity=False)
        if action == "read":
            return _device.batch_read(reqs)
        if action == "watch":
            return _device.watch(reqs, samples, interval)
        raise ValueError("无该项设备能力")
