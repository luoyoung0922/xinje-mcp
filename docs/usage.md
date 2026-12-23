# 信捷 MCP 使用指南

## 先试这三句

- 用信捷 MCP 读取已保存的星三角 .xdp，列出每个梯级、定时器、地址和注释。不要改工程。
- 为 M1 和 M2 做互锁测试。先运行原始场景，再注入 M1 粘连故障，给出触发冲突的扫描序号和波形。
- 把这段 ST 转成 IL 和梯形图，做 4 拍测试，只生成独立副本。代码为 `M0 := (X0 OR M0) AND NOT X1;`

## 0.5.1 原生 ST 功能块和 XDH

project_read 在 pous.st 返回明文 ST 源码。project_st_edit 仅支持 XDH-60A32 的无参数 ST 功能块。新建示例为 {"model":"XDH-60A32","name":"RunLatch","source":"M0 := (X0 OR M0) AND NOT X1;"}。此操作在空模板新增首个功能块。修改已有块时填 operation=replace、path、revision 和原有名称。仅支持未编译、无标记、无保护的简单结构，输出唯一副本。project_diff 可检查变化，project_restore 可恢复。通过 ST 语句体子集检查后，原文保存在原生 ST 功能块。不会创建实例或调用，不会编译。主程序为空时没有运行逻辑。simulate_project 和 project_cross_reference 仅处理梯形图及指令表模块。要模拟独立块，请使用 st.il_preview 和 simulate_il。

program_bundle 和 write_program_current 会将支持的 ST 语句转换为主程序 IL。要看原生 ST 功能块，请用 project_st_edit。ST 新增 CASE D0 OF 0: D1:=9; 1: D1:=12; ELSE D1:=-2; END_CASE; 形式的整数选择。不支持嵌套 CASE。

XDH-30A16、30A16L、60T4、60A32、60A64 的本体地址依据基本指令手册第 24 至 26 页和硬件手册的型号表。XDH-60A32 的本体输入 X0 至 X43、输出 Y0 至 Y27 按八进制编号。仅提供 XDH-60A32 的同型空白模板。具体固件功能需另行核实。

## 0.5 新增工具

| 工具 | 用法 |
|---|---|
| program_bundle | 六种语言任一受支持输入转换为 IL，默认从模板新建 .xdp 并回读。输出 Preview.html、源码、示意图和可用的各格式文件。提供 scans 时对回读的每种格式逐拍核对。遇到互锁冲突不建工程，部分格式不能往返时 ok=false、created=true，详见 omitted。只要源码用 create_project=false |
| project_cross_reference | 读取工程并按地址列出各模块、梯级、读写动作和注释。addresses 可过滤。核对 skipped_modules、other_sources 和 multiple_module_writers |
| simulate_project | 按 .xdp 实际机型模拟指定模块。可用 revision 锁定版本。只运行一个模块，excluded_modules 列出未参与模块 |
| editor_status | 仅读当前离线 PLC1 编辑页和已有错误，不切换视图，不触发语法检查。错误可能已过期。没有符合条件的页面时返回原因 |
| write_program_current | 六语言子集转为 IL 后走空白页预览及独立副本写入流程。默认 apply=false。明确要求写入时提交同一源码、机型和预览 revision 作为 expected_revision。已有内容应使用 edit_current_program |
| simulate_specialized | 使用内存字表和虚拟从站模拟 REGR、REGW、PID、DRVI、DRVA。与厂商指令参数区、硬件和设备接口隔离 |

### 离线示例

把 examples/Branch.sfc.json 的文件内容作为 source 字符串，language 选 SFC，scans 使用 examples/Branch.scans.json 数组，scan_ms 设 100，wave_signals 填 ["X0","X1","X2","D0","M0","M1","M2","T0"]，interlocks 填 [["M0","M1"],["M0","M2"],["M1","M2"]]。调用 program_bundle，查看返回的 files 中的 Preview.html。D0 依次为 0、1、1、1、1、2、2、0、3、3、0。X2 与 X0 同拍有效时故障优先。T0 在进入运行步的下一拍开始计时，300 ms 后转入完成步。报告的对照基于回读后的 IL。未传入扫描时只做回读，不比较轨迹。

以下为 simulate_specialized 的纯内存请求。前两步模拟写入和读回，最后一步注入超时，D1 保持原值。

~~~json
{"model":"XD1-10","words":{"D0":42},"steps":[
  {"op":"REGW","args":["K1","K5","D0","K2"]},
  {"op":"REGR","args":["K1","K5","K1","D1","K2"]},
  {"op":"REGR","args":["K1","K5","K1","D1","K2"],"fault":"timeout"}
]}
~~~

