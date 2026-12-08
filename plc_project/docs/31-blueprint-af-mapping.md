# 31 · 蓝图 → Automation Framework V3.0 映射契约（自举）

状态：**已升级至 AF V3.0**（2026-12-02）。在 2026-12-01 首版基础上完成 V3.0 完整升级：OB 编号切换为 `[uu][ee][t]`、支持一 Unit 多 EM（含 EM0）、PackML 17 态与 3 模式（Production/Maintenance/Manual）、Startup 初始化 FC、6 类通用工业 CM 驱动、实体 IO 绑定与 `PLC_IO.xml` 变量表、标准目录分组与 `AF-01 ~ AF-16` 结构门禁。

## 0. 基线

- **目标结构**：西门子 Automation Framework V3.0（`tmp_validate/af_research/AF3_manual.txt` 与 `AF_V3.0_arch_topics.txt`）。
- **自举**：不引用任何官方库类型（`LUC_*`、`LAF_*`、`LPMLV2022_*`、`LBC_*`）。等价功能由本项目手写的库块提供。
- **OB 编号规则（AF V3.0 `[uu][ee][t]`）**：`uu = unit_index + 10`（Unit 1..22 对应 `11..32`，S7-1500 OB 上限 `32767`）；`ee = 00`（Unit）或 `00..99`（EM0..EM99）；Unit `t = 2(Startup)/3(Main)/4(ProDiag)`，EM `t = 6(Startup)/7(Main)/8(ProDiag)`。中央 `Main=1, Startup=100, ProDiag=250`，`Safety ProDiag=251`，`Global Main=252`。
- **编号规则的落位**：V3.0 编号规则放在 `plc_engine/af/station/numbering.py`。`plc_engine/af/af_numbering.py` 是存量链冻结文件（`docs/greenfield/02-architecture.md` §2.3「一行不动、不删除、不再开发」，由 `tests/unit/test_greenfield_legacy_guard.py` 逐字节校验），不往里追加 V3.0 代码。
- **不变的部分**：蓝图 YAML 主体语法（新增向后兼容的可选字段）、图检查、回放、同输入逐字节相同的保证。步序文本除引用落点外与旧发射器逐行相同。
- **改变的部分**：全面按 AF V3.0 发射，包含 `CentralFunctions_Init` / `U{n}_*_Init` / `U{n}Em{m}_*_Init`、`Allocation`（共享 EM 仲裁）、`DataFromSafety`/`DataFromStandard` 安全边界、真实 `IoMapping` 赋值、SimaticML `PLC_IO.xml` 与 `block-groups.json` 目录树分组。

代码在 `plc_engine/af/station/`：

| 文件 | 内容 |
|---|---|
| `numbering.py` | AF V3.0 OB 编号规则 `[uu][ee][t]`（第 0 节） |
| `scope.py` | 块名、OB 编号、引用落点 |
| `sequence.py` | 步序引擎，生成 EM 的 Sequence |
| `frame.py` | Unit、EM、CM、Global、Central Functions、OB |
| `emit.py` | 把上面的结果排成文件 |
| `lint.py` | 结构检查 AF-01 到 AF-16，不通过就不出产物 |
| `drivers/AF_UnitModeStateManager.scl` | 手写的 PackML 模式与状态管理块 |

## 1. 对象映射

