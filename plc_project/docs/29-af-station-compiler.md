# 29 · 工站确定性编译器：单元 YAML → AF 三层 SCL → 博途 V19 原生编译

本文记录工站编译器及其早期验证。当前[产品需求与验收](../../docs/af_plc_blueprint_requirements.html)与[AF 映射](31-blueprint-af-mapping.md)分别说明目标和生成规则。

首个样例采用独立的博途 V19 工程、测试 CPU `6ES7 511-1AK01-0AB0` 和本项目驱动注册表。现场 IO 后绑。这些是当时的试验设置。详见 [KUKA 工艺与待核实条件](../../docs/tool-cell/01-rules-and-interfaces.md)和[早期试验记录](../../docs/tool-cell/02-trial-2026-11.md)。

## 0. 结论

- 单元的纯文本文件（YAML）已经能由项目自己编译成 AF 三层骨架的 SCL，并在新建的博途 V19 工程里原生编译通过。
- 证据是 `evidence/kuka-tool-cell-v3-native-receipt.json`：全新工程首次编译 0 错误、12 警告；保存、归档、关闭、重开后 17 个程序块全部到齐，再编译一次是 0 错误、0 警告。
- **只证明了能编译。** 程序没有在 PLC 或 PLCSIM 上运行过，IO 也没有绑定地址。
- 2026-11-26 的修正版修复了序列末步过早返回、目标步骤为 0 时无法回空闲，以及步骤进入标志提前清除的问题。修正版的原生回执为 `evidence/kuka-tool-cell-v3-runtime-fix-native-receipt.json`：首次编译 0 错误、12 警告，归档重开后 0 错误、0 警告。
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
| `gateway/app/routers/station_workspace.py` | 浏览器工作区 API：读取、临时预检、哈希校验保存、异步原生构建 |
| `frontend/src/shell/AfWorkspace.tsx` | 工站步骤审查、修改提案、版本恢复、回放对比与工程交付 |
| `gateway/app/services/plc/station_review.py` | 明确指令解析、步骤范围修改、保留 YAML 注释的提案 |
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

改过 `industrial/tia_openness_cli` 的 C# 源码后，要先执行 `dotnet build industrial/tia_openness_cli/src/TiaOpenness.Server/TiaOpenness.Server.csproj -c Release`。原生构建优先使用 Release 二进制，而 `dotnet test` 只产出 Debug。

也可启动网关和前端后进入「工站工程工作台」，地址 `http://127.0.0.1:5173/?workspace=station`。页面读取仓库根目录 `af-workspace/` 的同一份规格，左侧选择工站和步骤，中央审查行为与修改提案，工程详情中可看 YAML、SCL、信号和报警。

输入“完成反馈连续保持半秒”可修改所选步骤的确认时间，也可用参数表编辑名称、等待条件、超时和后继步骤。自然语言解析目前支持明确的单项时间或名称修改，含糊请求会返回补充提示。提案预检通过后展示前后值、基准版本、同名步骤和 YAML 差异，点击「保存为新版本」才修改工程。若其他编辑器更新了规格，旧版本保存会被拒绝。

「场景回放」对已保存版本和草稿使用同一组输入，自动定位首次步骤或命令差异。内置 KUKA 正常任务、换电续作场景，也支持 JSON 扫描输入。「工程交付」展示每次构建对应版本、首次与重开编译计数、回执和归档下载，核对规格与生成源码哈希后标记当前版本。

`af-workspace/.studio/versions/` 保存内容版本快照，`.studio/jobs/` 保存原生工程与回执。历史版本先作为草稿载入，再按当前版本校验保存。浏览器恢复未保存的本机草稿，刷新后保留工程入口、选中步骤和页面。网关重启后已完成回执仍可读取，中断任务显示失败原因。下载归档时再次校验 SHA-256。

预检还生成 `generated/source-map.json`。页面输入生成 SCL 的行号，可查看对应的 YAML 文件、步骤和字段；对照表包含合并原生源码的行号。当前原生构建回执仍只给编译计数，尚未自动把博途逐条消息关联到这份表。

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

### 4.1 工位类型、实例与调度节点（2026-12-07）

同一种物理工位往往有好几台（4 个装配工位、3 个工具位），动作和反馈完全一样，只是工位号和接线不同。以前每一台都要各写一份工站文件、各抄一份步序，改一处要改几遍，报警里的工位号也只能手写。现在分成三样东西：

