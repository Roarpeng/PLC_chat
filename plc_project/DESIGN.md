# PLC Co-Pilot · Automation Framework V3.0 Workbench Design Spec (`DESIGN.md`)

## 1. Visual Direction & Theme Tokens
- **Style**: Industrial Drafting Precision — high-contrast technical blueprint clarity inspired by modern PLC/CAD engineering consoles. No decorative gradients or heavy shadows on resting panels.
- **Color Tokens**:
  - `--bg-canvas: #f5f6f8` (primary drafting ground)
  - `--bg-surface: #ffffff` (elevated cards, forms, tables)
  - `--bg-subtle: #f0f2f5` (table headers, secondary containers, recessed tracks)
  - `--ink-primary: #111827` (primary copy, titles)
  - `--ink-secondary: #4b5563` (labels, metadata, descriptions)
  - `--ink-muted: #6b7280` (tertiary captions, hints)
  - `--line-subtle: #e2e6ec` (1px structural hairlines & table grid)
  - `--line-strong: #cbd2dc` (input borders, card dividers)
  - `--accent-primary: #1d4ed8` (cobalt engineering ink for primary CTAs & active step indicator)
  - `--accent-hover: #1e40af` (hover/active cobalt state)
  - `--accent-soft: #eff6ff` (active pill/tab wash & selection highlight)
  - **IEC 60204 Semantic Status Badges (status only — never decorative)**:
    - Run / Valid / Bound: text `#15803d`, fill `#dcfce7`, border `#86efac`
    - Pending / Warn / Suggested: text `#b45309`, fill `#fef3c7`, border `#fcd34d`
    - Fault / Conflict / Violation: text `#b91c1c`, fill `#fee2e2`, border `#fca5a5`
- **Typography**:
  - UI Sans: `"Libre Franklin", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif`
  - Technical Mono (IO `%I/%Q`, OB `[uu][ee][t]`, SCL/YAML): `"IBM Plex Mono", "Consolas", monospace`
  - Minimum readable copy size: `13px`–`14px` body, `12px` metadata/table cells, `11px` compact badges (eliminating illegible `<10px` captions).
- **Geometry & Elevation**:
  - Sharp/crisp engineering radius: `4px` on buttons/inputs, `6px` on workspace cards, `0px`–`2px` hairline dividers.
  - Shadows reserved exclusively for floating slide-over drawers & modals (`0 12px 32px rgba(17, 24, 39, 0.14)`).

## 2. Information Architecture (Left Project Tree + Center Stage + Right Collapsible Dock)
Uses a focused TIA-inspired engineering workbench without permanent 3-column crowding:

1. **Top Header (`bp-header`)**:
   - Directory Toggle (`目录`), Back Navigation (`← 全部项目`), Project Title + AF V3.0 `[uu][ee][t]` badge, Current Hash / IO Readiness Pill, `创建验证副本`, `版本历史` (lightweight snapshot drawer for restore), and quick Dock toggle (`展开/收起对话`).