可传 remote 数组，每项含 port、station、address、value 四个整数。PID 用 words 中的目标字和测量 samples，parameters 含 kp、ki、kd、dt、minimum、maximum，dt 单位秒，每组独立计算。运动模型第一次指定 start，samples 为经过的秒数，按斜坡时间毫秒、速度每秒生成轨迹。每段从静止起步，下一段默认沿用上段最后一个采样位置。适用于离线学习，未验证真实运动轴或厂商寻址。

## 编程语言

`translate_program` 的 source 参数为字符串。结构化输入传 JSON 字符串。model 默认 XD1-10。所有受支持输入都经过 IL 解析和地址检查。

| 语言 | 可输入的内容 | 可输出的内容 |
|---|---|---|
| LD / LAD | 每条梯级指定 branches、coil、action。并联支路内部串联，! 常闭、^ 上升沿、~ 下降沿 | 可再导入的 LD1 串并联树 JSON、SVG 逻辑示意图及 IL。原生梯形图由 XDPPro 转换保存 |
| IL | XD 指令子集，分号或双斜线为注释 | 规范化指令表及受支持的 .xdp 副本 |
| ST | 赋值、布尔表达式、比较、多行 IF/ELSIF/ELSE、地址命名的 TON/CTU 和生成的 PROGRAM 结构 | IEC 风格程序草稿，包括 TON 及边沿块。未用厂商 ST 编译器验收 |
| C | 赋值、比较、带花括号的 if/else if/else和部分生成的扫描函数 | 可用 C99 编译的离线扫描函数 plc_scan，输入由调用方设置 |
| FBD | 有序网络 JSON，每个网络含 nodes、root、action，允许布尔门、边沿和比较块 | 可往返的 JSON 和 SVG 功能块示意图 |
| SFC | steps、state、shadow、reset。单活动步，每步按数组顺序选择首个满足的转移，可指定延时，第一步为复位步 | SVG 顺控图、顺控 IL，可继续导出 ST、C、LD、FBD |

LD 旧版 branches 数组仍可用。0.5 起 target=LD 的 source 为 LD1 JSON，取纯文本请读取 il 字段。LD1 每梯级包含 circuit、action、comment，线路节点可用 series、parallel、NOT、P、F、CMP。SFC 保留 next 和 when 写法，也可指定 transitions 数组，每项为 next 和 when。delay 例如 {"timer":"T0","ms":300}。复位在正常转移后执行。不能从任意程序推断工艺步。