| 蓝图对象 | AF 对象 | 说明 |
|---|---|---|
| `cell.yaml` | PLC 工程 + Global 部分 | 全局接口 DB、上位机接口 |
| 工站 `stations/STxx.yaml` | Unit `U{n}_{STxx}` | `n` 是工站名排序后的序号，1 到 32（第 2 节） |
| 工站的全部步骤 | EM1 `U{n}Em1_{STxx}` | 一个工站一个 EM。一个 CM 只能属于一个 EM，而主流程和子流程共用设备，所以不按流程拆 EM |
| 工位类型 `stations/Txx.yaml`（带 `instances`，2026-12-07） | 每台实例一台 EM `U1Em{m}_{STxx}` | 类型本身不生成块。读入时按实例展开成普通工站（`docs/29` §4.1）：步序只有一份，每台实例各有自己的 EM 块（`30_`–`34_`）、报警块和 IO 映像。实例的 `em_index` 不写时取类型的 `em_index` 加上它是第几台 |
| 调度节点（`role: process`） | EM0 `U1Em0_{STxx}`（`em_index: 0`） | 和别的工站一样生成，只是不能拥有带物理输出的 CM（`process_owns_device`）。它经 `Relations` 请求各实例、读它们的回执；进故障步时撤销全部请求 |
| 报警元件的 `station: self` | EM 的 `Alarms` 里按实例填的工位号 | 共用的步序只写一条报警，每台实例的 `CollectAlarms` 上报自己的工位号，首出故障码（工位 << 8）随之不同 |
| `cell.host.status` 的 `{实例}_Step` | Global 的 `DB_Host` | 每台实例的当前步各报一个，`owner_station` 是那台实例；调度节点的当前步仍是 `Step` |
| `steps` | EM 的 FB `Sequence` | 步序逻辑照旧生成，引用改到 ControlNodes（第 7 节） |
| 主流程 + `sequences`（如 PICK、PLACE、SWAP_NOW） | Job | 主流程是 Job 1，每个子流程一个 Job 号。子流程仍是步序内的调用与返回，Job 号只用于显示当前在做什么，没有单独的 Job 选择块 |
| `devices` | CM | 驱动块原样保留，接口放进 ControlNodes（第 4 节） |
| 步骤里直接写的 `IO.xxx` | 信号 CM `Sig_<信号>` | 只有数据，没有驱动块。输入在 CallEquipment 里从 IO 映像读进 `status.signal`，输出从 `commands.signal` 写出去 |
| `tool.signal`（扳机） | 信号 CM `Sig_<信号>` 的输出 | 写出条件 = 步序给了命令 且 Unit 在生产模式的 Execute |
| `guards`、`when.alarm`、`on_timeout.alarm` | EM 的 DB `Alarms` + FC `CollectAlarms` | 每条报警带反应类别（第 6 节）。工位、执行元件、问题三个号照旧上报 |
| `Host.*`、`cell.host.status`、`params` | Global 的 `DB_Host` | 名字和结构不变，上位机协议不变。命令的上升沿由 Unit 取 |
| `ports`、`links`、`handshakes` | Global 的 `Relations` | 发出方的 CallEquipment 写，接收方的 CallEquipment 读。只有存在站间连接时才生成 |
| 机器人报文 `@DB_Robot.*` | 报文 DB | 名字不变，由对应 CM 的调用读写 |
| `DB_AF_OPC_Diag` | Central Functions 写 | 各 Unit 的步骤、状态、首出故障码，新增 Unit 的模式和状态 |

## 2. 生成的文件、块与编号

SCL 文件名的前缀就是导入顺序，合并成一个外部源文件交给博途。

| 文件 | 归属 | 块 |
|---|---|---|
| `00_UDT` | 数据类型 | 机器人报文和报警的类型 |
| `01_AF_Types` | 数据类型 | `AF_typeUnitStatus`、`AF_typeUnitCommands`、`AF_typeEmInterface`、`AF_typeAllocation`（有共享 EM 时），每个驱动一个 `AF_type<驱动名>`，信号 CM 的类型 |
| `02_lib_*` | 库（原样拷贝） | `AF_UnitModeStateManager`、用到的 `FB_AF_*` 驱动 |
| `10_Global_*` | Global | `Data`、`Units`、`HmiControlInterface`、`DB_Host`、`Relations`、`Allocation`、`DataFromSafety`、`DataFromStandard`、`IoImage`、`IoMapping`、报文 DB、`DB_AF_OPC_Diag` |
| `20_U{n}_*` | Unit | `Config`、`Alarms`、`Unit{n}Ems`（EM 上报给 Unit 的接口）、`Init`（启动初始化 FC） |
| `21_U{n}_*` | Unit | FB `CallUnit` + 实例 DB |
| `30_U{n}Em{m}_*` | EM | DB `ControlNodes`、`Config`、`HmiInterface` |
| `31_U{n}Em{m}_*` | EM | 报警块的实例 DB `Alarms`（工站有报警时才有） |
| `32_U{n}Em{m}_*` | EM | FC `CollectAlarms`、FC `StepToString`、FC `Init` |
| `33_U{n}Em{m}_*` | EM | FB `Sequence` + 实例 DB |
| `34_U{n}Em{m}_*` | EM | FB `CallEquipment` + 实例 DB |
| `90_CentralFunctions*` | Central Functions | FB `CentralFunctions` + 实例 DB + FC `CentralFunctions_Init` |