2. **Left Collapsible Project Tree (`.bp-nav-tree`, `224px` ↔ `.bp-nav-rail`, `48px`)**:
   - Replaces the horizontal top `.bp-stepper`, freeing vertical canvas height and enabling one-click jumps to stations and sub-views (`Ctrl+B` / `Cmd+B` toggles).
   - **Root (`overview`): `🏠 工程总览`** — Default landing page when opening a project that already has a saved blueprint. Displays 5 Engineering Flow Cards (`① 需求与资料` ～ `⑤ 调试运行`) with live KPIs & blockers across a full-bleed edge-to-edge 6-column fluid grid (3 cards on row 1, 2 full-width cards on row 2; collapsing cleanly to 2-col/1-col on compact screens); clicking any card navigates directly to that step and highlights the corresponding tree branch.
   - **Step 1 (`intake`): `① 需求与资料`** — Children: `工艺结构与生成`, `点表与通信资料`.
   - **Step 2 (`blueprint`): `② 逻辑蓝图`** — Children: `项目总图` + each station node (`ST00`, `ST01`, …) for direct station entry.
   - **Step 3 (`binding`): `③ 实体 IO 与通信`** — Children: `实体 IO 点位表`, `上位机 DB_Host`, `博途 DB 契约`. Right Dock auto-collapses to the Slim Rail on step enter.
   - **Step 4 (`delivery`): `④ 验证与生成博途`** — Children: `生成博途 V19`, `循环扫描仿真回放`, `设备能力`, `资源与恢复`, `工程方法核对`, `跨平台验证`, `需求与交接`. Right Dock auto-collapses to the Slim Rail on step enter.
   - **Step 5 (`runtime`): `⑤ 调试运行`** — Children: `在线总图` + each station node. Right Dock stays open with `实时监控` (`BlueprintRuntimePanel`) as primary tab and `对话` as secondary tab.
