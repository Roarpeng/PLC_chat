# PLC_chat — 可验证的西门子 TIA / SimaticML 工业 PLC 智能工程系统

从自然语言对话到博图真实编译闭环的全栈工业 PLC 工程 workbench:**离线解析 → PLC-IR → 知识图谱 → 数字孪生画布 → NL 编辑 → 带证据的变更事务(PCEC)→ TIA Openness 1:1 回写与严格编译**。老项目 LAD 逆向转 SCL 在真实工程上等价性抽样 9/9;导入工程自动 AF 角色标注(物理冻结,字节级证明)。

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

## 核心能力

| 能力 | 说明 |
|---|---|
| **导入自动 SCL 化 + AF 角色标注** | 可读块自动转 SCL(等价性 9/9);每块自动标 AF 角色(Unit/EM/CM/Global/Safety);物理完全不动(DB 偏移/IO/OB 号/F 块,字节级测试证明);无法判定的诚实标注「待人工确认」;PCEC 事务留痕;加密块只提接口 |
| **需求驱动新建工程** | 对话输入工艺需求 → 需求卡(前置/序列/异常/约束/验收+三态来源)→ 确认工艺意图(≠批准修改)→ 一键创建标准工程+自动生成逻辑块;AF+IEC 61131 双门禁零违规;设备自动分类(电机/气缸/传感器→标准 CM) |
| **LAD→SCL 高保真逆向** | FlgNet 折叠为表达式 IR 再直译;`</>` 源码下钻(原始 XML/直译 SCL/归约追踪) |
| **NL 编辑与意图路由** | 简单/复杂问句直答,编辑走 ops;指代性指令(「按步骤全部修改」)依据分级压缩历史解析;不捏造变量;命名遵循 i_/o_/stat_ 惯例 |
| **双模式 LLM** | 简单直答(thinking 关),复杂深想;页脚标注「深度思考」 |
| **PCEC 变更事务** | change_id 贯穿 UI→编译→账本;基线门禁(工程变化→过期拒绝);V0-V3 分级验证;变更记录面板;四层审查(工艺/逻辑/源码/验证) |
| **真机回写闭环** | 确认门禁→写前备份 fail-closed→外部源导入→严格编译→错误归因→一键自愈;TIA V19 真机验证全绿 |
| **跨浏览器会话** | 服务端账本+本地缓存;删除墓碑防复活 |
| **Chat UX** | 时间标签、复制、Markdown、流式打字机 |
| **项目蓝图工作台 (AF V3.0)** | 五步引导式工程流（`① 需求与资料 → ② 逻辑蓝图 → ③ 实体 IO 与通信绑定 → ④ 验证与生成博途 → ⑤ 调试运行`）；AI 仅辅助工程师澄清逻辑并编辑结构化蓝图 YAML/JSON，严禁直接生成 PLC 代码（`RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN=false` 默认拦截旧版 `/api/v1/plc/canvas/{chat-ops,fix-loop}` 返回 403），全部程序由后端确定性编译器与 V19 原生构建产出；支持 Step 1 槽位驱动多轮 LLM 引导访谈（5 域完备度追踪、L1 阻塞追问与 L2 显式假设）及 Step 2 LLM 优先理解门禁（未映射句段整条拦截不丢句、多轮 `pending_intent`、高影响修改两步 `confirm_plan` 先确认计划再进 Diff 审查；未配置 LLM 明确提示接入而保留表单/快捷添加离线通道）、两阶段自然语言 + AI 蓝图合成与 3 轮自愈、Excel IO/博途 PDF/上位机通信表解析与可溯源绑定（`IoMapping` + `PLC_IO.xml` + `DB_Host`）、AF V3.0 `[uu][ee][t]` 多 EM 架构、6 类只读共用标准 CM 驱动、`AF-01 ~ AF-18` 静态门禁、全局唯一 `device_id` 与物理位置标签、多对话 409 重算、多站回放对比与 V19 原生归档交付；第 ⑤ 步把构建下载到 PLCSIM 仿真实例/真机（必须由人确认 `confirm=true`），经 OPC UA **只读**监控实时状态、阻塞定位（含期待值与提供者溯源）与故障物理定位（`resolvedAlarm` 输出 `[deviceId @ physicalLocation]`，经本地 `asyncua.Server` 环回验证通过）。工程按「调度节点 + 物理工位」构建：调度节点只经端口串联物理工位（拥有物理设备会被编译器及 `AF-17` 拒绝），相同元器件共用标准驱动并凭 `device_id` 精确定位。见 `docs/30`、`docs/31`、`docs/32` 与 `DESIGN.md` |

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

## 文档索引(docs/)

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
| 23 | AF 内置化契约(两入口/导入自动 AF/需求驱动生成) |
| 24 | IO-DB 与 Mermaid 契约 |
| 25 | Gemini 式重构契约 |
| 26 | V3.0 进度独立审计 |
| 27 | 安全修复记录 |
| 28 | LongTaskCenter 统一长任务中心 |
| 29 | 工站确定性编译器(单元 YAML 生成 AF 三层 SCL,博途 V19 原生编译) |
| 30 | 项目蓝图工作台(5 步工程向导/多源资料 IO 绑定/NL 蓝图合成/多对话冲突重算/V19 交付/调试运行) |
| 31 | 蓝图 → Automation Framework V3.0 映射契约(`[uu][ee][t]`/PackML 17态/通用CM驱动/`AF-01~AF-18`) |
| 32 | 目标架构收敛审计与闭环验证（两层节点隔离/共享驱动唯一 ID/AI 禁写码门禁/OPC UA 只读调试环回） |