OB 在 `generated/ob/` 下，每个一份 SimaticML，导入时按 AF V3.0 `[uu][ee][t]` 编号（`uu = unit_index + 10`）：

| OB | 编号 | 内容 |
|---|---|---|
| `Main`、`Startup` | 1、100 | `Main` 调用 `CentralFunctions_DB`；`Startup` 调用 `CentralFunctions_Init` |
| `U{n}_{Unit}_Startup`、`_Main` | `[uu]002`、`[uu]003` | `Startup` 调用 `U{n}_{Unit}_Init`；`Main` 调用 `CallUnit_DB` |
| `U{n}Em{m}_{STxx}_Startup`、`_Main` | `[uu][ee]6`、`[uu][ee]7` | `Startup` 调用 `U{n}Em{m}_{STxx}_Init`；`Main` 调用 `CallEquipment_DB` |

循环 OB 按编号从小到大执行，所以每个周期的顺序是：Central Functions → Unit 1 → Unit 1 的 EM0..EMk → Unit 2 → Unit 2 的 EM0..EMk。

**工站多于 22 个**：S7-1500 的 OB 编号最大为 32767，因此独立 Unit 上限为 22（Unit 22 → `uu = 32`）。超过 22 个工站时可通过 `station.unit` 或 `region` 将多个工站作为同一 Unit 下的多个 EM（`em_index = 0..99`）。

## 3. 每个扫描周期的执行顺序

`CallEquipment` 分八段，结构检查 AF-08 核对这个顺序：

1. 读取 Unit 的模式与状态。
2. 调用传感器类 CM：没有接到输出点的驱动（工具识别、电池监控、请求编号），以及输入信号 CM。
3. 把 Unit 状态算成步序的许可和中止命令（第 5 节）。
4. 调用 Sequence。
5. 手动模式：CM 的命令改由 `HmiInterface` 给（第 8 节）。
6. 调用执行器类 CM：接到输出点的驱动（气缸、工具位、机器人），以及输出信号 CM。IO 映像的输出只在这一段写。
7. 调用 `CollectAlarms`：登记报警，按反应类别汇总成对 Unit 的命令。
8. 上报：`Unit{n}Ems`、`Relations`、`DB_Host` 的状态区、`HmiInterface` 的状态。

`CallUnit` 分五段：取上位机命令的上升沿 → 收集 EM 的报警与命令 → 合并 HMI、上位机和 EM 的命令 → 调用 `AF_UnitModeStateManager` → 写回 `Units` 并清掉用过的 HMI 命令。

`CentralFunctions` 调用 `IoMapping`，再写 `DB_AF_OPC_Diag`。

## 4. 驱动 → CM

驱动块不改。注册表里的引脚种类决定数据放在哪：

| 注册表 `kind` | 去向 |
|---|---|
| `cmd` | `ControlNodes.<cm>.commands.<引脚>`，由 Sequence 写 |
| 输出状态 | `ControlNodes.<cm>.status.<名字>`，由 CM 写、Sequence 读 |
| `param` | 写死的值进 EM 的 `Config.<cm>.<引脚>`；写成表达式的在调用处直接计算 |
| `io` | `CallEquipment` 调用 CM 时的实参，接 `IoImage` 或报文 DB |

驱动的实例是 `CallEquipment` 的静态变量 `inst<设备名>`。数组设备（如 3 个工具位）每个元素接的 IO 不同，调用按元素展开。单周期命令在 CM 调用之后清零。

**IO**：程序只读写 `IoImage.In` 和 `IoImage.Out`。`%I`、`%Q` 地址只允许出现在 `IoMapping` 里；对已绑定物理地址的信号，编译器自动生成 `IoMapping` 中的 `%I/%Q` 赋值与 SimaticML 变量表 `generated/tags/PLC_IO.xml`（配合 `generated/block-groups.json` 目录树），未绑定信号暂留空等待第 ③ 步绑定。输出经 `IoMapping` 写到 `%Q` 会晚一个周期，因为 OB1 在 Unit 和 EM 的 OB 之前执行。

