# PLC_chat · 从自然语言到 AF 工程与在线调试

以设备为主线，工程师描述工艺，AI 提出可编辑的项目总图和设备内部步序；人和 AI 共同检查设备协作、触发条件、IO 映射与异常处理。确认版本后，由确定性编译器生成 Siemens Automation Framework (AF V3.0) 工程；下载单独确认，在线调试应回到与 PLC 程序匹配的蓝图，定位到具体步骤、元器件和安装位置（产品架构与目标设计见 [V3.0 架构参考](docs/plc_chat_v3_0.html)、[项目蓝图工作台](docs/30-blueprint-workbench.md) 与 [蓝图与 AF 映射](docs/31-blueprint-af-mapping.md)）。

西门子是首个工程交付目标。IronPLC 已完成两类离线逻辑试验，西门子侧的同条件运行轨迹仍待采集。

[工艺访谈与自动生成验收](docs/34-workflow-generation.md)记录任务选位、设备操作、采集与点表匹配的适用范围及从新建开始的两次 V19 离线验证。

## 纯工位互斥工具休息模板与逐题 IO 深度访谈 · 2026-12-17

- **纯工位工具休息 / 取放仲裁模板（`std.tool_rest_station` / `STD-REST v1`）**：由 [tool_rest.py](plc_engine/af/flow_templates/tool_rest.py) 实现，**不包含任何外部运动控制**，只负责本工位状态判定与接口仲裁（外部仅暴露 `Req_Pick` / `Req_Place` / `ToolID`、`Allow_Pick` / `Allow_Place` / `Op_Done` 及 `ErrorID`）；强制取/放严格互斥，支持按名称关键词自动匹配升级蓝图中的休息工位，可选配置「待机常闭防尘盖 / 锁紧缸（收到合法请求才开盖解锁，取放完成再关盖锁紧）」与「硬件 ToolID 核验」。
- **标准化 `DInt SS_CC_PP ErrorID` 编码**：按十进制 `Station * 10000 + Component * 100 + Problem` 统一生成故障码（元器件类别：`01` 工位逻辑、`02` 在位传感、`03` ToolID 识别、`10` 锁紧/保护盖机构；覆盖请求互斥冲突 `21`、空位禁取 `22`、满位禁放 `23`、专属工位禁放 `24`、交接超时 `25`、交接异常中断 `26` 等诊断位）。
- **逐题 / 多题实时 IO 深度访谈**：[blueprint_intake.py](gateway/app/services/plc/blueprint_intake.py) 强化了 IO 控制信号、互锁时序与保护盖/锁紧逻辑澄清；前端 [IntakeGapList.tsx](frontend/src/shell/IntakeGapList.tsx) 支持单题点击即提交并实时刷新下一题，以及多题并行作答/部分提前提交刷新。

## 统一总览与工位级标准模板 · 2026-12-17

- **全铺工程总览与统一可拖拽总图**：首页「工程总览」移除固定宽度限制并改为全视口 6 列自适应铺开布局（上排 3 卡、下排 2 卡全宽填充）；第 ② / ⑤ 步项目总图取消 `[作业流转 | 系统连线]` 双栏拆分与重复顶部工位胶囊行，回归统一全铺可拖拽 `<BlueprintCanvas />`（支持拖拽落位持久化、卡片 `IO x/y` 绑定进度胶囊直达第 ③ 步、默认隐藏 Host 虚线并保留开关），低频工具收纳至 `更多 ▾` 菜单。
- **工位级模板库与自定义模板增改删**：禁用半边独立取/放创建，默认目录仅暴露成套双流程「标准取放工位（`std.pick_place_station` / `STD-P&P v1`，同步植入 00–70 取料 + 放料）」与「通用作业工位（`std.general_work_station` / `STD-WORK v1`，00–40 + 999）」，支持 `1–8` 同类多实例生成、可选接入调度站及自定义模板完整 CRUD / 将已调优工站「存为自定义模板」。
- **工站内可读垂直 SFC 与智能对话提示**：站内默认全屏垂直分层 SFC 流程图以中文人话展示动作/等待/分支条件（原始变量保留在 Tooltip），顶部可折叠「常驻安全监视（Guards）」栏，右侧空对话区依据当前总图/工站/步骤上下文推送精准建议；第 ① 步提供「跳过访谈，直接搭建工位 →」直达入口。详见[工位级标准模板与全铺总览说明](docs/43-station-templates-and-fullbleed-overview.md)。

## 工作台交互与标准流程节点库 · 2026-12-16