- **物理工位类型**：一份步序，写成带 `instances` 的工站文件。
- **实例**：类型里的每一台物理工位，各有工位号、名字和接线。
- **调度节点**：`role: process` 的工站，工位号 0，负责协调所有物理工位。

| 写法 | 含义 |
|---|---|
| 工站文件里写 `instances:` | 这个文件是工位类型，不是工站。读入时按 `instances` 展开成若干个普通工站：步骤、常驻监视、端口共用一份，每台各有 `id`、`number`、`name` |
| 实例的 `em_index` | 不写时取类型的 `em_index` 加上它是第几台；类型也没写就按顺序自动分配。每台实例各占一台 EM |
| 实例的 `io` | 按设备名写这台实例自己的接线；没写的引脚沿用类型里 `devices` 的接线 |
| `role: process` | 调度节点。它只经端口请求物理工位、等回执，跑跨工位的协作序列 |
| 报警元件的 `station: self` | 工位号由编译器按实例填：同一条报警在实例 1 上报工位 1，在实例 2 上报工位 2，不用在步骤里写死 |

编译器直接报错的几种情况：

| 错误码 | 情况 |
|---|---|
| `process_owns_device` | 调度节点拥有带物理输出的设备（气缸、电磁阀、电机、伺服）。只收发报文的设备（如机器人作业）可以。要操作设备，把它加到物理工位，再由调度节点经端口请求 |
| `invalid_instances` | 调度节点声明了 `instances`；实例和类型同名；实例重复；实例给类型里没有的设备写了接线 |
| `duplicate_station` | 实例编号和别的工站文件撞了 |

工位之间不互相握手：协作序列都写在调度节点里，由它依次请求各工位。物理工位把每个服务做成一对端口（`{设备}_{服务}_Req` 进、`{设备}_{服务}_Done` 出），调度节点这边对应 `{实例}_{设备}_{服务}_Req` / `_Done`。

展开发生在读入的时候，后面的检查、编号、发射、回放看到的仍然是普通工站（`U1Em1_ST01_Sequence`、`U1Em2_ST02_Sequence` …），`[uu][ee][t]` 编号、PackML 和 `AF-01 ~ AF-16` 门禁都不变。上位机状态除了调度节点的 `Step`，每个实例各报一个当前步（`ST01_Step` …），一个「当前步」定位不了是哪台工位卡住的问题随之解决。

仓库里 KUKA 单元的 `af-workspace/generated` 逐字节不变，有测试守着。测试在 `tests/unit/test_af_station_types.py`。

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
- 旧桥接服务只收集错误，不收集警告。首次编译有 12 条警告，旧回执没有文本；本轮新增递归提取警告和错误消息，104 项 C# 测试通过。增强版原生验收被 TIA Openness 访问授权窗口阻断，900 秒后超时，因此尚无真实警告文本证据。已交付的上一份归档重开编译是 0 条警告。

定位到具体的块以后，如果看不出是哪一句，可以把这个块的程序体按段切开，生成“逐段累加”的变体块，各自单独编译，第一个出错的变体就把范围缩小到它新增的那一段。切片必须切在语句边界上，否则缺结尾的片段会凭空报错。

## 8. 边界与下一步

### 2026-12-08 目标架构收敛：共享驱动唯一物理 ID、AF-17/AF-18 门禁与只读 OPC UA 环回

详见 [32-target-architecture-audit.md](./32-target-architecture-audit.md)。本轮完成三项核心收口：

- **两层节点与共享驱动唯一物理标识（`device_id` / `location`）**：保持 `FB_AF_*.scl` 与 `UDT_AF.scl` 只读共用；`device_id` 与 `location` 从 YAML 规格与自然语言合成贯穿到 `cells.json`、`alarms.json`、`CallEquipment` 注释、`source-map.json` 和 `monitor_map.json`（`deviceIndex`），由 `SpecError` 与 `lint.py` `AF-17` / `AF-18` 强制门禁；`af-workspace/generated/` 除 `manifest.json` 刷新 `AF-17`/`AF-18` 规则外，其余 SCL/OB/CSV 逐字节不变。
- **AI 禁写码硬边界**：`gateway/app/config.py` + `main.py` 默认关闭旧版 AI 写码端点（`RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN=false`，返回 HTTP `403`），前端移除旧画布创建回退调用；38 个存量冻结文件零改动。
- **只读 OPC UA 调试闭环**：修复 `opcua_monitor.py`（`asyncua 2.1` 节点属性、`_keep_alive` 自取消、`simatic-s7-opcua` `ns=3` 命名空间选择与 `to_s7_node_id` 引号规范）及 `resolvedAlarm` / `blockedBy` 定位链路，并通过真实本地 `asyncua.Server` 完成端到端环回验收（`test_opcua_loopback_e2e.py`）。