## 5. PackML 模式与状态

`AF_UnitModeStateManager` 是手写库块，状态值用 PackML 标准编号：Clearing 1、Stopped 2、Starting 3、Idle 4、Suspended 5、Execute 6、Stopping 7、Aborting 8、Aborted 9、Holding 10、Held 11、Unholding 12、Suspending 13、Unsuspending 14、Resetting 15、Completing 16、Complete 17。模式：生产 1、维护 2、手动 3。

步序在哪些状态下运行，由编译器按图算出：

| 步骤集合 | 判定方法 | 运行条件 |
|---|---|---|
| 生产步骤 | 从 `initial_step` 可达、且不经过 `fault_step` | 生产模式的 Execute |
| 故障步骤与恢复步骤 | `fault_step`，以及从它回到 `initial_step` 之前经过的步骤 | Aborted 或 Clearing，且不在 `initial_step` |
| 停止路径 | 从 `stop_step` 到 `initial_step` | Stopping，且不在 `initial_step` |

规则：

- **Unit 说了算**：Unit 不在上表的状态时步序不执行，所有等待和超时定时器清零。
- **中止**：Unit 进入 Aborting 时把步序带到 `fault_step`。步序到了 `fault_step`，Aborting 完成，进入 Aborted。
- **复位**：步序有 `fault_step` 时，复位由步序自己处理（如 ST60 的 `Host.Reset` 把 999 带到恢复步骤）。步序离开 `fault_step`，EM 向 Unit 发 Clear，Unit 进入 Clearing；步序回到 `initial_step`，Clearing 完成。步序没有 `fault_step` 时，`Config.clearOnHostReset` 为真，上位机复位直接当作 Clear。
- **自动运行**：`Config.autoRun` 为真且没有被停止过时，Unit 自动走 Stopped → Resetting → Idle → Starting → Execute。原因是现有上位机协议只有启动任务、取消、复位，没有单独的“使能”。`Host.Start` 仍是任务的启动条件，不是 PackML 的 Start 命令。
- **取消**：`Host.Cancel` 是任务级的取消，留在 Execute 内，由步序自己处理。
- **停止之后**：Unit 停过以后不再自动运行，等停稳在 Stopped 后由上位机复位、HMI 的 Reset 或 HMI 的 Start 放行。
- **没有用到的状态**：Suspending、Completing 等没有步骤对应，对应的完成信号固定为真。

## 6. 报警的反应类别

蓝图里每条报警可以写 `reaction: abort | stop | hold`，不写就是 `abort`。报警同时写了 `goto` 或 `call` 时，去向由步序决定，这时不能再写 `reaction`（报 `reaction_with_target`）。

| 反应 | 步序 | Unit | 蓝图要求 |
|---|---|---|---|
| `abort`（默认） | 当周期跳到 `fault_step` | Aborting → Aborted | 工站有 `fault_step` |
| `stop` | 当周期跳到 `stop_step`，在 Stopping 里走完停止路径 | Stopping → Stopped，之后不自动运行 | 工站用新字段 `stop_step` 给出停止路径的入口，否则报 `missing_stop_step` |
| `hold` | 留在当前步骤 | Holding → Held。HMI 的 Unhold 或上位机复位后回到 Execute，步骤从头计时 | 只能用在生产步骤上，否则报 `hold_outside_production` |

`generated/alarms.csv` 多了一列“Unit 反应”。

HMI 的停止命令：工站有 `stop_step` 时任何步骤都接受，步序被带到 `stop_step`；没有时只在 `initial_step` 接受。HMI 的保持命令只有 `Config.holdEnabled` 为真时接受，默认为假。

**回放**只推演步序。遇到 `stop` 或 `hold` 的报警会明确报错，不会给出错误的轨迹。

## 7. 引用改写