工作台已升级为左侧可折叠工程目录树（`224px` ↔ `48px`）、5 卡片工程总览首页、右侧可隐藏单停靠栏（多对话与内联草案审查），并将第 ② 步和第 ⑤ 步的项目总图与节点分析视图全部铺满可用工作区。

第 ② 步蓝图与 AF 引擎接入可扩展标准流程节点库（首期核心 `STD-PICK v1` / `STD-PLACE v1`，内置 H2S/S2H `00`~`70` 步握手与 1 对 N 复用）：支持按节点命名自动匹配模板、5 项硬件能力裁剪（消灭幽灵 IO）、安全骨架锁定（`20/30/50/60/70`）、右侧「流程模板微调」L1/L2 微调与 L3「拆解为普通步骤」逃生舱。详见[工作台与标准流程节点库记录](docs/42-workbench-and-flow-templates.md)。

## 多步占用、手动干涉与掉电恢复 · 2026-12-14

第 ① 步可以按从外到内的顺序声明连续占用段与重新上电策略。第 ② 步可追踪最后实际占用步、重启前的任务与持有者。第 ④ 步「资源与恢复」可用同版记录推演一到两个手动动作的干涉，或生成独立的掉电演练。启用上电复核的 AF 工程在启动时清除旧许可，锁定并等待复核，显式复位只回到待命。

[台架离线副本 `1d98b42eb309`](docs/41-nested-recovery.md) 的 4 组回放共 406 帧，重算结果逐帧一致。V19 重开复编为 0 错误、1 条硬件 IO 警告，仍有 8 个点待绑定。手动推演只分析已声明区域，断电前的任务来自回放记录。现场重启时序、真实机械空间及手动许可尚待验证。未下载到 PLC 或仿真器。

## 从 AI 工艺理解到 AF 资源互锁 · 2026-12-14

第 ① 步可在新工艺或已有蓝图中描述共享区、申请和占用步骤、释放反馈、优先级与复位策略。审查通过后，规则随工程版本进入 AF 步序、协调数据块和监控映射。第 ② 步可直接跳到排队、超时、拒绝复位和复核通过的扫描，追查释放反馈及最后占用步。第 ④ 步可从本版规则开始分析，并在构建前核对受控区域和点位。

台架离线副本 `9ab7d775b010` 已通过正常与故障回放、博途 V19 编译和重开复编。85 个预期程序块齐全，复编 0 错误、1 条硬件 IO 警告。共享区和时限为测试假设，8 个信号待绑定。未下载到 PLC 或仿真器。详见[适用范围与回放记录](docs/40-coordination.md)。

## 共享资源与恢复核对 · 2026-12-14

第 ④ 步「设备能力」可查看动作对应的步骤、反馈与超时。「资源与恢复」按同版回放分析占用、等待、冲突、相互等待和缺测，支持返回原始设备步骤并对照延迟释放的假设。恢复核对关联任务、请求轮次、实例、断点和释放记录，不发送复位或续作命令。详见[台架操作和验收记录](docs/39-resource-recovery.md)。

资源分析阶段已完成离线资源分析、七类异常反例与项目方法草案。真实机械干涉、现场资源归属和恢复许可仍需现场证据。

## 审核整改 · 2026-12-14

审核整改已完成 3 项 P0 和 2 项 P1 首版。以下结果均为离线证据。

| 已完成 | 可复核的结果 |
| --- | --- |
| P0 采集质量 | 缺测与真实零值分开处理。第 67 次扫描缺测后，恢复读数也不会消除该窗口的无效标记。 |
| P0 缺测判断 | 等待、分支、常驻监视和条件动作使用三值逻辑，否定未知不触发动作。 |
| P0 交付预检 | 核对归档与工程目录、版本、目标和待绑 IO，确认仅限本次范围，有效期 5 分钟且只能使用一次。 |
| P1 设备能力首版 | 由驱动声明核对单元件调用的参数、反馈和超时。 |
| P1 工程方法首版 | 双路反例按项目保留，草案、批准与版本引用分开。 |

审核整改阶段通过 265 项后端定向测试、110 项前端测试和前端生产构建。台架 610 次扫描的步号、动作、端口与报警和原归档一致。

[验收记录](docs/38-audit-remediation.md)覆盖采集有效性、缺测处理与交付预检。第 ④ 步可查看设备能力、预览旧采集协议升级和保存工程反例。第 ⑤ 步先检查构建、目标、版本及待绑 IO，单独确认后才能交付。页面检查本身不下载。

