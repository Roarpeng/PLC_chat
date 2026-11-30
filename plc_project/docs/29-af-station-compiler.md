# 29 · 工站确定性编译器：单元 YAML → AF 三层 SCL → 博途 V19 原生编译

范围：2026-11-23 至 11-26 的工作。目标架构见仓库根目录 `docs/af_plc_v3_0.html`，开发计划见 `docs/af_plc_v3_0_dev_plan.md`，
首个落地对象（KUKA 多工具作业单元）的工艺规则与接口见 `docs/tool-cell/01-rules-and-interfaces.md`。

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