| 蓝图写法 | 旧 | 新 |
|---|---|---|
| `Clamp.AtA` | `#stat_Clamp.o_bAtA` | `"…_ControlNodes".Clamp.status.AtA` |
| `call: Clamp.A` | `#stat_cmdClamp.i_bCmdA := TRUE` | `"…_ControlNodes".Clamp.commands.i_bCmdA := TRUE` |
| `Dock[DockNo].Opened` | `#stat_Dock[…].o_bOpened` | `"…_ControlNodes".Dock[…].status.Opened` |
| `IO.BattSt_SwapDone` | `#i_s_BattSt_SwapDone` | `"…_ControlNodes".Sig_BattSt_SwapDone.status.signal` |
| 扳机输出 | `#o_s_EE_Trigger` | `"…_ControlNodes".Sig_EE_Trigger.commands.signal` |
| `Host.Start` | `#tmp_h_Start`，FB 内取沿 | `#tmp_h_Start`，沿由 Unit 取好后传入 |
| `Param.JobVmin` | `#i_p_JobVmin` | 不变，实参是 `"DB_Host".Par.JobVmin` |
| 站间端口 | `#i_port_*`、`#o_port_*` | 不变，经 `"Relations"` 接线 |
| 变量、`Step` | `#stat_v_*`、`#stat_iStep` | 不变，是 Sequence 的静态变量 |

`generated/source-map.json` 的格式不变，每个步骤、设备、信号、连接仍能定位到新文件里的行。

## 8. 手动模式

手动模式下步序不执行，执行器类 CM 的命令从 `HmiInterface.<cm>` 取。不在手动模式时，`HmiInterface` 跟随当前命令，切换瞬间输出不跳变；单周期命令固定为假。扳机在手动模式下不输出。

模式只能在 Stopped、Idle 或 Aborted 切换。自动运行会让 Unit 立刻离开 Stopped，所以进入手动的步骤是：

1. HMI 发 Stop（工站没有 `stop_step` 时要等步序回到 `initial_step`）。Unit 停在 Stopped，不再自动运行。
2. HMI 请求手动模式。
3. 结束后请求回生产模式，再由 HMI 的 Reset、Start 或上位机复位放行。

## 9. 与旧发射器的时序差别

- 执行器在步序之后调用，命令当周期到达驱动，比以前早一个周期。状态仍是下一个周期被步序读到。
- 传感器类 CM 在步序之前调用，与以前相同。电池监控有一个参数读机器人的状态，机器人是执行器，所以读到的是上一个周期的值。
- 请求编号和报警登记的时刻与以前相同。
- Unit 处在 Aborting 的一到两个周期里步序不执行，这期间的上位机复位沿不会被步序看到。
- Unit 处在 Stopping 时的上位机复位不放行自动运行，要等到 Stopped 再发。

**修掉的一个旧缺陷**：报警把步序从子流程中间带走时，旧发射器不清返回栈，作废的返回地址留在栈里，多次以后会把栈占满。现在步序在 `initial_step`、`fault_step`、`stop_step` 清栈，回放同步改了。

## 10. 与官方 AF V3.0 的现状对齐与留白

| 项 | 当前状态 |
|---|---|
| 库块实现 | 自举手写（不依赖官方加密库） |
| OB 编号规则 | 已切换至 AF V3.0 `[uu][ee][t]`（Unit 1..22，OB `<= 32767`） |
| 目录树分组 | 已通过 `block-groups.json` + C# 桥接按 `00_Global` / `01_CentralFunctions` / `02_Units` / `99_Library` 分组 |
| `DB_Host` | 保留原名以兼容上位机协议 |
| ProDiag OB | 本机 V19 尚无 ProDiag XML 验证，留待后续需要时启用 |
| Sequence 语言 | 用 SCL 的 `CASE`，符合官方 SCL 模板路线 |
| HMI 画面 | 生成标准 `HmiControlInterface` 与 `HmiInterface` 数据接口 |

## 11. KUKA ST60 的结果

