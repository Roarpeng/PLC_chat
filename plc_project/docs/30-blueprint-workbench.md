# 30 · 项目蓝图工作台（Project Blueprint Workbench）

依据仓库根目录 [`docs/af_plc_blueprint_requirements.html`](../../docs/af_plc_blueprint_requirements.html)，在工站确定性编译器（`docs/29`）基础上实现以**项目身份**为主线的多对话、可编辑两层蓝图、自然语言/手工协同编排与版本化交付闭环。

## 1. 模块落位

| 层 | 核心文件 | 职责 |
|---|---|---|
| 编译与回放内核 | `plc_engine/af/station/{spec,scope,numbering,frame,emit,graph,replay,source_map,build,lint}.py` | AF V3.0 `[uu][ee][t]` 编号、PackML 17 态与 3 模式、6 类通用 CM 驱动、`IoMapping` + `PLC_IO.xml` + `block-groups.json`、`AF-01 ~ AF-16` 合规门禁、多站回放与诊断定位 |
| 项目与蓝图服务 | `gateway/app/services/plc/blueprint_projects.py`, `station_review.py`, `blueprint_nl.py`, `blueprint_docs.py`, `blueprint_io_binder.py`, `blueprint_synthesizer.py` | 多格式工程资料（Excel IO / 博途 PDF / 上位机通信表 / DB 源）解析与溯源；两阶段 NL-to-Blueprint 合成（`/blueprint/analyze`、`/blueprint/generate`、3 轮自愈 + 确定性回退）；1 对 1 物理 IO 绑定与防捏造校验；多对话 3-way `rebase` |
| 网关 API | `gateway/app/routers/station_workspace.py` | `/api/v1/plc/af-workspace/projects*` 全套端点（含 `/documents*`、`/io-bindings*`、`/host-comm/apply`、`/blueprint/analyze`、`/blueprint/generate`、回放对比与 V19 原生交付） |
| 设计规范与前端入口 | `DESIGN.md`, `frontend/src/App.tsx`, `frontend/src/state/stationWorkspace.ts` | 工业制图设计系统 Token、响应式断点与 P2/P3 全套类型安全 API 客户端 |
| 4 步引导式工作台 | `frontend/src/shell/BlueprintWorkspace.tsx`, `BlueprintStepIntake.tsx`, `BlueprintStepBinding.tsx`, `BlueprintStepDelivery.tsx`, `BlueprintCanvas.tsx`, `BlueprintImportModal.tsx`, `BlueprintReplayPanel.tsx`, `BlueprintDeliveryPanel.tsx` | ① 需求与资料 → ② 逻辑蓝图（全宽画布 + `+ 添加元件` + 一句话修改）→ ③ 实体 IO 与 `DB_Host` 绑定 → ④ AF V3.0 合规体检、回放与 V19 归档，配合右侧滑出式变更审查与历史抽屉 |

## 1.5 四步引导式工程工作流

1. **① 需求与资料 (`BlueprintStepIntake`)**：输入工艺自然语言或选用工程模板，左侧进行 Stage 1 结构解析（工位、`Unit/EM`、标准 CM、可点击工程策略澄清与匹配预览）；右侧拖拽上传 `.xlsx/.xlsm/.csv/.pdf/.scl/.db` 并展示提取统计。
2. **② 逻辑蓝图 (`BlueprintWorkspace` + `BlueprintCanvas`)**：全宽两层 React Flow 蓝图（总图协作 + 站内扫描步序）、快捷 `+ 添加元件`、按需折叠的关系表/属性微调/YAML 源码，以及右侧滑出式变更审查与对话/版本抽屉。
3. **③ 实体 IO 与通信绑定 (`BlueprintStepBinding`)**：展示逻辑信号与已解析资料的一对一推荐、来源行号溯源、防捏造地址下拉约束（含显式 `allow_manual` 开关），以及上位机 `DB_Host` 通信字段勾选同步。
4. **④ 验证与生成博途 (`BlueprintStepDelivery`)**：展示 `AF V3.0 [uu][ee][t]` 与 `AF-01 ~ AF-16` 合规状态，集成循环扫描仿真回放与 TIA Portal V19 一键离线构建与校验归档。

