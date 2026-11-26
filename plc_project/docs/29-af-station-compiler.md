# 29 · 工站确定性编译器：单元 YAML → AF 三层 SCL → 博途 V19 原生编译

范围：2026-11-23 至 11-26 的工作。目标架构见仓库根目录 `docs/af_plc_v3_0.html`，开发计划见 `docs/af_plc_v3_0_dev_plan.md`，
首个落地对象（KUKA 多工具作业单元）的工艺规则与接口见 `docs/tool-cell/01-rules-and-interfaces.md`。

## 0. 结论

- 单元的纯文本文件（YAML）已经能由项目自己编译成 AF 三层骨架的 SCL，并在新建的博途 V19 工程里原生编译通过。
- 证据是 `evidence/kuka-tool-cell-v3-native-receipt.json`：全新工程首次编译 0 错误、12 警告；保存、归档、关闭、重开后 17 个程序块全部到齐，再编译一次是 0 错误、0 警告。
- **只证明了能编译。** 程序没有在 PLC 或 PLCSIM 上运行过，IO 也没有绑定地址。
- 编译器不调用模型，也不依赖博途：同一份 YAML 编译两次，输出逐字节相同，有测试保证。

## 1. 流程

输入是 `af-workspace/` 下的三个纯文本文件，输出在 `af-workspace/generated/`。

| 步骤 | 做什么 | 发现问题时报什么 |
|---|---|---|
| 1 校验 | 字段和类型是否合法，引用的驱动、信号、变量是否都存在，名字是否撞保留字 | 指出文件和原因 |
| 2 图检查 | 步骤号是否重复，跳转目标是否存在，每个步骤能否从初始步骤走到，有没有走不出的环 | 指出工站和步骤号 |
| 3 发射 | 渲染 SCL、报警表、信号表、哈希清单 | 指出是哪条语句 |

三层对应关系：驱动库（L3）是手写并验证过的 SCL，编译器原样拷贝、只实例化调用；工站块、数据块和 IO 映射（L2）由 YAML 生成；主控块（L1）只做接线和诊断汇总。

## 2. 目录与职责

| 位置 | 职责 |
|---|---|
| `af-workspace/`（仓库根目录） | 单元的纯文本工程：驱动注册表、单元配置、工站文件。生成物在 `generated/` |
| `plc_engine/af/station/spec.py` | YAML 读成带类型的模型，检查引用、类型和保留字 |
| `plc_engine/af/station/expr.py` | 步骤里的表达式语言，一一对应到 SCL |
| `plc_engine/af/station/graph.py` | 步骤图的检查 |
| `plc_engine/af/station/emit.py` | 发射 SCL 和各张表 |
| `plc_engine/af/station/build.py` | 编排以上几步，写文件，清掉不再产出的旧文件，命令行入口 |
| `plc_engine/af/station/drivers/` | 驱动库的 SCL 源文件 |
| `tools/build_station_v19.py` | 新建博途工程、原生编译、出回执；带逐块排错的诊断模式 |
| `tests/unit/test_af_station_compiler.py` | 编译器测试 |

## 3. 怎么用

在 `plc_project` 目录执行：

```powershell
# 只编译，输出到 af-workspace/generated
.\.venv\Scripts\python.exe -m plc_engine.af.station ..\af-workspace
# 只校验和编译，不写文件
.\.venv\Scripts\python.exe -m plc_engine.af.station ..\af-workspace --check
# 新建一个博途 V19 工程并原生编译，每一步留回执。工程目录已存在会拒绝覆盖
.\.venv\Scripts\python.exe -m tools.build_station_v19 --workspace ..\af-workspace --output <目录> --name <工程名>
# 编译器测试
.\.venv\Scripts\python.exe -m pytest tests/unit/test_af_station_compiler.py -q
```

原生编译需要本机装了博途 V19，并且已经确认过 Openness 的访问授权。

## 4. 单元文件怎么写

| 文件 | 放什么 |
|---|---|
| `af-driver-registry.yaml` | 有哪些驱动，每个驱动的引脚和动作。引脚分四类：`cmd` 由步骤驱动，`io` 绑定到信号，`param` 是参数，`status` 只读 |
| `cell.yaml` | 工位表、执行元件表、问题表（三张表就是报给上位机的对照表）、上位机下发的参数、信号表、报给上位机的状态 |
| `stations/ST60.yaml` | 这个工站的设备、变量、常驻监视和步骤 |

步骤的写法：

| 字段 | 含义 |
|---|---|
| `do` | 进入步骤时执行一次 |
| `then` | 等待条件满足、离开步骤时执行一次 |
| `wait` | 离开步骤要满足的条件；`stable_ms` 或 `stable` 是条件要保持的时间 |
| `after` | 不设条件，只等一段时间 |
| `next` | 条件满足后去的步骤 |
| `when` | 每个扫描周期都检查的处理器：`if`、`do`、`alarm`、`goto`、`call`、`return` |
| `call` / `return` | 调用一个序列；序列的最后一步写 `return: true` 回到调用处 |
| `timeout_ms` / `on_timeout` | 步骤超时和超时后的报警与去向，必须成对出现 |
| `tool_on` | 标记的工具运行步骤，扳机只在这些步骤接通 |
| `no_guard` | 在这些步骤里不跑常驻监视 |

写 YAML 时有两个容易踩的坑，编译器都会直接报错：

- 裸写的 `on`、`off`、`yes`、`no` 会被 YAML 读成布尔值。步骤里表示“条件触发”的字段因此叫 `when`。
- 会进入 SCL 的名字（信号、变量、参数、设备）不能和 SCL 的保留字重名，例如 `Time`、`AT`。这类错误只有博途才报，一轮原生编译要一分钟，所以放在校验里拦。