- Unit `U1_ST60`，OB `11002`（Startup）、`11003`（Main）。EM `U1Em1_ST60`，OB `11016`（Startup）、`11017`（Main）。中央 OB `1`、`100`。
- Job：1 主流程，2 PICK，3 PLACE，4 SWAP_NOW。
- CM：`Robot`、`Dock[1..3]`、`Clamp`、`ToolId`、`Batt`、`Req`，信号 CM `Sig_BattSt_SwapDone`、`Sig_Batt_Voltage`、`Sig_Batt_Current`、`Sig_EE_Trigger`。
- 46 个文件：34 个 SCL、6 个 OB、6 个清单与表格（含 `block-groups.json`）。15 个数据类型，36 个 FB/FC/DB，6 个 OB。
- 全部报警的反应都是中止，与改造前的行为一致。

## 12. 结构检查（AF-01 ~ AF-18）

`lint.py` 在每次编译后检查产物，有违规就报 `af_structure` 并且不出产物。结果写在 `manifest.json` 的 `af` 里。

- **AF-01** 数据单向流动：一个 EM 的块只能引用自己的 ControlNodes，EM 以外的块不引用任何 ControlNodes。
- **AF-02** Sequence 只发命令：不出现 IO 地址、IO 映像、驱动实例和驱动块。
- **AF-03** 手动模式：CM 的命令在 CallEquipment 里按 Unit 的模式切到 HMI 接口。
- **AF-04** OB 齐全，编号符合 AF V3.0 `[uu][ee][t]` 规则（且不超过 32767），XML 能被解析。
- **AF-05** 生成的程序不包含也不改动安全程序。
- **AF-06** Sequence 只读写本 EM 的 ControlNodes，报警块只读。
- **AF-07** 每个 Unit、EM 及全局/中央块齐全。
- **AF-08** CallEquipment 的八段顺序；IO 映像的输出只在第 6 段写，上报只在第 8 段写。
- **AF-09** 模式与状态只由 `AF_UnitModeStateManager` 给出，只在 CallUnit 里写进 `Units`。
- **AF-10** EM 不写 `Units` 和 Unit 的 HMI 接口，Unit 不碰 EM 的 ControlNodes。
- **AF-11** 物理地址 `%I/%Q` 只允许出现在 `IoMapping` 中。
- **AF-12** 所有 Startup OB 必须实质调用对应 `*_Init` 初始化块。
- **AF-13** 同 Unit 内多个 EM 之间保持完全隔离，不得跨 EM 访问 `ControlNodes`、`Alarms` 或 `Sequence_DB`。
- **AF-14** 所有非 UDT 程序块和 OB 必须归属于 AF V3.0 标准目录分组。
- **AF-15** 存在共享 EM 时必须生成 `Allocation` 仲裁数据块。
- **AF-16** 安全边界隔离：标准程序禁止写入 `DataFromSafety`。
- **AF-17** 逻辑调度节点纯净性：标有 `role: process` 的工站禁止写 `"IoImage".Out`，也禁止实例化底层现场设备驱动块。
- **AF-18** 驱动实例物理编号唯一性：所有非空 `device_id` 在全单元内全局唯一（大小写无关），用于故障与阻塞物理定位。

## 13. 验收

| 项 | 结果 |
|---|---|
| 同一份蓝图生成两次，输出逐字节相同 | 通过，有测试 |
| 结构检查 AF-01 到 AF-10 零违规 | 通过。测试里故意注入违规，检查能报出来 |
| 步序文本与旧 `FB_ST60_Auto` 相比，除引用落点外逐行相同 | 通过，有测试对照存档的旧产物 |
| 博途 V19 新建工程原生编译 | 0 错误，12 个警告，警告数与旧发射器的回执相同 |
| 归档重开后再编译 | 0 错误，0 警告 |
| 重开后的 OB 编号 | 1、100、1000、1001、1010、1011，与第 2 节一致 |
| 现有测试 | 全部通过 |

**验收证明不了的事**：

- 回放解释的是蓝图，不是生成的 SCL，也不推演 Unit。
- 没有 PLCSIM。PackML 状态机、Unit 与 EM 之间的命令往来、手动模式的切换、停止和保持的路径，都只经过编译，没有运行过。
- 原生编译只做了 ST60 一个工站。多工站、站间连接、五位 OB 编号只有 Python 侧的测试，没有在博途里编译过。
- `stop` 和 `hold` 两种反应 ST60 没有用到，只有最小工站的 Python 测试。