### 2026-12-07 工位类型、实例与调度节点

写法见 §4.1。这一轮做的是通用能力，没有针对 KUKA 示例做改动：`af-workspace/` 一个字没动，存量生成物逐字节不变。

- **编译器**（`spec.py`、`sequence.py`、`monitor_map.py`、`source_map.py`）：读入时展开工位类型；调度节点门禁；`station: self` 的报警按实例取工位号；源映射按文件登记，同类型的实例都指向共用的那份步序文件。
- **自然语言生成**（`blueprint_synthesizer.py`）：一句话里有调度节点（「调度节点」「单元调度」「主控」「process 节点」）就按这个结构出规划——调度节点 ST00，物理工位按类型归并，实例数取自描述里的数量（「三个工具位」「共有 4 个装配工位」「协调两个工具位」都认）。「一个装配单元：…」说的是整个单元，不算工位。模型给的规划先过规格校验再用，对不上就退回规则解析。原先是流水线结构的写法（相邻工位直接握手）照旧，分析结果里多一项「用哪种结构」让人选。
- **工作台**（`docs/30` §1.5）：总图上标明「调度节点」「实例 n/N · 类型 Txx」；调度节点端口多，默认折叠；在实例里改一步，同类型的实例都变，编辑器里写明这一点。
- **实测**：用一个一次性项目（事后删除）在运行中的服务上走完——分析（规则解析和真实模型给出的结构一致）、生成（真实模型一次通过，没有回退和修复）、编译后的报警表（A09–A11 工位 1、A12–A14 工位 2 …，调度节点的报警在工位 0）、在实例 2 上改第 10 步的超时后 4 个实例一起变、在调度节点上加气缸被拒（422）。没有在 PLC 或仿真上运行过。

### 2026-12-05 冻结链守卫修复、IO 绑定端到端与原生交付修复

- `b7a6fd6`（12-02）把 AF V3.0 `[uu][ee][t]` 编号规则追加进了 `plc_engine/af/af_numbering.py`。这个文件在存量链零 diff 冻结清单里（`docs/greenfield/02-architecture.md` §2.3「一行不动、不删除、不再开发」），`test_greenfield_legacy_guard.py` 从该提交起失败。
- 修法是迁出，不是刷新基线：编号规则原样搬到 `plc_engine/af/station/numbering.py`，只借用冻结文件的 `AfObNumbers`；`af_numbering.py` 恢复为基线字节，sha256 与 `legacy_baseline.json` 一致，基线清单没有改动。
- 后端全量测试：1339 通过、2 项缺官方 AF V1.2 启动模板而跳过、2 项已知缺陷预期失败，0 失败，耗时 231.94 秒（含当天新增的 5 条测试：原生构建回执 3 条、IO 绑定类型校验 2 条）。README 的测试段从只列 AF 子集改为先列全量。

**IO 绑定端到端（第 ③→④ 步）**

- 仓库里没有 KUKA 单元的真实 IO 表，接口文档第 8 节只有逻辑信号清单。这次用一份演示点表 `evidence/kuka-tool-cell-demo-io-tags.csv` 跑通，地址是示意值，不是电气设计的真实地址。表里 25 个点位，其中 4 个是不参与蓝图的干扰点。
- 绑定走的是第 ③ 步的服务函数：推荐 21/21 正确且高置信，干扰点全部没有被使用；臆造地址、方向不符、两个信号占同一地址这三项都被拒，错误码分别是 `unsourced_io_address`、`io_direction_mismatch`、`duplicate_io_address`。绑定在独立的副本上做，`af-workspace/` 没有改动。
- 原生构建产物是 `evidence/KUKA_ToolCell_AF_v3_bound_demo_20261205.zap19`（SHA-256 `c030b9095e75fdd7ac1b1e1714f2cda99879f21e6075c05da34b3917b0cfe5f3`）和 `evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`。博途 V19 的 14 个阶段全部通过，`PLC_IO.xml` 导入成功；首次编译 0 错误 13 警告，目录分组后归档重开再编译 0 错误 1 警告；42 个程序块齐全，OB 编号符合 `[uu][ee][t]`。生成的程序没有在 PLC 或仿真上运行。

