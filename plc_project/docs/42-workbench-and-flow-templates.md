# 工作台交互升级与可扩展标准流程节点库

## 工作台交互与全屏画布架构

工作台从顶部横向步骤条调整为「左侧可折叠工程目录树 + 中央主画布 / 业务区 + 右侧可隐藏单停靠栏」的三段式布局，释放第 ② 步与第 ⑤ 步纵向空间。

- **左侧工程目录树（`WorkspaceNavTree`）**：展开宽度 `224px`、收起为 `48px` 图标轨（快捷键 `Ctrl+B` / `Cmd+B`），紧凑视口默认折叠悬浮展开。树内直接列出「工程总览」「① 需求与资料」至「⑤ 调试运行」的子视图与工站节点，点击一步直达对应页面或工站视图。
- **工程总览首页（`WorkspaceOverview`）**：打开已有蓝图的项目时默认落入 5 张工程流程卡首页，实时呈现文档数、工站数、IO 绑定完成率、AF 核对结果与构建次数。
- **右侧可隐藏停靠栏（`WorkspaceRightDock` + `BlueprintChatDock`）**：支持收起为 `40px` 窄轨（快捷键 `Ctrl+\` / `Cmd+\`），单栏聚合多议题对话列表、Scope 标签、内联提案差异审查（`确认应用` / `关闭提案` / `基于新版本重算`）、流程微调 / 步骤编辑及实时监控面板。
- **全铺画布（`.bp-stage-main.is-canvas-stage`）**：第 ② 步「逻辑蓝图」和第 ⑤ 步「调试运行」下，无论是项目总图（`BlueprintCanvas`）还是进入单个工站后的工艺 / 逻辑 / 时序与连线分析视图（`DeviceAnalysis`），均去除外层留白并铺满全部可用宽高。

## 可扩展标准流程节点库（`plc_engine/af/flow_templates/`）

将工站构建方式从“每次从空白生成全部内部步序”升级为“**标准模板创建即植入确定性动作骨架 + 局部微调参数与工艺插槽**”。

### 1. 注册表与节点命名自动适配

- `FlowTemplateRegistry`（`plc_engine/af/flow_templates/base.py`）支持后续按模块化方式持续注册新工艺模板。
- 输入节点名称时，后端接口（`GET /api/v1/plc/af-workspace/flow-templates`、`POST .../flow-templates/match`、`POST .../flow-templates/preview`）与前端模态框（`FlowTemplateModal`）同步根据命名自动匹配最佳模板与硬件能力默认值：
  - 含「取料 / 抓取 / 吸料」→ 适配 `std.pick_pair`（`STD-PICK v1`）
  - 含「放料 / 落料 / 下料放」→ 适配 `std.place_pair`（`STD-PLACE v1`）
  - 含「真空 / 吸盘」→ 自动开启 `end_effector: vacuum`；含「治具 / 夹紧 / 定位」→ 开启 `has_fixture: true`；含「机器人 / 机械臂」→ 切换 `controller: robot_job`。

### 2. 核心成对取放模板（`STD-PICK v1` / `STD-PLACE v1`）

- 完整内置 `00`~`70` 步执行器（`H2S`）与工位（`S2H`）双向互锁流程：
  - `00` 待机/带料自检 → `10` 发起请求与预接近（含工位解锁） → `20` 许可应答 → `30` 占用干涉区与切入/落位 → `40` 抓取闭环 / 释放与破真空吹气 → `50` 垂直脱出与离位/防带回核验 → `60` 撤出干涉区与完成通知/授权锁紧 → `70` 握手清零。
- **配对模式**：支持「新建执行器 + 工位成对（`pair`）」「接入已有执行器实现 1 对 N 复用（`attach_hand`）」「仅建工位侧（`station_only`）」。
- 自动补全双边 `ports`、`cell.links`（7 路信号）与 `HandshakeSpec` 四阶段行为契约，并在执行器侧注册携料掉料 `guards` 常驻监视。

### 3. 硬件能力裁剪与三层微调保护

- **5 项硬件能力裁剪（消灭幽灵 IO）**：创建或微调时可勾选执行方式（`plc_direct` / `robot_job`）、末端形式（`gripper` / `vacuum`）、是否带定位治具（`has_fixture`）、物料检测方式（单光电 `single` / 有无双传感互斥 `dual`）与接触力监控（`force_guard`），未勾选硬件不产生多余设备及信号。
- **安全骨架锁定 + 三层微调（`FlowNodeTuner` + `flow_template_service.py`）**：
  - **锁定骨架**：`20 / 30 / 50 / 60 / 70` 等安全互锁核心步默认锁定，禁止通过单步编辑删除或篡改 `do / then / wait / next` 动作结构。
  - **L1 参数微调**：可直接调整各步超时、`stable_ms`、`blow_ms` 与抓取失败重试次数 `retry_limit`。
  - **L2 工艺插槽（Hook Slots）**：开放 `on_pre_pick` / `on_pre_place` 附加条件、`on_grip_fail` / `on_release_fail` 停机策略与后置工艺备注，支持通过右侧面板或自然语言提案更新。
  - **L3 逃生舱**：提供「拆解为普通步骤（`detach_flow_node`）」，确认后解除模板链接与骨架锁定以支持极端非标自由改造。
- **画布折叠与展开**：`StationNode` 展示 `STD-PICK v1` / `STD-PLACE v1` 或 `已拆解` 徽标；工站内与 `DeviceAnalysis` 默认将模板步段折叠为复合流程卡片，支持一键展开查看 `🔒 骨架` / `🔧 可微调` 步序详情。

## 验证记录

- **后端测试**（在全部 `.py` 修改完成后运行）：`tests/unit/test_flow_templates.py` 与既有蓝图回归测试（`test_blueprint_projects.py`、`test_blueprint_synthesizer.py`、`test_blueprint_intake.py`、`test_blueprint_nl_gate.py`）共 **48 项全部通过**，覆盖注册表扩展、命名自动适配、零幽灵 IO 裁剪、Pick / Place / 1 对 2 / RobotJob 全量 `Workspace.from_files` + `compile_workspace` SCL 编译、L1/L2 微调、安全骨架锁、拆解逃生舱及 NL 快速路径。
- **前端构建与单元测试**（最后一次前端修改后运行）：`npm --prefix frontend run build`（`tsc -b && vite build`）通过；`npm --prefix frontend test` **17 个测试文件 / 126 个测试全部通过**（含 `FlowTemplateModal.test.tsx`）。
- **实时浏览器验收**（重启 `gateway` 后于 `http://localhost:5173` 通过内置 `browser` subagent 完成；注：宿主 `edge-devtools` MCP 返回 `Target closed`）：验证了空白项目从 `+ 从标准流程节点库创建` 输入 `“真空上料取料位”` 自动适配 `STD-PICK v1` + `vacuum`、右侧对话栏直出提案并 `确认应用到工程版本`、站内复合节点折叠/展开与 `FlowNodeTuner` 参数微调，Console `0` 报错、网络 `0` 失败请求，`1440×900`、`1280×800`、`390×844` 均无横向溢出。