台架升级副本 `45f4f0a227f6` 已离线复编，仍有 1 条硬件组态警告和 8 个待绑信号。动作结束不等于数据有效，数据齐全也不等于产品合格。原工程和已归档版本未改写。

## 设备内部蓝图 · 2026-12-14

在[工作台](http://127.0.0.1:5173/)打开「② 逻辑蓝图」，选择设备。三个视图共用工站规格、选中步骤和扫描位置。变更逻辑仍需生成草案、审查差异并确认应用。

| 已完成 | 操作 |
| --- | --- |
| 工艺视图 | 按功能或步号查找步骤，查看进入动作、转换条件、完成动作和返回出口。拖线改接可切到「连线编辑」。 |
| 逻辑视图 | 展开条件，逐项对照预期与观测。选择反馈可查看实例编号、位置、IO 地址和点表出处。 |
| 时序视图 | 选择同版回放或导入整机扫描 JSON。点击波形定位扫描，选择第二份记录追查首次观测差异。 |
| 跨设备追踪 | 从总图等待链跳到提供方，核对请求与回执。分开显示本步读入值和扫描结束值，避免误报循环等待。 |

**台架复查**　在 B 位工具休息位选择取走异常记录，用正常记录作对照。第 54 次扫描，第二路检测在两份记录中分别为 1 和 0。沿单元调度第 106 步进入 B 位第 26 步，可定位到 `ST02-BG02`、`%I2.3` 和点表记录 #7。以上为离线模拟观测，旧记录缺少的单点值显示为未知。详见[操作与验收记录](docs/37-device-analysis.md)。

## 开发进度 · 2026-12-14

阶段共 24 项任务中的 15 项已完成、5 项进行中、4 项待独立验收（含审核整改项）。T14、T16、T17 已有离线分析和案例复用，现场核验与独立签认仍单列。

- 从项目页创建验证副本，保留已保存的蓝图和接线。原始资料、会话和构建记录留在原项目。展开“添加元件与位置管理”中的“位置与设备编号”，可单改实例，也可新增尚未分配任务和地址的预留位置。
- 在第 ④ 步导入 JSON 扫描记录，核对等待步骤、观测值和回放末态。“需求与交接”可追溯原句、提交方法升级、记录中断续作判断和独立交接演练。
- 选择目标快照后核对构建范围，再单独确认离线生成。新版本可在第 ② 步填写预期 OPC UA 地址，生成程序标识和心跳。旧工程缺少可核验标识时仅提供原始观测。
- “跨平台验证”在本机以 IronPLC 运行双路传感器判据或纯端口双站握手。当前只有离线回放和第二目标的运行记录，西门子侧仍待采集同条件的运行轨迹。

在第 ④ 步打开[工程方法核对](docs/35-method-library.md)，可比较双路取走条件、核对实例位置及查看续作反例。新保存的规格会锁定方法版本。旧项目可只读预览，不自动改写。缺测不再使否定等待条件成立。正式构建会拒绝未确认的占位节拍，并保留按构建核验的监控映射。

从新建项目输入工艺，上传点表，核对选位路径、动作和反馈。生成前检查元件是否实际参与执行、机器人交接是否配对、点位是否可唯一定位。已确认的工序校验失败时会停止生成。同型工位的模糊匹配需复核，明确留空的输入不会被自动绑定。

台架规格版本 `45012df45821` 包含 4 个工站、两条各 15 项操作的可选路径。113 个点表条目中有 18 个用于本版，另有 8 个逻辑输入预留。工程历史只有一次自然语言生成，没有导入修订文件。相同确认规格与依赖重算后，全部生成文件一致。

V19 原生编译与重开复编均为 0 错误。首编的 10 条输出初始化警告在分组后和重开时未再出现，保留驱动上电行为核查项。剩余 1 条警告涉及硬件组态缺少对应 IO。现场模块、实机联锁和重启行为仍需另验。未下载 PLC，客户点表、工程归档和运行记录留在本地。

[工作台](docs/30-blueprint-workbench.md)记录已有功能，[蓝图与 AF 映射](docs/31-blueprint-af-mapping.md)说明本仓库的 V3.0 自举实现，[验证记录](docs/32-target-architecture-audit.md)区分离线编译、监控环回与现场联调。

---

## 架构

```
plc_project/
├── agents/plc/tia/     # 【解析核心】SimaticML 解析、IR、FlgNet 折叠、SCL 转换、知识图谱
├── plc_engine/
│   ├── canvas_model.py           # 数字孪生画布模型(PLC + HMI)与错误归因
│   ├── canvas_tia_transpiler.py  # 画布 1:1 SCL 转译、回写打包(最小破坏/draft-only)
│   ├── pcec.py                   # PCEC 变更事务:状态机/基线哈希/事务账本
│   ├── af/                       # AF 内核(V1.2/V3.0 [uu][ee][t] 编号与结构规则)
│   ├── af/flow_templates/        # 可扩展工位级模板库（STD-REST 纯工位工具休息 / STD-P&P 双流程 / STD-WORK 通用作业 / 自定义模板）
│   ├── af/station/               # 工站确定性编译器:单元 YAML → AF V3.0 SCL/OB/PLC_IO.xml(docs/29, 31)
│   ├── standalone_api.py         # 100% 脱离博图的跨平台离线分析/翻译/审计 API
│   └── tia/                      # 【兼容占位】
├── gateway/app/        # 唯一 FastAPI 网关(端口 8000)
│   ├── routers/plc.py            # ingest/canvas/回写/编译/会话历史/变更账本/需求卡/AF
│   ├── routers/station_workspace.py  # 蓝图工作台、文档解析、IO 绑定、NL 合成与交付端点
│   ├── routers/runtime_debug.py       # 调试运行：仿真实例、下载、OPC UA 只读监控、蓝图实时状态
│   └── services/plc/             # session_store/compile_jobs/chat_ops/llm_explain/
│                                  # blueprint_projects/blueprint_docs/blueprint_io_binder/blueprint_intake/blueprint_synthesizer
│                                  # runtime_debug/opcua_monitor/runtime_expressions
├── frontend/           # React 19 + Vite + TS 工业工作台(规范见 DESIGN.md)
│   └── src/           # 5 步引导式蓝图工作台(BlueprintWorkspace + StepIntake/IntakeGapList/Binding/Delivery/RuntimePanel)/
│                       # 项目总图 / DeviceAnalysis 三视图 / 变更审查与历史抽屉
├── industrial/tia_openness_cli/  # C# .NET Openness CLI 与常驻桥接(标签表/AF 分组导入、PLCSIM 实例、下载)
├── DESIGN.md           # 前端工业制图设计系统与 5 步工作台交互规范
├── tests/              # 后端单测、契约测试与前端 Vitest
└── docs/               # 当前工作台文档 29–39 及历史技术记录
```

> 历史副本 `plc_gateway/` 已弃用,权威网关为 `gateway/app`。
> 仓库根目录的 `af-workspace/` 提供编译样例。工作台按项目保存规格和回放，存储结构见[项目与会话](docs/25-project-conversation-store.md)。

## 当前工作台

| 阶段 | 工程师能核对的内容 |
|---|---|
| 需求与资料 | 自然语言工艺、外部接口、待澄清项和假设。未配置模型时可使用图形表单。 |
| 逻辑蓝图 | 总图查看协作和等待链。设备内切换工艺、逻辑与时序，手工和 AI 修改均需审查。 |
| IO 与通信 | 核对信号来源、绑定地址、数据类型与上位机接口。离线构建可保留待绑定项。 |
| 验证与生成 | 结构检查 AF-01 至 AF-18，确定性生成 SCL、OB、变量表和诊断映射。另列博途 V19 原生编译和归档结果。 |
| 调试运行 | 下载需人工确认。只读监控核对项目、版本、运行标识与心跳后显示步骤。已验证本地环回，现场另验。 |

## 快速启动

Windows 下双击 `plc_project/启动项目.vbs`，停止时使用 `停止项目.vbs`。使用 GraphFlow 时，在 `plc_project` 目录运行 `launch_plc_stack`、`status_plc_stack` 或 `stop_plc_stack`。网关使用 8000 端口，工作台使用 5173 端口。

## 测试

在 `plc_project` 目录验证工具休息模板、标准模板库、嵌套占用、手动干涉和上电复核。下列测试使用独立工站数据，无需客户资料或连接 PLC。

```powershell
uv run pytest -q tests/unit/test_tool_rest_template.py tests/unit/test_flow_templates.py
uv run pytest -q tests/contracts/test_coordination.py tests/contracts/test_mode_analysis.py tests/contracts/test_resource_review.py
```

设备分析的最小回归和前端检查如下，更多用例见[设备分析验证清单](docs/37-device-analysis.md#回归清单)。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/contracts/test_device_analysis.py tests/unit/test_af_station_replay.py tests/unit/test_opcua_loopback_e2e.py
npm --prefix frontend test
npm --prefix frontend run build
```

修改 Openness 桥接后运行以下命令。原生构建使用 Release 产物。

```powershell
dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal
dotnet build industrial/tia_openness_cli/src/TiaOpenness.Server/TiaOpenness.Server.csproj -c Release
```

## 工站编译器

项目总图按工站展示协作关系。导入 KUKA 样例时，点选 ST60 可进入设备分析。只有信号、没有独立步序的物理位置会列出控制它的步骤，可直接定位到对应工站。

选择步骤后点「编辑步骤」，修改等待条件、超时、动作或跳转。审查差异后再应用。上传点表后系统按符号、方向和类型匹配，可在第 ③ 步复核候选。详见[工作台说明](docs/30-blueprint-workbench.md)。

调度节点通过端口与物理工位交互。同型工位共享模板步序，各自保存设备编号、位置和接线。编辑共享步序前先核对受影响实例。

**删除项目**：最近项目里的「删除」要点两下（第一下变成「再点一次确认删除」）；网关把删掉的项目和对话挪到工作目录的 `trash/` 下而不是直接抹掉，`POST /api/v1/plc/af-workspace/projects/{id}/restore` 可以找回。回收站不自动清理。

第 ④ 步用同一份输入比较已保存规格和候选规格。第 ② 步「时序」用同一版规格比较两份不同的回放输入。两处均可定位首次观测差异。

原生构建只接受已保存的版本，新建 V19 工程后提供归档下载与 SHA-256 校验。交付记录同时核对规格哈希和生成源码哈希。IO 绑定链路已跑通到 V19 原生归档：完整绑定（21/21）用的是一份演示点表，地址是示意值（`evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`）；HR001 的真实点表只对上了 11/21 个信号（`evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`）。现场 IO 绑定和 PLC/PLCSIM 运行验收待后续完成。

预检输出 `generated/source-map.json`，可按 SCL 行号定位到 YAML 步骤。`plc_engine.af.station.replay.StationReplay` 使用同一份解析后的工站规格做离线步序回放；这只验证工艺决策和命令顺序，现场驱动及 PLC 扫描结果待后续验收。

V19 已重开验证的未绑定工程归档：`evidence/KUKA_ToolCell_AF_v3_unbound_20261127.zap19`；相应原生回执：`evidence/kuka-tool-cell-v3-api-native-receipt.json`。该归档可在 V19 中打开并继续绑定现场 IO，不能直接下载到设备运行。

```bash
python -m plc_engine.af.station ../af-workspace                                   # 编译,输出到 af-workspace/generated
python -m plc_engine.af.station.replay ../af-workspace ST60 <场景.json>             # 按扫描序列离线回放,输出步骤与命令轨迹
python -m tools.build_station_v19 --workspace ../af-workspace --output <目录> --name <工程名>   # 新建博途 V19 工程并原生编译
```

## 文档索引

新建工程、编辑和调试以 [V3.0 架构参考](docs/plc_chat_v3_0.html)、[前端设计系统](DESIGN.md) 及下列文档为准。早期画布、Greenfield 和存量接口资料仅供维护对应模块。

| 编号 | 主题 |
|---|---|
| 29 | [工站确定性编译器](docs/29-af-station-compiler.md) |
| 30 | [项目蓝图工作台](docs/30-blueprint-workbench.md) |
| 31 | [蓝图与 Automation Framework 映射](docs/31-blueprint-af-mapping.md) |
| 32 | [目标架构与验证范围](docs/32-target-architecture-audit.md) |
| 33 | [上传与五步流程回归](docs/33-blueprint-upload-regression.md) |
| 34 | [工艺访谈、选位、自动绑定与原生编译](docs/34-workflow-generation.md) |
| 35 | [工程方法、双路反馈与交付检查](docs/35-method-library.md) |
| 36 | [台架与双站离线验证](docs/36-platform-verification.md) |
| 37 | [设备分析、时序对照与跨站排障](docs/37-device-analysis.md) |
| 38 | [审核整改与离线验收](docs/38-audit-remediation.md) |
| 39 | [共享资源、占用冲突与异常恢复](docs/39-resource-recovery.md) |
| 40 | [工艺约束、AF 互锁与复核复位](docs/40-coordination.md) |
| 41 | [多步占用、手动干涉和重新上电](docs/41-nested-recovery.md) |
| 42 | [工作台交互升级与可扩展标准流程节点库](docs/42-workbench-and-flow-templates.md) |
| 43 | [统一可拖拽总图、工位级标准模板与全铺工程总览](docs/43-station-templates-and-fullbleed-overview.md) |