## 5. 这个单元生成了什么

| 层 | 块 |
|---|---|
| 类型 | `UDT_RobotCmd`、`UDT_RobotSts`、`UDT_AF_Alarm` |
| 驱动库 | `FB_AF_Actuator2Pos`、`FB_AF_Dock`、`FB_AF_RobotJob`、`FB_AF_ToolId`、`FB_AF_BatteryMon`、`FB_AF_Alarm`、`FB_AF_ReqId` |
| 工站 | `FB_ST60_Auto`、`DB_ST60_Data`、`FC_ST60_IO`、`DB_ST60_IO` |
| 主控与诊断 | `FB_AF_Main`、`FB_AF_Main_DB`、`DB_AF_OPC_Diag` |
| 接口 | `DB_Host`（上位机）、`DB_Robot`（机器人报文） |
| 组织块 | OB1 `Main`，由桥接服务导入 |

报警按“工位、执行元件、问题”三个号上报，编号由编译器从 `cell.yaml` 解析，共 35 条，清单在 `generated/alarms.csv`。这个单元用了 21 个逻辑信号，地址一列是空的，等绑定时填。

## 6. 在博途 V19 上验证过的写法

以下每一条都是让博途单独编译一个小块得出的结论，不是查文档得来的。CPU 是 `6ES7 511-1AK01-0AB0/V2.5`。

| 写法 | 结论 |
|---|---|
| `x := "RD_SYS_T"(OUT := 时刻);` | 有效。`OUT` 必须给，返回值是错误码，也要接住。只给 `OUT` 不接返回值会报“函数有返回值” |
| `x := "T_DIFF"(IN1 := a, IN2 := b);` | 有效。它是函数，没有 `OUT` 参数；`a`、`b` 类型必须相同 |
| `LTIME_TO_TIME`、`TIME_TO_LTIME`、`"TIME_TCK"()`、`"RD_LOC_T"`、`"WR_SYS_T"`、`DTL_TO_LDT` | 有效 |
| `DTL_TO_LTIME`、`TIME()` | 不存在 |
| 类型或变量的名字叫 `Time`、`AT` | 无效，是保留字 |
| 匿名结构体 `x : Struct ... END_STRUCT;` | 有效，`Struct` 不能加引号；`Array[1..3] of Struct` 也有效 |
| `FUNCTION "FC_x" : Void` | 函数必须写返回类型 |
| 调用功能块时在参数表里给数组元素赋值 | 无效。要先写进实例数据块再调用 |
| 条件没闭合 | 报“指令不完整” |
| 定时器 `#ton(IN := 表达式, PT := T#24h);`，再读 `.Q`、`.ET` | 有效 |
| 让 Openness 单独编译一个块 | V19 不支持，每个块都回“不提供编译接口” |

## 7. 原生编译排错

“新建离线工程”命令在编译失败时只返回错误数量，没有逐条文本。排查办法：

1. 加 `--diagnose` 跑同一个工具。它先建好工程，再启动常驻会话，用极速回写做全量编译，取回结构化的错误。
2. 还有错误时，它对每个块单独做一次增量编译，把错误对应到具体的块上。
3. 诊断结束会关掉工程、停掉常驻会话，并清理本次启动的博途实例。启动前就开着的博途不会被碰。

两个容易误判的地方：

- “列块”命令不列 PLC 数据类型。核对清单里不能放类型，数据类型是否随归档保存，要靠重开后再编译一次来证明。
- 桥接服务只收集错误，不收集警告。首次编译有 12 条警告，文本取不到；重开后重新编译是 0 条。

定位到具体的块以后，如果看不出是哪一句，可以把这个块的程序体按段切开，生成“逐段累加”的变体块，各自单独编译，第一个出错的变体就把范围缩小到它新增的那一段。切片必须切在语句边界上，否则缺结尾的片段会凭空报错。

## 8. 边界与下一步

没做到的：

- 没有在 PLC 或仿真上运行过。
- IO 没有绑定。`FC_ST60_IO` 是空的，信号映像数据块没有任何读写。
- 上位机接口块 `DB_Host` 是按字段清单拟的，不是上位机实际提供的那块 DB。换电位只有一个占位信号。
- 图检查只查跳转目标、可达性和走不出的环，没有孤立步检查，也没有自动归航。
- 每次原生验收都新建一个工程，没有按块哈希做增量同步。
- 报警历史和请求流水号断电后是否保持，没有验证。接口文档里说的 16 条请求记录没有实现，目前只保留最近一个请求编号。
- v3.0 骨架里的模式、互锁、归航三个块没有单独生成，相关逻辑都在 `FB_ST60_Auto` 里。
- `af-workspace/` 还是产品仓库里的普通目录，没有做成独立的 Git 仓库，也没有提交与回退引擎。
- Agent、气泡内 SVG、OPC UA、EPLAN 解析没有开始。

实现时有几处是按默认做法定的，清单在接口文档第 10 节，需要逐条确认。

## 9. 本次提交结构

1. `docs`：v3.0 目标架构、开发计划、KUKA 工具单元的工艺规则与接口。
2. `feat(af)`：工站编译器、驱动库、单元文件、原生构建工具、测试和验收回执。
3. `docs`：本文和 README。

原生构建工具依赖桥接服务的 `build-offline-project` 命令，对应的 C# 源文件 `OfflineProjectBuild.cs` 不在这次提交里。