## 2. 两层蓝图与节点交互约定（`B-01`–`B-03`、`G-01`–`G-05`）

- **项目总图**：
  - **可执行工站**（`StationNode`，如 KUKA `ST60`）：单击选中并高亮直接上下游，双击或点击「进入步序 →」进入站内扫描图；支持端口拖拽兼容预览与非法连接原地提示。
  - **外部接口 / 物理工位**（`InterfaceNode`，如 KUKA `工具休息工位 1-3`、`换电位`）与 **上位机**（`HostNode`）：无独立执行步序；单击或双击展示信号列表、`IO 待绑定` 状态及一键跳转至所属可执行工站/引用步骤的详情面板。
  - **待确认导入对象**（`ImportedNode`）：对尚未还原为可执行 YAML 规格的 TIA 对象标明只读与待确认状态。
  - **收线与布局**：多区域自动折叠且故障/阻塞告警穿透显示；同 `relation` 连线按业务关系归并收线并可点击展开；视口与坐标写入独立 `view.json`，不改变 `spec_hash` 或 `source_sha256`。
- **站内图**：展示 `guards` 常驻监视范围，分离执行流（`next`/`when`/`call`/`return`/`timeout_ms`）与数据引用（`Port.*`/`IO.*`/`Host.*`/`Param.*`），支持子流程 `SubflowNode` 折叠与回放阻塞条件溯源。

## 3. 已验证测试基线（2026-12-02）

| 套件 | 命令 | 结果 |
|---|---|---|
| Python 全量（含存量链冻结守卫 `test_greenfield_legacy_guard.py`；2026-12-05 复测） | `cd plc_project; uv run pytest -q` | **1339 passed, 2 skipped, 2 xfailed** |
| AF 核心、编译器、资料解析、NL 合成与 API 契约 | `cd plc_project; uv run pytest tests/unit/test_af_engine.py tests/unit/test_af_station_frame.py tests/unit/test_af_station_compiler.py tests/unit/test_af_station_replay.py tests/contracts/test_blueprint_projects.py tests/contracts/test_af_workspace_api.py tests/contracts/test_blueprint_docs_and_io.py tests/contracts/test_blueprint_synthesizer.py -q` | **126 passed, 1 skipped**（2026-12-05 复测） |
| TIA Openness CLI (C#) | `cd plc_project; dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal` | **107 passed**（2026-12-05 复测） |
| V19 原生构建（KUKA 工程，演示点表绑定 IO） | `cd plc_project; uv run python -m tools.build_station_v19 --workspace <绑定后的工作区> --output <目录> --name <工程名>` | **14 个阶段全部通过；首次编译 0 错误 13 警告，归档重开再编译 0 错误 1 警告**（2026-12-05，`evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`） |
| V19 原生构建（KUKA 工程，HR001 真实点表，11/21 绑定） | 同上 | **14 个阶段全部通过；首次编译 0 错误 13 警告，归档重开再编译 0 错误 1 警告**（2026-12-05，`evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`） |
| 博途打印 PDF 变量表解析（HR001 `PLC_IO.pdf`，113 点） | 第 ③ 步的资料上传路径 `blueprint_docs.parse_tia_pdf_bytes` | **与 `PLCTags.xml` 逐点一致：名称、地址、数据类型 113/113，注释去掉空白后零差异** |
| 前端类型与生产构建 | `cd plc_project/frontend; npm run build` (`tsc -b && vite build`) | **0 错误** |
| 前端 4 步工作台与组件测试 | `cd plc_project/frontend; npx vitest run --config vite.config.ts src/shell/BlueprintWorkspace.test.tsx src/shell/BlueprintSteps.test.tsx` | **12 passed** |
| Microsoft Edge 端到端实测 | `edge-devtools` MCP (`http://localhost:5173/`, `1440x900` + 移动端视口) | **Console 0 报错 · Network 0 失败 · 无横向溢出** |