**原生交付路径上此前没有被真机验证过的问题**

- Release 桥接二进制停在 12-01，不含 12-02 加入的变量表导入。原生构建优先用 Release，`dotnet test` 只产出 Debug，所以 C# 的 106 项测试通过并不代表原生构建用的是新代码。
- V3.0 的中央 OB 叫 `Main` / `Startup`。带分组导入时 `ImportOptions.Override` 覆盖不到根组里出厂默认的 OB1，博途报重名。离线构建现在在导入 OB 之前清除新建工程里的同名默认块，回执多一个 `defaults` 阶段。
- 目录分组用「导出 → 删除 → 再导入」移动块。被移走块的引用方随即变成未编译状态，轮到它时导不出，第一次运行 36 个块里有 10 个失败。现在移动失败时先编译再重试一次。
- 后两个问题与 IO 绑定无关。`b7a6fd6`（12-02）之后的 V3.0 产物此前没有做过原生构建，仓库和界面作业记录里上一份回执都是 12-01 或更早。修复后用规范的 `af-workspace/`（未绑定）重建也通过：13 个阶段全部通过，首次编译 0 错误 12 警告，归档重开再编译 0 错误 0 警告，回执在 `evidence/kuka-tool-cell-v3-unbound-native-receipt.json`。
- 遗留一条警告没有完全定位：绑定工程归档重开再编译时报「使用了硬件组态中不存在的输入/输出」。未绑定工程没有这条警告，所以它来自绑定的 IO 地址。HR001 真实点表那次的来源是明确的（见下一节）；演示点表那次的具体地址没有定位。

**真实 IO 表（HR001 的 `PLC_IO`）**

- 用户提供的是 HR001 的博途打印版变量表 `PLC_IO.pdf`（113 个点位，SHA-256 `aa1acfe3d0fb1ba47928bc7720f2ce55f2332116a059c48a65f7e2476a8adb2e`），走的是工作台的博途 PDF 解析路径。解析结果与同目录 `PLCTags.xml` 逐点核对：名称、地址、数据类型 113 个全部一致，注释去掉空白后零差异（打印件在换行处多出空格）。
- 这张表和蓝图不是同一套设计，需求文档写明不沿用 HR001 工程。HR001 只有 A、B 两个工位有在位检测和夹紧缸，没有电池电压、电流模拟量，没有换电位和扳机。所以 21 个逻辑信号只绑了语义站得住的 11 个：快换盘 3 个对应 Z7（`QZ07ExtEvt`、`QZ07RetEvt`、`IZ07ExtPos`），1、2 号工具位对应 A、B 工位（`AStation_ToolOn1/2`、`BStation_ToolOn1/2`、`QZ04ExtEvt/RetEvt`、`QZ03ExtEvt/RetEvt`）。其余 10 个保持未绑定，原因逐条记在 `evidence/kuka-tool-cell-hr001io-bind-report.json`。工具识别针和扳机各有近似候选，要确认后再绑。
- 推荐器在真实数据上召回很低：21 个信号只有 1 个得到高置信推荐。`EE_Clamp`「快换盘夹紧」和 `QZ07ExtEvt`「快换盘锁紧电磁阀」是同一个动作，因为「夹紧」「锁紧」字面不同、中文又没有分词，得分不到 0.05。另有几个低分推荐是错的，把 1 号工具位的传感器推荐成了 B 工位。演示点表上的 21/21 是因为注释照抄了蓝图标签。改进推荐器之前，真实项目的第 ③ 步要靠人工在下拉框里选。
- 真实数据暴露了绑定器的一个漏洞，已修复：应用绑定时只校验地址格式、方向和来源，不校验点位的数据类型，Bool 信号可以绑到 `%IW10` 这样的 Int 字。现在类型不兼容报 `io_type_mismatch`，手工地址的形态也要与类型一致（`io_address_form_mismatch`）。变量表同时改为沿用点表的数据类型：Real 信号读 Int 字点位时，PLC 里的点位仍是 Int。
- 原生构建通过：`evidence/KUKA_ToolCell_AF_v3_hr001io_20261205.zap19`（SHA-256 `45007730c954bbd1801b66d0584ba943403f9386f9b8a52844e98129c8010ef6`）和 `evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`。14 个阶段全部通过，首次编译 0 错误 13 警告，归档重开再编译 0 错误 1 警告。回执里 `io_binding` 如实记为 `pending`。那条警告在这次来源明确：HR001 的点位在 `%I2`–`%I3`、`%Q4`–`%Q5`，离线工程只建了 CPU，这些地址超出 1511C 自带的 IO 范围。真实机床上它们接在扩展模块上。