3. **Right Collapsible Dock (`bp-dock`) & Slim Rail (`bp-dock-rail`)**:
   - Desktop width `clamp(360px, 28vw, 420px)` with independent scroll inside the thread and sticky composer at bottom; toggles via button or `Ctrl+\` / `Cmd+\`.
   - Collapsed state folds to a `40px` vertical `.bp-dock-rail` showing expand control, active conversation short title, and attention badge for pending drafts / clarifications / plans.
   - Proposal Diff Review (`确认应用` / `关闭提案` / `基于新版本重算`) renders inline inside the active conversation stream instead of a modal/slide-over blocking the canvas; Version Snapshots stay in a lightweight header-triggered drawer.

## 3. Responsive Rules & Verification Gate
- **Desktop Wide (`≥ 1440px`, e.g. `1440x900`)**:
  - `.bp-workbench-shell` arranges `.bp-nav-tree` (`224px`, or `.bp-nav-rail` `48px` when collapsed), `.bp-stage-main` (`flex: 1; min-width: 0;`), and `.bp-dock` (`clamp(360px, 28vw, 420px)`) or `.bp-dock-rail` (`40px`).
  - Full-bleed canvas mode (`.bp-stage-main.is-canvas-stage`): removes outer padding/borders and fills 100% of remaining width and height (`flex: 1; width: 100%; height: 100%; min-height: 0; border: 0; border-radius: 0;`). Secondary panels (quick-add, relations, YAML source, target config) toggle on demand from the canvas topbar.
- **Desktop Compact (`1280px–1439px`, e.g. `1280x800`)**:
  - Left Project Tree defaults **collapsed** to the `48px` `.bp-nav-rail` so center canvas retains `≥ 870px` even with Right Dock open; expanding the tree overlays cleanly from the left (`position: fixed`, `box-shadow: 0 12px 32px rgba(17, 24, 39, 0.14)`) with backdrop.
- **Tablet / Narrow (`< 1280px`)**:
  - Both `.bp-nav-tree` (left) and `.bp-dock` (right) overlay from the edges (`position: fixed`, `width: min(400px, 92vw)`) with backdrop so `.bp-stage-main` retains full width.
- **Mobile (`390x844`)**:
  - `.bp-nav-rail` and `.bp-dock-rail` hide in favor of header toggles (`目录` and `展开对话`).
  - `bp-intake-grid` & `bp-overview-grid` collapse to 1 column (`1fr`).
  - Tables wrapped in `.bp-table-wrap { overflow-x: auto; max-width: 100%; }`.
  - Zero horizontal document overflow (`document.documentElement.scrollWidth <= window.innerWidth`).

## 4. Station-Level Flow-Node Template System (Step 2 & Right Dock)
Extensible catalog of station-level templates (`STD-P&P v1` atomic Pick+Place dual-flow, `STD-WORK v1` General Work Station, plus user-created custom templates) following Industrial Drafting Precision tokens (`--accent-primary`, `--bg-surface`, `--line-subtle`, `4px`/`6px` radii, IEC 60204 status badges):

1. **Step 2 Canvas Trigger (`+ 新建工位节点`) & Station Shortcut (`+ 植入取放双流程`)**:
   - Available both in Step 2 empty blueprint state and in `.bp-blueprint-topbar`; Step 1 also offers `跳过访谈，直接搭建工位 →` to jump straight into building stations.
2. **Station Template Modal (`FlowTemplateModal`)**:
   - Top **工位命名** field performs live name-based template matching & hardware capability inference (`std.pick_place_station`, `std.general_work_station`, and custom keywords).
   - 2-column desktop grid (`240px` left catalog + fluid right configuration pane, collapsing to 1 column on mobile `≤ 700px`):
     - Left: station-level template cards (`标准取放工位 STD-P&P v1` atomically mounting BOTH 00–70 Pick + 00–70 Place; `通用作业工位 STD-WORK v1`; plus custom templates with inline `+ 新增自定义模板`, `编辑`, `删除`). Standalone half-side Pick-only / Place-only templates are hidden from the creation catalog.
     - Right: creation/pairing modes, `同类实例数量 (1–8)` multi-instance generator, optional `自动接入单元调度` toggle, hardware capability toggles (zero-ghost-IO pruning), and live pruned step/IO preview.
3. **Overview Badges & IO Pills (`BlueprintCanvas`)**:
   - Overview `StationNode` cards consolidate dual Pick+Place flows into a single `标准取放 v1` badge (or `通用作业 v1`), warn `待配对执行器` when unlinked, and display a clickable `IO x/y` binding progress pill linking straight to Step 3.
   - Station step graph collapses template-owned step ranges (`flow_nodes`) into a composite node or expands them with `安全骨架` vs `可微调槽` badges.
4. **Right Dock Flow-Node Micro-Tuner (`FlowNodeTuner`)**:
   - Shown in the Right Dock `流程模板微调` tab whenever a template-managed flow node is active (with 1-click tabs to switch between Pick & Place sub-flows), plus a `存为自定义模板` button to persist tuned station configurations for reuse.

## 5. Unified Draggable Overview & Flowchart-First Engineering Hierarchy
1. **Unit Cell Overview (`view.level === "project"`, Single Unified Canvas)**:
   - Renders ONE full-bleed, freely draggable `<BlueprintCanvas />` across both Step 2 (`② 逻辑蓝图`) and Step 5 (`⑤ 调试运行`) — never split into separate route graphs or tabs.
   - Slim single-line `.bp-blueprint-topbar` uses compact breadcrumb navigation (`项目总图` / `← 返回总图 / <工位名>`), keeps high-frequency buttons directly accessible, and folds low-frequency tools (`+ 添加元件`, `关系表`, `目标配置`, `YAML 规格`) into a `更多 ▾` popover.
   - `Host 引用` dashed lines are hidden by default via an interactive `显示 Host 连线` top-right toggle to keep inter-station handshakes and ports crisp.
2. **Station / Equipment Node (`view.level === "station"`)**:
   - **Step 2 (`② 逻辑蓝图`)**: Directly opens a 100% full-bleed **Vertical Hierarchical SFC Flowchart** (`BlueprintCanvas` + `computeStationFlowLayout`) with branch filter pills (`全部流程` or individual branch isolation), human-readable Chinese actions/conditions (with raw PLC expressions in tooltips), a collapsible top `🛡 常驻安全监视 (N)` banner, semantic step badges (`入口`, `条件分流`, `异常出口`), midpoint `+` step insertion edges, and context-aware quick-suggestion chips in the Right Chat Dock.
   - **Step 5 (`⑤ 调试运行`)**: Defaults to live Flowchart highlighting and provides an on-demand `波形与等待链排查` toggle opening `DeviceAnalysis` (`逻辑 | 时序` + `WaitingPaths`) when real PLC scan traces exist.
