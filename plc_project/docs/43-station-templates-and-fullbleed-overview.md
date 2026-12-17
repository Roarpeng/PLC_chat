# 统一可拖拽总图、工位级标准模板与全铺工程总览

本次迭代围绕“贴合实际工位物理规律 + 全铺直觉化操作”完成了工程总览、逻辑蓝图总图、站内垂直 SFC 流程图与模板体系升级。

## 1. 全铺工程总览与统一可拖拽项目总图

- **全铺工程总览首页（`WorkspaceOverview` + `.bp-overview`）**：移除 `max-width: 1280px` 限制，采用 `repeat(6, minmax(0, 1fr))` 弹性网格（上排 ①②③ 各占 2 列、下排 ④⑤ 各占 3 列），在 `1440×900` 与 `3350px` 超宽屏下均完整铺满中间工作区，消除卡片右侧空洞与宽屏留白。
- **单一可拖拽「项目总图」（`BlueprintWorkspace` + `BlueprintCanvas`）**：第 ② 步「逻辑蓝图」与第 ⑤ 步「调试运行」下移除 `[作业流转 | 系统连线]` 分页切换与路线拆分，项目总图统一采用单一全铺可拖拽 `<BlueprintCanvas />`，拖动工站卡片可实时移动并持久化保存坐标。
- **顶栏减负与视觉降噪**：移除与左侧目录树重复的顶部工位按钮条，精简为层级面包屑与高优先级操作按钮，将 `+ 添加元件`、`关系表`、`目标配置`、`YAML 规格` 折叠进 `更多 ▾` 菜单；总图默认隐藏 `Host 引用` 虚线并通过右上角 `显示 Host 连线` 按需切换。
- **总览卡片信息增强**：卡片自动将成对 `std.pick_pair` + `std.place_pair` 合并显示为 `标准取放 v1`，缺失远端执行器时标出 `待配对执行器`，并展示可点击跳转第 ③ 步的 `IO x/y` 绑定进度胶囊。

## 2. 工位级标准模板库与自定义模板 CRUD

物理取放工位不能孤立存在“只取不放”或“只放不取”的半边流程。本次将外部创建入口收敛为完整工位级模板：

- **隐藏内部半边子流程**：`std.pick_pair` 与 `std.place_pair` 在 `FlowTemplateRegistry` 标记 `catalog_visible = False`，不再出现在新建列表，但保留 `GET /flow-templates?include_subflows=true` 与 `FlowNodeTuner` 调优兼容性；并修复同一工站裁剪硬件（如关闭 `Fixture`）时取/放双分支同步重建与信号清理一致性问题。
- **`std.pick_place_station`（`STD-P&P v1`，标准取放工位）**：建站或挂载已有工位时成套植入 `00–70` 取料 + 放料双流程，支持配对新建执行器（`pair`）、接入已有执行器（`attach_hand`）、挂载已有工位（`attach_existing`）、`1–8` 同类多实例生成与可选自动接入调度站（`wire_to_scheduler`）。
- **`std.general_work_station`（`STD-WORK v1`，通用作业工位）**：面向拧紧、焊接、视觉检测、压装、装配的 `00–40 + 999` 标准骨架，支持按定位气缸（`has_fixture`）、物料传感（`has_part_sensor`）、合格结果信号（`has_result_ok`）、故障夹具策略（`hold` / `release`）裁剪与重编。
- **自定义模板增改删与工站沉淀**：
  - 后端（`flow_template_service.py`、`station_workspace.py`）：提供 `GET/POST/PUT/DELETE /api/v1/plc/af-workspace/flow-templates/custom` 与 `POST /projects/{pid}/stations/{sid}/save-as-template`，持久化于工作目录下的 `custom_flow_templates.json`。
  - 前端（`FlowTemplateModal.tsx`、`FlowNodeTuner.tsx`）：弹窗支持 `+ 新增自定义模板`、编辑、两步确认删除与关键词自动优先匹配；微调面板支持双流程 Tab 切换及一键「存为自定义模板」。

## 3. 工站可读垂直 SFC 流程图与智能入口

- **垂直 SFC 流程图（`BlueprintCanvas` + `cellWorkflowModel.ts`）**：进站默认全铺展示垂直分层步序流程图，动作（`do` / `then`）、等待（`wait`）、分支（`when`）及左上角可折叠「常驻安全监视（Guards）」均默认以中文可读标签呈现（悬停显示原始变量表达式），保留分支筛选条与连线 `+` 插步交互。
- **上下文快捷话术与第 ① 步直达入口**：`BlueprintChatDock` 按总图 / 取放工站 / 通用工站 / 选中步骤上下文动态更新建议提示；第 ① 步新增「跳过访谈，直接搭建工位 →」直达工位模板弹窗。

## 4. 验证记录

- **后端自动化测试**（最后一次 `.py` 修改后运行）：
  `.\.venv\Scripts\python.exe -m pytest tests/unit/test_flow_templates.py tests/unit/test_blueprint_nl_gate.py tests/contracts/test_blueprint_projects.py -q`
  结果：**31 passed**（退出码 `0`）。
- **前端构建与单元测试**（最后一次代码与样式修改后运行）：
  - `npm --prefix frontend run build`（`tsc -b && vite build`）：**237 modules transformed，退出码 `0`**。
  - `npm --prefix frontend test`（最后一次 `.ts`/`.tsx` 修改后运行）：**19 个测试文件、139 条用例全部通过**。
- **Microsoft Edge DevTools 实时验收**（`http://localhost:5173/`，项目 `1st`）：
  - 验证总图单画布节点拖拽移动与「整齐排布」复位、`IO 0/4` 胶囊、默认隐藏 Host 连线、新建工位弹窗双工位模板展示与自定义模板入口、`ST01` 垂直 SFC 流程图、`89` 条网络请求全部 `200/304`。
  - 验证「工程总览」在 `1440×900` 与 `3350px` 宽屏下满屏无留白、`scrollWidth === innerWidth`、控制台 `0` 报错。
