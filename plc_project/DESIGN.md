# openControl 工作台视觉与交互约束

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

## 2. 工程工作空间

以 [V1 产品基线](../docs/v1/PRD.md) 和 [验收清单](../docs/v1/ACCEPTANCE.md) 为准。下列为目标交互，现有界面按证据验收。

- 保留可折叠工程树、双击深入、路径返回、搜索、局部关系筛选与右侧上下文。无需先学工站编号、模板或 AF 术语。简单设备不强制显示空层级。
- 设计、仿真和只读联机共享对象、选中位置及蓝图。清晰显示项目版本、数据来源、观测时间和连接状态，离开可信联机状态时不能保留看似实时的高亮。
- 总览默认收起无关连线。任务可深入 SFC、条件、设备、信号和源码。即使任务空闲，仍需能单独查看持续功能。现场排查从操作员描述或直接选择对象开始。
- AI 变更显示依据、差异和未决项，可跳到具体对象。模板由工程师选用或审查。名称相似不构成采用某种设备或动作的依据。
- 联机观察与工程编辑权限隔离。V1 只读模式不提供在线控制入口。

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
