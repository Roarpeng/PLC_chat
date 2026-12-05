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
│   └── services/plc/             # session_store/compile_jobs/chat_ops/llm_explain/
│                                  # blueprint_projects/blueprint_docs/blueprint_io_binder/blueprint_synthesizer
├── frontend/           # React 19 + Vite + TS 工业工作台(规范见 DESIGN.md)
│   └── src/           # 4 步引导式蓝图工作台(BlueprintWorkspace + StepIntake/Binding/Delivery)/
│                       # 两层画布/滑动式变更审查与历史抽屉
├── industrial/tia_openness_cli/  # C# .NET Openness CLI(支持标签表与 AF 分组导入)
├── DESIGN.md           # 前端工业制图设计系统与 4 步工作台交互规范
├── tests/              # 后端单测、契约测试与前端 Vitest
└── docs/               # 编号文档 01-31(见下)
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
| **项目蓝图工作台 (AF V3.0)** | 四步引导式工程流（`① 需求与资料 → ② 逻辑蓝图 → ③ 实体 IO 与通信绑定 → ④ 验证与生成博途`）；支持两阶段自然语言 + AI 蓝图合成与 3 轮自愈、Excel IO/博途 PDF/上位机通信表解析与可溯源绑定（`IoMapping` + `PLC_IO.xml` + `DB_Host`）、AF V3.0 `[uu][ee][t]` 多 EM 架构、6 类标准 CM 驱动、`AF-01 ~ AF-16` 静态门禁、多对话 409 重算、多站回放对比与 V19 原生归档交付。见 `docs/30`、`docs/31` 与 `DESIGN.md` |

## 快速启动

```bash
cd plc_project
python tools/devctl.py up gateway   # 网关 :8000
python tools/devctl.py up web       # 前端 :5173
```

> 默认入口为项目蓝图工作台（`http://127.0.0.1:5173/`）；如需切换旧版数字孪生工作台，可访问 `?workspace=legacy` 或点击页头返回入口。

## 测试

```bash
cd plc_project
uv run pytest -q  # 全量：1339 passed, 2 skipped, 2 xfailed（含存量链冻结守卫 tests/unit/test_greenfield_legacy_guard.py）
uv run pytest tests/unit/test_af_engine.py tests/unit/test_af_station_frame.py tests/unit/test_af_station_compiler.py tests/unit/test_af_station_replay.py tests/contracts/test_blueprint_projects.py tests/contracts/test_af_workspace_api.py tests/contracts/test_blueprint_docs_and_io.py tests/contracts/test_blueprint_synthesizer.py -q  # AF 核心子集：126 passed, 1 skipped
dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal  # 107 passed
dotnet build industrial/tia_openness_cli/src/TiaOpenness.Server/TiaOpenness.Server.csproj -c Release  # 改过 C# 源码后必须执行：原生构建用的是 Release，dotnet test 只产出 Debug
cd frontend && npm run build && npx vitest run --config vite.config.ts src/shell/BlueprintWorkspace.test.tsx src/shell/BlueprintSteps.test.tsx  # tsc/vite + 12 passed
```

## 工站编译器

启动项目后默认进入「项目蓝图工作台」（或访问 `http://127.0.0.1:5173/?workspace=station`）。页面按项目隔离管理规格、多对话、视图布局、回放与 V19 构建归档；导入 KUKA 工具单元时，`ST60` 作为可执行工站可双击进入步序，工具休息工位与换电位等作为外部接口展示待绑定信号与所属工站跳转。

「场景回放」用相同的扫描输入比较已保存版本与草稿，自动定位首次差异，并可查看机器人命令。内置 KUKA 正常任务和换电续作场景，其他工站可编辑 JSON 扫描输入。「工程详情」提供 YAML、SCL、信号和报警表，源码仍可直接编辑与导入。

版本快照与构建回执保存在 `af-workspace/.studio/`，页面刷新后会恢复当前工程入口、步骤和本机草稿。历史版本先载入为草稿，审查保存后应用。原生构建只接受已保存的版本，新建 V19 工程后提供归档下载与 SHA-256 校验。交付记录同时核对规格哈希和生成源码哈希。IO 绑定链路已跑通到 V19 原生归档：完整绑定（21/21）用的是一份演示点表，地址是示意值（`evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`）；HR001 的真实点表只对上了 11/21 个信号（`evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`）。现场 IO 绑定和 PLC/PLCSIM 运行验收待后续完成。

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
| 30 | 项目蓝图工作台(4 步工程向导/多源资料 IO 绑定/NL 蓝图合成/多对话冲突重算/V19 交付) |
| 31 | 蓝图 → Automation Framework V3.0 映射契约(`[uu][ee][t]`/PackML 17态/通用CM驱动/`AF-01~AF-16`) |