**PLCSIM**

- 本机 PLCSIM Advanced V8.0 可用：API 装配、仿真引擎、虚拟网卡都在，注册实例成功（许可有效），`PowerOn()` 9 秒进入 Booting。
- 生成的程序仍然没有运行过。装载程序只能通过博途下载，桥接程序没有下载命令，要用 Openness 的 `DownloadProvider` 新开发。仿真实例与工程 CPU 型号如何匹配、实例 IP 与虚拟网卡如何绑定，都还没有验证。
- 2026-12-06 更新：桥接已经有下载命令（`OnlineService`，走 Openness 的 `DownloadProvider`），调试闭环和实测记录见 `docs/30` §1.6。工作台步骤④对 KUKA 工程（IO 未绑定）的原生构建通过：14 个阶段，首次编译 0 错误 12 警告，分组后 0 错误 0 警告，42 个程序块齐全。此后离线构建多一个 `simulationSupport` 阶段（新建工程后打开「编译块时支持仿真」，这是下载到仿真实例的前提），共 15 个阶段；上面各节回执里的 13 / 14 个阶段是当时的数字。
- 生成的程序仍然没有在仿真上运行过：对仿真实例的下载已经能发起，但 TIA 报 `Connect to module failed`，定位到本机 PLCSIM 在建立连接途中复位连接（`docs/30` §1.6）。

### 2026-11-30 项目蓝图工作台全量开发与多端验证

依据仓库根目录 `docs/af_plc_blueprint_requirements.html`，在工站编译器与单站工作台基础上完成了**项目蓝图工作台**全量开发（详述见 [30-blueprint-workbench.md](./30-blueprint-workbench.md)）：

- **编译器与回放增强（`plc_engine/af/station/`）**：新增结构化错误定位 `SpecError.diagnostics`、跨站类型与 `@DB.Member` 多写检查、`HandshakeSpec` 静态与运行时协议校验、多站 `replay_cell` 与 `compare_replays` 首个行为差异扫描定位、缺失条件 `observed: None`（前端展示为「未知」）与提供端溯源，以及 `cells.json` / `manifest.json` 的 `io_binding` 与 `source_sha256` 元数据。
- **后端多项目与自然语言编排（`gateway/app/services/plc/`）**：补齐项目全生命周期隔离、TIA XML/已有工程对象还原状态分类（`object_states`）、多对话持久草稿/关闭丢弃与 3-way 冲突重算、蓝图图模型投影与 `/port-check`、原子 `batch` 提案与 `graph_diff`，以及 `blueprint_nl.py` 调用路径消歧与多站生成。
- **前端两层蓝图画布与工作台（`frontend/src/shell/`）**：默认首页收敛为「新建项目」「导入项目」「最近项目」；总图区分可执行工站（如 `ST60`）、外部接口/物理工位（如 `工具休息工位 1-3`、`换电位`，双击可定位关联工站与信号）、上位机与待确认导入对象；支持工艺区折叠、业务关系收线/展开、站内子流程折叠、端口拖拽兼容预览与原地提示、视口恢复、回放预设比对与历史归档交付。
- **实测验证**：`test_blueprint_projects.py`、`test_af_workspace_api.py`、`test_af_station_compiler.py`、`test_af_station_replay.py`、`test_greenfield_legacy_guard.py`、`test_project_store.py` 共 **100 项**通过；前端 `tsc -b && vite build` 0 错误，`vitest` 21 文件 **285 项**及 `BlueprintWorkspace.test.tsx` **9 项**通过。

### 2026-11-28 工作台交互验收

- 浏览器选择 ST60 步骤 53，输入完成反馈连续保持半秒，生成 300 → 500 ms 的真实提案。两版回放在第 43 次扫描出现差异，原版进入步骤 54，提案继续等待步骤 53。
- 在页面保存版本、刷新、通过历史快照恢复原规格。验收后当前规格恢复为 `d639edc782e64ed61be0e3116c598dc55eacc46530a16838f149ba2b411b5c5b`，步骤 53 为 300 ms。
- 页面下载已有 V19 归档，下载文件 SHA-256 与原回执一致，为 `ea539c9fb2b81d2bdcd756ac7384521280a71bada3cbec56907c4ee6befe9c54`。390 × 844 窄屏无页面横向溢出，浏览器错误日志为空。
- 相关 Python 测试 61 项通过，前端全部 281 项通过。新增覆盖多行 YAML 参数插入、保存失败回滚、版本读取、构建记录恢复及归档内容校验。

