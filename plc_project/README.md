# PLC_chat · 从自然语言到 AF 工程与在线调试

[产品需求与验收场景](../docs/af_plc_blueprint_requirements.html)以设备为主线。工程师描述工艺，AI 提出可编辑的项目总图和设备内部步序。人和 AI 检查设备如何协作、每个动作凭什么完成、异常时如何处理。工程师确认版本后，编译器据此生成 Automation Framework 工程。下载单独确认，在线调试应回到与 PLC 程序匹配的蓝图，定位到具体步骤、元器件和安装位置。

[产品路线图](../docs/industrial_platform_roadmap.html)的目标是让其他工程师能复用同一套设计、交付与排障方法。西门子是首个工程交付目标。开源软 PLC 目前处于方案评估阶段。

[12 周开发计划](../docs/industrial_platform_development_plan.html)列出 24 项任务、依赖、代码位置与验收条件，从 KUKA 工具位扩展的两种需求开始，按方法复用、独立交付和跨平台验证分阶段推进。

[W01 试用与验证记录](../docs/tool-cell/03-w01-baseline.md)说明如何在 KUKA 示例中核对扩展需求、定位选位条件和复测工程版本。新建项目时，首段工艺先进入需求页，提交分析并核对关键条件后再生成蓝图。

[工艺访谈与自动生成验收](docs/34-workflow-generation.md)记录任务选位、设备操作、采集与点表匹配的适用范围及从新建开始的两次 V19 离线验证。

## 开发进度 · 2026-12-13

