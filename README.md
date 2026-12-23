# xinje-mcp

面向信捷 XDPPro 的本地 MCP 服务。可以从 PLC 源码生成独立工程，检查梯级、地址和互锁，运行离线场景，并将结果导出为可离线查看的 HTML 报告。

**0.5.1** · Windows · Python 3.12 · 中文 XDPPro 3.8.0b · 29 个 MCP 工具

## 能力与限制

| 任务 | 支持范围 |
| --- | --- |
| 编程 | LD、IL、ST、C、FBD、SFC 的部分语法。转换以 IL 为中间表示，不能自动还原任意工艺步序 |
| 工程 | 读写单 PLC1 工程副本、增量编辑梯级、地址交叉引用、差异比较、注释与快照恢复 |
| 机型 | 42 个型号的本体地址检查，内置 XD1-10 和 XDH-60A32 两个空白模板。其他型号新建工程需提供同机型模板 |
| 原生 ST | XDH-60A32 支持创建首个无参数 ST 功能块，或更新符合条件的已有块。保存后回读源码，不自动编译、实例化或调用 |
| 仿真 | 定时、计数、掉电、故障注入、互锁与超时检查、位和字波形。另有 PID、运动和通信的独立内存模型 |
| 编辑器 | 单个离线 XDPPro 窗口。写入前先预览并核对版本，操作使用工程副本。原生 C、FBD、SFC 对象写入暂不支持 |

## 安装

在 Windows PowerShell 中执行以下命令。编辑器辅助程序使用 .NET Framework 4 自带的 C# 编译器构建。离线测试不需要启动 XDPPro 或连接 PLC。

```powershell
git clone https://github.com/luoyoung0922/xinje-mcp.git
Set-Location xinje-mcp
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\xdp_editor\build.cmd
& .\.venv\Scripts\python.exe -m unittest -q
& .\.venv\Scripts\python.exe .\smoke_mcp.py
```

注册到 Codex 时使用绝对路径。已有同名服务时先用 `codex mcp get xinje-xdppro` 核对启动位置。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$server = (Resolve-Path .\server.py).Path
codex mcp add xinje-xdppro -- $python $server
```

其他 MCP 客户端使用 stdio，命令为上述 Python 解释器，唯一参数为 `server.py` 的绝对路径。重新加载客户端后调用 `capabilities` 查看版本、机型和模板。

## 先试一个离线工程

把下面的参数传给 `program_bundle`。X0 启动，X1 停止，M0 自锁。四拍预期依次为关、开、开、关。

```json
{
  "model": "XD1-10",
  "language": "ST",
  "source": "M0 := (X0 OR M0) AND NOT X1;",
  "scans": [{}, {"X0": true}, {"X0": false}, {"X1": true}],
  "wave_signals": ["X0", "X1", "M0"]
}
```

返回的 `files` 包含 `Preview.html`，`project.output` 指向独立的指令表工程。检查 `omitted` 可了解哪些格式没有通过往返检查。运行结果保存在本机 `editor_jobs/`。

## 星三角 ST 功能块

用 `project_st_edit` 创建原生 FB。将 [FB_StarDelta.st](examples/FB_StarDelta.st) 的**文件内容**传给 `source`，指定 `name=FB_StarDelta`、`model=XDH-60A32` 和 `operation=create`。用 `project_read` 读取返回的工程副本，在 `pous.st` 核对源码。

示例用 M0 保持运行，M1 和 M2 分别表示星形与三角形命令。它使用全局软元件，适合单实例演示，未绑定 Y 输出。主程序不会自动调用该块。

[回归测试](test_star_delta.py) 覆盖 15 组场景。仅在测试中用虚拟 X2 模拟 SM12 时钟。10 ms 扫描下，星形持续 5.00 至 5.09 秒，切换间隔为 500 ms。测试结果仅反映离线模型。

## 设备与数据

- 默认不连接设备。MCP 的 Modbus 监控接口只读。需要时按 [配置示例](device.example.json) 准备本机 `device.local.json`。
- `prepare_transfer` 只生成限时操作单。独立的 `Operator.cmd` 可触发厂商传输命令，需现场人员单独核对和确认。包含 POU 或外部源码的工程不生成操作单。
- 示例未经过厂商编译和实机验证，不应直接下装。个人工程、设备配置、备份和运行记录请留在本机。

更多示例与参数见 [使用指南](docs/usage.md) 和 [examples](examples/)。
