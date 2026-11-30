# 30 · 项目蓝图工作台（Project Blueprint Workbench）

依据仓库根目录 [`docs/af_plc_blueprint_requirements.html`](../../docs/af_plc_blueprint_requirements.html)，在工站确定性编译器（`docs/29`）基础上实现以**项目身份**为主线的多对话、可编辑两层蓝图、自然语言/手工协同编排与版本化交付闭环。

## 1. 模块落位

| 层 | 核心文件 | 职责 |
|---|---|---|
| 编译与回放内核 | `plc_engine/af/station/spec.py`, `emit.py`, `graph.py`, `replay.py`, `source_map.py`, `build.py` | `SpecError.diagnostics` 结构化报错、跨站握手不变量校验、多站 `replay_cell`、`compare_replays`、缺失条件 `"未知"` 与提供端溯源、`manifest.json` `io_binding`/`source_sha256` |
| 项目与蓝图服务 | `gateway/app/services/plc/blueprint_projects.py`, `station_review.py`, `blueprint_nl.py` | 按 `project_id` 隔离存储版本/对话/提案/回放/构建；`overview` 两层图与引用索引、`port_check`、原子 `batch` 与 `graph_diff`、3-way `rebase`、NL 调用路径消歧与多站生成 |
| 网关 API | `gateway/app/routers/station_workspace.py` | `/api/v1/plc/af-workspace/projects*` 全套端点（CRUD、TIA 导入、端口预检、对话/草稿管理、409 冲突/重算、回放对比、版本化原生构建与校验下载） |
| 前端入口与状态 | `frontend/src/App.tsx`, `ProjectLaunchScreen.tsx`, `state/stationWorkspace.ts` | 默认进入项目蓝图工作台（`?workspace=legacy` 保留旧版工作台切换）、共享类型与 `parseGatewayDetail` 诊断解析 |
| 两层画布与面板 | `frontend/src/shell/BlueprintCanvas.tsx`, `BlueprintWorkspace.tsx`, `BlueprintImportModal.tsx`, `BlueprintReplayPanel.tsx`, `BlueprintDeliveryPanel.tsx` | 总图 5 类节点（可执行工站/折叠区域/外部接口/上位机/待确认导入对象）、业务关系收线/展开、站内扫描语义与子流程折叠、端口拖拽兼容预览与原地提示、视口恢复、回放与历史归档交付 |

## 2. 两层蓝图与节点交互约定（`B-01`–`B-03`、`G-01`–`G-05`）

- **项目总图**：
  - **可执行工站**（`StationNode`，如 KUKA `ST60`）：单击选中并高亮直接上下游，双击或点击「进入步序 →」进入站内扫描图；支持端口拖拽兼容预览与非法连接原地提示。
  - **外部接口 / 物理工位**（`InterfaceNode`，如 KUKA `工具休息工位 1-3`、`换电位`）与 **上位机**（`HostNode`）：无独立执行步序；单击或双击展示信号列表、`IO 待绑定` 状态及一键跳转至所属可执行工站/引用步骤的详情面板。
  - **待确认导入对象**（`ImportedNode`）：对尚未还原为可执行 YAML 规格的 TIA 对象标明只读与待确认状态。
  - **收线与布局**：多区域自动折叠且故障/阻塞告警穿透显示；同 `relation` 连线按业务关系归并收线并可点击展开；视口与坐标写入独立 `view.json`，不改变 `spec_hash` 或 `source_sha256`。
- **站内图**：展示 `guards` 常驻监视范围，分离执行流（`next`/`when`/`call`/`return`/`timeout_ms`）与数据引用（`Port.*`/`IO.*`/`Host.*`/`Param.*`），支持子流程 `SubflowNode` 折叠与回放阻塞条件溯源。

## 3. 已验证测试基线（2026-11-30）

| 套件 | 命令 | 结果 |
|---|---|---|
| 后端契约、编译器、回放与守卫 | `cd plc_project; uv run pytest tests/contracts/test_blueprint_projects.py tests/contracts/test_af_workspace_api.py tests/unit/test_af_station_compiler.py tests/unit/test_af_station_replay.py tests/unit/test_greenfield_legacy_guard.py tests/unit/test_project_store.py -q` | **100 passed** |
| 前端类型与生产构建 | `cd plc_project/frontend; npm run build` (`tsc -b && vite build`) | **0 错误** |
| 前端单元测试（Node + React） | `cd plc_project/frontend; npx vitest run` & `npx vitest run --config vite.config.ts src/shell/BlueprintWorkspace.test.tsx` | **285 passed** + **9 passed** |