[开发计划](../docs/industrial_platform_development_plan.html#weeks)共 24 项，15 项完成，5 项进行中，4 项待独立验收。详见[台架和双站离线验证](docs/36-platform-verification.md)，包含实测范围、复跑方式和未验项。

- 从项目页创建验证副本，保留已保存的蓝图和接线。原始资料、会话和构建记录留在原项目。在逻辑蓝图中展开“位置与设备编号”，可单改实例，也可新增尚未分配任务和地址的预留位置。
- 在第 ④ 步导入 JSON 扫描记录，核对等待步骤、观测值和回放末态。“需求与交接”可追溯原句、提交方法升级、记录中断续作判断和独立交接演练。
- 选择目标快照后核对构建范围，再单独确认离线生成。新版本可在第 ② 步填写预期 OPC UA 地址，生成程序标识和心跳。旧工程缺少可核验标识时仅提供原始观测。
- “跨平台验证”在本机以 IronPLC 运行双路传感器判据或纯端口双站握手。当前只有离线回放和第二目标的运行记录，西门子侧仍待采集同条件的运行轨迹。

在第 ④ 步打开[工程方法核对](docs/35-method-library.md)，可比较双路取走条件、核对实例位置及查看续作反例。新保存的规格会锁定方法版本。旧项目可只读预览，不自动改写。缺测不再使否定等待条件成立。正式构建会拒绝未确认的占位节拍，并保留按构建核验的监控映射。

从新建项目输入工艺，上传点表，核对选位路径、动作和反馈。生成前检查元件是否实际参与执行、机器人交接是否配对、点位是否可唯一定位。已确认的工序校验失败时会停止生成。同型工位的模糊匹配需复核，明确留空的输入不会被自动绑定。

最终验证项目 `45012df45821` 包含 4 个工站、两条各 15 项操作的可选路径。113 个点表条目中有 18 个用于本版，另有 8 个逻辑输入预留。工程历史只有一次自然语言生成，没有导入修订文件。相同确认规格与依赖重算后，全部生成文件一致。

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
│   └── src/           # 5 步引导式蓝图工作台(BlueprintWorkspace + StepIntake/Binding/Delivery/RuntimePanel)/
│                       # 两层画布/滑动式变更审查与历史抽屉
├── industrial/tia_openness_cli/  # C# .NET Openness CLI 与常驻桥接(标签表/AF 分组导入、PLCSIM 实例、下载)
├── DESIGN.md           # 前端工业制图设计系统与 5 步工作台交互规范
├── tests/              # 后端单测、契约测试与前端 Vitest
└── docs/               # 编号文档 01-32(见下)
```

> 历史副本 `plc_gateway/` 已弃用,权威网关为 `gateway/app`。
> 仓库根目录的 `af-workspace/` 是用户新建工程的纯文本文件,由 `af/station/` 编译;v3.0 的目标架构与计划在仓库根目录的 `docs/`。

## 当前工作台

| 阶段 | 工程师能核对的内容 |
|---|---|
| 需求与资料 | 自然语言工艺、外部接口、待澄清项和假设。未配置模型时可使用图形表单。 |
| 逻辑蓝图 | 总图看协作，进入设备看步序。手工和 AI 修改均可查看差异、应用变更和对比回放。 |
| IO 与通信 | 核对信号来源、绑定地址、数据类型与上位机接口。离线构建可保留待绑定项。 |
| 验证与生成 | 结构检查 AF-01 至 AF-18，确定性生成 SCL、OB、变量表和诊断映射。另列博途 V19 原生编译和归档结果。 |
| 调试运行 | 下载需人工确认。OPC UA 只读监控能显示当前步、等待条件和报警。现有本地环回记录只覆盖监控逻辑，现场运行需另验。 |

旧版导入分析、LAD 转换、画布和 Greenfield 后端保留各自的技术记录。新建工程统一从蓝图工作台进入。

## 快速启动

```bash
cd plc_project
python tools/devctl.py up gateway   # 网关 :8000
python tools/devctl.py up web       # 前端 :5173
```

> 唯一入口为项目蓝图工作台（`http://127.0.0.1:5173/`）：自然语言对话驱动，从需求与资料生成 AF V3.0 博途工程。旧版数字孪生画布工作台、旧版 Greenfield 通道和旧版工站编译页的前端已于 2026-12-07 移除（页头的「返回」「旧版工具」与 `?workspace=legacy` 切换一并删除）；旧界面对应的 AI 写码端点（`/api/v1/plc/canvas/chat-ops`、`/fix-loop`）默认已通过 `RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN=false` 返回 HTTP `403` 禁用。

## 测试

```bash
cd plc_project
uv run pytest tests/unit/test_greenfield_legacy_guard.py tests/unit/test_arch_governance.py tests/unit/test_ai_no_codegen_guard.py tests/unit/test_blueprint_intake.py tests/unit/test_blueprint_nl_gate.py -q  # 存量守卫 / 架构治理 / AI 禁写码 / 多轮引导 / NL 理解门禁：20 passed（2026-12-09）
uv run pytest tests/unit/test_af_station_compiler.py tests/unit/test_af_station_frame.py tests/unit/test_af_station_types.py tests/unit/test_af_station_replay.py tests/unit/test_af_station_monitor_map.py tests/unit/test_runtime_debug.py tests/unit/test_opcua_loopback_e2e.py tests/contracts -q  # AF 核心 / 类型与唯一 ID / 回放 / 监控映射 / OPC UA 环回 / 网关契约：229 passed（2026-12-09）
dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal  # 135 passed（2026-12-08）
dotnet build industrial/tia_openness_cli/src/TiaOpenness.Server/TiaOpenness.Server.csproj -c Release  # 改过 C# 源码后必须执行：原生构建用的是 Release，dotnet test 只产出 Debug（0 错误）
cd frontend && npm run build && npm test  # tsc/vite 0 错误 + 88 passed（8 个测试文件，2026-12-09）
```

## 工站编译器

启动项目后进入「项目蓝图工作台」（`http://127.0.0.1:5173/`）。页面按项目隔离管理规格、多对话、视图布局、回放与 V19 构建归档；导入 KUKA 工具单元时，`ST60` 作为可执行工站可单击标题栏（或「进入步序 →」、工具栏的「进入工站 →」）进入步序，步序图按可读缩放从入口步打开、滚轮上下浏览，工具休息工位、换电位等物理工位自己没有步序，节点上写明由 ST60 的哪些步骤控制，单击列出这些步骤、双击直接进入第一步的编辑器，同时展示待绑定信号。

站内的运行逻辑在步骤编辑器里改：点一步，画布右侧出现编辑器，可以改这一步的等待条件、超时、周期检查、进入 / 离开动作和下一步，也可以在它后面插入一步、删除它、上移下移。改动先成为草案，在右侧审查抽屉里看过差异再应用；源码只动被改的那几行，工站文件里的注释原样保留。IO 表在第 ① 步上传后自动绑定拿得准的点位（符号名一致或 AI 语义匹配，一对一且方向 / 类型兼容，不覆盖已有绑定），拿不准的留在第 ③ 步由人确认；手工改绑时下拉里没绑过的点位在前、已绑的在底部。细节与已知边界见 `docs/30-blueprint-workbench.md` §1.5。

**调度节点 + 物理工位**：一句话里写了调度节点（「调度节点」「单元调度」「主控」或 `process 节点`），或者在第 ① 步选工艺模板「调度节点 + 物理工位（同型工位多实例）」，蓝图就按这个结构生成：调度节点 `ST00` 只做调度；能自己走完动作和反馈的物理工位才有步序，同一类工位是一份步序加多台实例（如 4 个装配工位 = `T01` 的 `ST01`–`ST04`），在任一实例里改一步全部实例跟着变；驱动块是公用的，每台设备在自己的工位里；报警的工位号由编译器按实例填，一条报警能定位到哪台设备、哪个工位、哪一步。这是通用能力，仓库里的 KUKA 示例（`af-workspace/`）没有按它重写。写法见 `docs/29-af-station-compiler.md` §4.1。

**删除项目**：最近项目里的「删除」要点两下（第一下变成「再点一次确认删除」）；网关把删掉的项目和对话挪到工作目录的 `trash/` 下而不是直接抹掉，`POST /api/v1/plc/af-workspace/projects/{id}/restore` 可以找回。回收站不自动清理。

「场景回放」用相同的扫描输入比较已保存版本与候选，自动定位首次差异。内置 KUKA 正常作业、作业中换电等预置场景，扫描输入是可编辑的 JSON。

原生构建只接受已保存的版本，新建 V19 工程后提供归档下载与 SHA-256 校验。交付记录同时核对规格哈希和生成源码哈希。IO 绑定链路已跑通到 V19 原生归档：完整绑定（21/21）用的是一份演示点表，地址是示意值（`evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`）；HR001 的真实点表只对上了 11/21 个信号（`evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`）。现场 IO 绑定和 PLC/PLCSIM 运行验收待后续完成。

预检输出 `generated/source-map.json`，可按 SCL 行号定位到 YAML 步骤。`plc_engine.af.station.replay.StationReplay` 使用同一份解析后的工站规格做离线步序回放；这只验证工艺决策和命令顺序，现场驱动及 PLC 扫描结果待后续验收。

V19 已重开验证的未绑定工程归档：`evidence/KUKA_ToolCell_AF_v3_unbound_20261127.zap19`；相应原生回执：`evidence/kuka-tool-cell-v3-api-native-receipt.json`。该归档可在 V19 中打开并继续绑定现场 IO，不能直接下载到设备运行。

```bash
python -m plc_engine.af.station ../af-workspace                                   # 编译,输出到 af-workspace/generated
python -m plc_engine.af.station.replay ../af-workspace ST60 <场景.json>             # 按扫描序列离线回放,输出步骤与命令轨迹
python -m tools.build_station_v19 --workspace ../af-workspace --output <目录> --name <工程名>   # 新建博途 V19 工程并原生编译
```

## 文档索引

当前工作台实现与验证见 29–35。01–28 以及 `docs/greenfield/` 记录早期方案、存量模块和专项调研。

| 编号 | 主题 |
|---|---|
| 01-13 | 架构基础:Windows Openness Worker、PLC 离线分析器、数字孪生画布、微服务化等 |
| 14 | Chat2PLC V2.5 蓝图存档 |
| 15-16 | LAD→SCL 契约与验证报告(等价性 9/9) |
| 17-18 | Siemens Automation Framework 调研与集成行动计划 |
| 19 | PCEC 契约(变更事务/状态机/V0-V3) |
| 20 | 对话历史压缩策略 |
| 21 | 工作台规范差距分析 |
| 22 | 工作台 P0 契约(需求卡/变更审查/批量删除护栏) |
| 23 | 旧版画布的 AF 导入与生成接口 |
| 24 | IO-DB 与 Mermaid 契约 |
| 25 | Gemini 式重构契约 |
| 26 | V3.0 进度独立审计 |
| 27 | 安全修复记录 |
| 28 | LongTaskCenter 统一长任务中心 |
| 29 | 工站确定性编译器(单元 YAML 生成 AF 三层 SCL,博途 V19 原生编译) |
| 30 | 项目蓝图工作台(5 步工程向导/多源资料 IO 绑定/NL 蓝图合成/多对话冲突重算/V19 交付/调试运行) |
| 31 | 蓝图 → Automation Framework V3.0 映射契约(`[uu][ee][t]`/PackML 17态/通用CM驱动/`AF-01~AF-18`) |
| 32 | 目标架构收敛审计与闭环验证（两层节点隔离/共享驱动唯一 ID/AI 禁写码门禁/OPC UA 只读调试环回） |
| 33 | [上传与五步流程回归](docs/33-blueprint-upload-regression.md) |
| 34 | [工艺访谈、选位、自动绑定与原生编译](docs/34-workflow-generation.md) |
| 35 | [工程方法、双路反馈与交付检查](docs/35-method-library.md) |
