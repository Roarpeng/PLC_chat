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

## 2. Information Architecture (5-Step Guided Engineering Workbench)
Replaces permanent 3-column crowding with a focused single-stage workspace:

1. **Top Header (`bp-header`)**:
   - Back Navigation (`返回`), Project Title + AF V3.0 `[uu][ee][t]` badge, Current Hash / IO Readiness Pill, and Slide-Over Drawer Toggles (`变更审查`, `历史与对话`).
2. **5-Step Engineering Stepper (`bp-stepper`)**:
   - **Step 1 (`intake`): `① 需求与资料`** — Natural-language craft description + engineering preset chips + Stage 1 structural analysis (`stations`, `Unit/EM`, `CM drivers`, clickable clarification pills) + Document Dropzone (`.xlsx/.xlsm/.csv/.pdf/.scl/.db`) with parsed IO/DB/Host stats.
   - **Step 2 (`blueprint`) · ② 逻辑蓝图**. Use React Flow for the project overview and explicit wiring edits. Enter a device through `DeviceAnalysis`. Process, logic and timing views share a step selection and scan cursor. Fold unrelated branches into a searchable list. Keep transition conditions beside the active path and guards outside the diagram. Trace a waiting input to the supplying station, driver instance and IO source. Show missing samples as unknown.
   - **Step 3 (`binding`): `③ 实体 IO 与通信绑定`** — Physical IO provenance matching table (`SignalSpec` -> `%I/%Q` strictly from parsed docs unless explicit manual opt-in) + Host Communication `DB_Host` field selector + Parsed TIA DB overview.
   - **Step 4 (`delivery`): `④ 验证与生成博途`** — AF V3.0 `AF-01 ~ AF-18` compliance & OB `[uu][ee][t]` readiness card, TIA V19 native build/reopen verification (`BlueprintDeliveryPanel`), and cyclic scan replay verification (`BlueprintReplayPanel`).
   - **Step 5 (`runtime`) · ⑤ 调试运行**. Keep explicit download confirmation separate from read-only monitoring. Match the project, version, build map, expected endpoint, program identity and heartbeat before highlighting live steps. Use the same device views for verified samples. Show raw observations and the verification reason if the identity check fails.
3. **Collapsible Slide-Over Right Drawer (`bp-drawer`)**:
   - Holds Proposal Diff Review (`应用变更` / `丢弃` / `重算合并`) & Conversation/Version History without permanently shrinking the primary canvas or binding tables. Auto-opens on new draft proposal creation.

## 3. Responsive Rules & Verification Gate
- **Desktop (`1440x900`)**:
  - `bp-intake-grid`: 2-column grid (`minmax(0, 1.15fr) minmax(0, 0.85fr)`), gap `20px`.
  - `bp-canvas`: `height: min(62vh, 660px); min-height: 420px;`.
  - `bp-drawer`: fixed-right slide-over overlay (`width: 380px`) above the stage cleanly.
  - `bp-runtime-layout` (Step 5): `minmax(0, 1.35fr) minmax(380px, 0.85fr)` with a sticky canvas card; the flow cards reflow with `repeat(auto-fit, minmax(230px, 1fr))`; the layout stacks to one column below `1280px`.
- **Mobile (`390x844`)**:
  - Header & stepper wrap cleanly into touch-friendly scrollable chips (`overflow-x: auto`, no viewport spill).
  - `bp-intake-grid` collapses to 1 column (`1fr`).
  - Tables wrapped in `.bp-table-wrap { overflow-x: auto; max-width: 100%; }`.
  - Zero horizontal document overflow (`document.documentElement.scrollWidth <= window.innerWidth`).