### 2026-11-27 增量验证

- `StationReplay` 直接解释编译器解析后的 ST60 步骤。10 项离线回放测试覆盖正常任务、先放后取、换电与断点续作、免打扰、取消、短间隔、识别不符、机器人超时及故障复位；故意删掉先放工具规则的变异会触发命令顺序断言。设备状态由测试输入提供，驱动行为和生成的 SCL 尚未执行验证。
- 可用 `python -m plc_engine.af.station.replay ../af-workspace ST60 <场景.json>` 回放 JSON 扫描序列。文件是数组，每项包含 `host`、`status` 和可选的 `dt_ms`，输出步骤、报警、命令与最终变量。
- 后端全量测试：1255 通过、2 项缺官方 AF V1.2 启动模板而跳过、2 项已知缺陷预期失败，耗时 228.87 秒。HR001 旧导入器把含 `TYPE` 字样的 FB 源码误判为 UDT；冻结链未在本轮改动。
- KUKA 工作区重新生成 19 块、21 个文件，规格哈希仍是 `d639edc782e64ed61be0e3116c598dc55eacc46530a16838f149ba2b411b5c5b`。前端生产构建通过，重启后的 HTTP 预检返回 1945 条 SCL 行映射。
- 通过界面使用的 `/api/v1/plc/af-workspace/native` 后台作业再次构建 V19。首次编译 0 错误、12 警告；归档重开编译 0 错误、0 警告，缺失块 0。回执在 `evidence/kuka-tool-cell-v3-api-native-receipt.json`，可重开的未绑定工程归档在 `evidence/KUKA_ToolCell_AF_v3_unbound_20261127.zap19`，SHA-256 为 `ea539c9fb2b81d2bdcd756ac7384521280a71bada3cbec56907c4ee6befe9c54`。
- 新消息提取版的第二次原生构建在 TIA Openness 访问授权窗口等待，本机 UI 自动化无法激活该窗口，900 秒后超时。没有覆盖上一条已验收的归档；用户点一次授权后需要重跑消息文本验收。

没做到的：

- 没有在 PLC 或仿真上运行过；离线回放、浏览器预检和博途原生编译不能代替运行验收。
- 现场 IO 没有完整绑定。`af-workspace/` 里的规范工程信号表没有地址。HR001 真实点表只对上了 11/21 个信号（见 2026-12-05 条目），其余 10 个在 HR001 上没有对应点位。完整绑定的样例用的是演示点表，地址是示意值。
- 上位机接口块 `DB_Host` 是按字段清单拟的，不是上位机实际提供的那块 DB。换电位只有一个占位信号。
- 图检查只查跳转目标、可达性和走不出的环，没有孤立步检查，也没有自动归航。
- 每次原生验收都新建一个工程，没有按块哈希做增量同步。
- 报警历史和请求流水号断电后是否保持，没有验证。接口文档里说的 16 条请求记录没有实现，目前只保留最近一个请求编号。
- v3.0 骨架里的模式、互锁、归航三个块没有单独生成，相关逻辑都在 `FB_ST60_Auto` 里。
- `af-workspace/` 还是产品仓库里的普通目录，没有做成独立的 Git 仓库，也没有提交与回退引擎。
- 蓝图对话的 NL 合成（`blueprint_nl.py`、`blueprint_synthesizer.py`）和多格式资料解析（`blueprint_docs.py`）已经实现并有契约测试。Git 提交与回退引擎、EPLAN 解析、OPC UA 客户端没有开始。气泡内 SVG 改成了 React Flow 画布。

实现时有几处是按默认做法定的，清单在接口文档第 10 节，需要逐条确认。

## 9. 本次提交结构

1. `docs`：v3.0 目标架构、开发计划、KUKA 工具单元的工艺规则与接口。
2. `feat(af)`：工站编译器、驱动库、单元文件、原生构建工具、测试和验收回执。
3. `docs`：本文和 README。

原生构建工具依赖桥接服务的 `build-offline-project` 命令，对应的 C# 源文件 `OfflineProjectBuild.cs` 不在这次提交里。