ST 可写 T0(IN := X0, PT := T#300ms); C0(CU := X2, R := X1, PV := 2); M0 := T0.Q AND C0.Q;。条件体不支持嵌套和改写多语句分支本身的条件。边沿、交替、计数、复位可以导出到 ST/C 再读回。计时可能换算成等效时基，脉冲可能展开为边沿条件加线圈。变量预设、累积定时及部分算术或子程序无法导出到所有格式。

这些是各语言的子集，不能任意导入复杂 C 或 ST 工程。部分输出无法反向解析。SFC 只从显式步序生成，不能从任意 IL 反推工艺。图形采用本工具的 JSON 和 SVG。原生 ST 功能块仅由独立的 project_st_edit 处理。尚未实现原生 C、FC、FBD、SFC 对象写入。SVG 和 .c 文件不能当作原生 .xdp 打开。C 模型的 I/O 为独立变量，正常输入、初始状态、扫描周期和数值范围由调用方提供。

`examples` 包含自锁、星三角、三步顺控示例。Steps.sfc.json 的 D0 保存步号，D1 保存本拍初始步号，避免一拍越过多步。选择现场寄存器前先检查冲突。

## 工具一览

| 任务 | 工具和边界 |
|---|---|
| 支持列表 | capabilities 返回 42 个型号本体点数与 73 个指令拼写，含比较变体。未覆盖所有固件、扩展板和高速功能。XD5 的 D 区使用保守范围 |
| 编程检查 | draft_ladder、review_il、diff_il、prepare_editor_paste、translate_program。检查重复线圈、未赋值、未读取、扫描次序。多个字写入列在 word_writers 中，需检查执行顺序 |
| 分配地址 | allocate_addresses 在传入的 IL 和 reserved 保留表内查找连续空闲 M、HM、T、C、D、HD、S。请包含其他模块、上位机和通讯占用地址 |
| 场景测试 | simulate_il、verify_scenario、check_interlocks。支持扫描、初值、掉电、故障模拟、互锁组合搜索、超时检测和 SVG。有限搜索不能证明任意工况无死锁 |
| 工程文件 | project_read、project_edit、project_diff、project_restore、register_template。版本 5、单 PLC1，写入限 3.8.0b。默认带 XD1-10 和 XDH-60A32 两个模板，其他型号须导入同型号的可信空白模板 |
| 软件窗口 | read_current_program、write_current_page、edit_current_program。中文单窗口，当前为 PLC1 主梯形图，最多 256 行 IL。需要稳定、无监控、无弹窗的离线环境。不使用 Computer Use、键鼠或剪贴板 |
| 工程计算 | engineering_model 提供量程换算、离散 PID 和加减速轨迹。specialized_instruction 生成 PID、REGR、REGW、DRVI、DRVA 单条参数草稿，不自动放行到通用仿真和写入 |
| 设备 | device_monitor 只读通信。prepare_transfer 只准备现场操作单。无远程运行、停机、强制输出或无人值守下装工具 |

## 修改工程

1. 要取磁盘版，请用 project_read，接收模块 ID、机型、程序、注释和 sha256。要取未保存的编辑内容，可用 read_current_program。此工具会切换指令表和梯形图并尝试恢复视图。若错误列表非空，默认保留原页并返回错误。check_syntax=true 会主动执行语法检查。
2. 创建新工程时省略 path。修改磁盘工程时向 project_edit 传 path、revision（上一步的 sha256）、model、module 和 edits。操作从 1 开始，按数组顺序逐项改变梯级号。仅对已知并可解析的程序区做变更，遇到未知拓扑停止。新增模块使用 new_module。软元件中文注释写入 comments，梯级注释保存在 networks.il 和与工程同名的 .xdp.notes.json。复制工程时请同时复制同名注释文件，后者按工程 SHA256 校验，可跨模块编辑及恢复。project_read 的 il 是工程内指令，annotated_il 包含配套注释。独立于工程保存的梯级注释不会自动显示在厂商编辑器。
3. 变更操作示例为 `[{"op":"append","il":"LD X3\nOUT M20"},{"op":"comment","at":1,"text":"运行保持"}]`。insert 和 replace 需要 at 与 il，delete 只需 at。输出为 editor_jobs 唯一子目录内的副本。用 project_diff 比较改动，project_restore 接受 project_edit 的 output 路径，校验并另存快照，不覆盖原件。
4. 修改当前窗口时用 edit_current_program 先预览，确认用户要求写入后才传 apply=true 和上次返回的 expected_revision。空白页使用 write_current_page。过程中 XDPPro 会另存和切换活动工程。请勿同时操作。中断或报错后先核查磁盘和活动文件，禁止盲重试。窗口写入和多模块文件生成受版本及窗口布局限制。
5. 未知压缩梯形图仅提供原始节点，支持的简单串联和单触点并联可直接解析。窗口成功保存的副本可用校验值关联已回读的指令。多模块编辑仅处理可读模块。工程格式基于本机样本，未对所有 XDPPro 版本做兼容性认证。

## 模拟输入

- 每拍可直接输入 `{"X0":true,"D0":50}`。未写的 X 延续上一拍。扩展格式例如 `{"inputs":{"X1":true},"force":{"M1":true}}`。force 仅改变离线模型，值为 null 时解除。power_cycle=true 清除易失状态，模型保留 HM、HD 和输入。
- interlocks 示例为 `[["M1","M2"]]`，stalls 示例为 `[{"when":"M0","until":"M2","max_scans":60}]`。wave_signals 可选择程序内的输入、位和字地址，最多 32 个。选中的地址也进入轨迹。最多 100000 拍，默认为前 1000 拍加最后一拍，输出波形时需要完整轨迹。verify_scenario 全量校验最多 10000 拍。程序体量、跟踪点数和运算量另有限制。
- 模拟为固定周期扫描。首拍定时从零起，字按有符号数处理，SM 只模拟 SM0 至 SM3。超时报告是指定等待条件的检查。硬件延迟、通讯故障、厂商标志位和物理触点效果均未完整建模。

## 设备边界

默认不连接设备。device_monitor 的 self_test 只访问临时本机回环模拟器。现场读数需要设备责任人按实际配置准备 device.local.json，可参考 device.example.json 的字段。Modbus TCP 和 RTU 的数据映射均需按项目核对。identify 只能从明确指定的 ASCII 字寄存器读取型号标签，不能验证实际设备身份。监控为有限采样。请勿以本机测试地址作为生产地址。

prepare_transfer 的 upload 表示 PLC 到空白工程，download 表示已保存工程到 PLC。该工具只生成五分钟有效的本机任务单和快照。独立的 Operator.cmd 需要现场操作员核对物理设备、工程、权限和现场状态并确认。厂商命令可能立即改变设备，软件显示的机型不能证明实际连接目标。没有现场授权不得启动。独立组件只负责发起厂商命令，完成状态及任何后续对话框由操作员在 XDPPro 核实。现场传输与串口通信均未经过真机测试。
