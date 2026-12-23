"""Self-contained, script-free HTML preview of generated offline artifacts."""

from html import escape
import json

STYLE = """
*{box-sizing:border-box} body{margin:0;background:#f3f6f9;color:#17334a;font:15px/1.65 "Microsoft YaHei",sans-serif}
main{width:min(1190px,96%);margin:28px auto 66px} header{padding:26px 32px;background:#103450;color:white;border-radius:14px}
h1{font-size:26px;letter-spacing:.02em;margin:10px 0} h2{font-size:19px} p{margin:6px 0} small{font:13px Consolas,monospace;letter-spacing:.07em;color:#8de4cf}
.bar{display:flex;gap:16px 36px;flex-wrap:wrap;margin:20px 0;font-size:14px}
b{color:#087462;font:600 20px Consolas,monospace} .tabs{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
label{cursor:pointer;padding:7px 15px;background:white;border-radius:8px;color:#315069;border:1px solid #dae2e8}
input{position:absolute;opacity:0;width:1px}input:focus-visible+label{outline:2px solid #174}input:checked+label{color:white;background:#096d63}
section{display:none;order:9;width:100%;background:white;margin:5px 0;padding:18px;border:1px solid #dae2e8;border-radius:12px}
input:checked+label+section{display:block} .scroll,pre{overflow:auto}pre{font:15px/1.6 Consolas,monospace;background:#f3f8fb;padding:16px;border-radius:7px}
table{border-collapse:collapse;width:100%;text-align:center;font:14px/1.6 Consolas,monospace}th,td{padding:6px 10px;border-bottom:1px solid #dce6eb;white-space:nowrap}
th{background:#f2f6fa}td.on{background:#cff0e5;color:#085c48;font-weight:700}details{margin:15px 0}summary{cursor:pointer;color:#066556}
aside{padding:15px 0;color:#526e81;font-size:13px} svg{display:block} .fit svg{width:100%;height:auto;min-width:690px}
"""


def page(data, result):
    a = result["analysis"]
    count = result["scans_compared"]
    parts = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\';style-src \'unsafe-inline\'"><title>信捷 MCP · 离线程序报告</title><style>'
        + STYLE
        + "</style><main>",
        "<header><small>XINJE &nbsp; / &nbsp; XDPPRO MCP &nbsp; 0.5.1</small>",
        f"<h1>{escape(result['model'])} · {escape(result['language'])} 离线程序报告</h1>",
        "<p>"
        + ("已回读独立工程副本" if result["project_readback"] else "仅导出程序文件")
        + " · 未经 XDPPro 厂商编译验证 · 未连接 PLC</p></header>",
        '<div class="bar">'
        + "".join(
            f"<span><b>{n}</b> {k}</span>"
            for n, k in [
                (a["networks"], "梯级"),
                (a["instructions"], "指令"),
                (len(a["written"]), "写入地址"),
                (count, "对照扫描"),
                (len(result["roundtrip"]), "种格式回读"),
            ]
        )
        + "</div>",
    ]
    if result["omitted"] or result["sequence_warnings"]:
        parts.append(
            "<p>请检查省略项和步序提示</p><pre>"
            + escape(json.dumps([result["omitted"], result["sequence_warnings"]], ensure_ascii=False, indent=2))
            + "</pre>"
        )
    parts.append('<div class="tabs">')
    tabs = []

    def text(s):
        return "<pre>" + escape(s) + "</pre>"

    def image(key):
        return '<div class="scroll' + (" fit" if key == "Timing.svg" else "") + '">' + data[key] + "</div>"

    if count:
        sim = json.loads(data["Scans.json"])
        frames = sim["result"]["trace"]
        keys = sorted(frames[0]["coils"]) + sorted(frames[0]["words"])
        s = [
            f"<p>扫描周期 {sim['scan_ms']} ms，回读后逐拍一致的格式为 "
            + escape("、".join(result["roundtrip"]) or "无")
            + "。</p>"
        ]
        if "Timing.svg" in data:
            s.append(image("Timing.svg"))
        s.append(
            '<h2>扫描记录</h2><div class="scroll"><table><tr><th>扫描</th><th>ms</th>'
            + "".join("<th>" + escape(k) + "</th>" for k in keys[:32])
            + "</tr>"
        )
        for f in frames[:200]:
            v = {**f["coils"], **f["words"]}
            s.append(
                f"<tr><td>{f['scan']}</td><td>{f['time_ms']}</td>"
                + "".join(
                    ('<td class="on">' if v[k] is True else "<td>") + str(int(v[k])) + "</td>"
                    for k in keys[:32]
                )
                + "</tr>"
            )
        s.append(
            "</table></div><aside>绿色表示位信号为 1。表格最多展示前 200 拍、32 个地址。完整记录见 Scans.json。</aside>"
        )
        tabs.append(("波形与扫描", "".join(s)))
    for key, title, raw in [
        ("Steps.svg", "SFC 顺控", "Steps.sfc.json"),
        ("LD.svg", "LD 梯形图", "Program.ld.json"),
        ("FBD.svg", "FBD 功能块", "Program.fbd.json"),
    ]:
        if key in data:
            tabs.append(
                (title, image(key) + "<details><summary>展开 JSON</summary>" + text(data[raw]) + "</details>")
            )
    for key, title in [
        ("Program.il", "IL 指令表"),
        ("Program.st", "ST 结构化文本"),
        ("Program.c", "C 扫描函数"),
    ]:
        if key in data:
            tabs.append((title, text(data[key])))
    tabs.append(("地址检查", text(json.dumps(a, ensure_ascii=False, indent=2))))
    for i, (name, body) in enumerate(tabs):
        parts.append(
            f'<input type="radio" name="view" id="v{i}" {"checked" if i == 0 else ""}><label for="v{i}">{name}</label><section>{body}</section>'
        )
    return (
        "".join(parts)
        + "</div><aside>图形为逻辑示意。对照范围限给定场景和内部解释器支持的指令。报告可离线打开。</aside></main></html>"
    )
