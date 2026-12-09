# 30 · 项目蓝图工作台（Project Blueprint Workbench）

依据仓库根目录 [`docs/af_plc_blueprint_requirements.html`](../../docs/af_plc_blueprint_requirements.html)，在工站确定性编译器（`docs/29`）基础上实现以**项目身份**为主线的多对话、可编辑两层蓝图、自然语言/手工协同编排与版本化交付闭环。

## 1. 模块落位

| 层 | 核心文件 | 职责 |
|---|---|---|
| 编译与回放内核 | `plc_engine/af/station/{spec,scope,numbering,frame,emit,graph,replay,source_map,build,lint}.py` | AF V3.0 `[uu][ee][t]` 编号、PackML 17 态与 3 模式、6 类通用 CM 驱动、`IoMapping` + `PLC_IO.xml` + `block-groups.json`、`AF-01 ~ AF-16` 合规门禁、多站回放与诊断定位 |
| 项目与蓝图服务 | `gateway/app/services/plc/blueprint_projects.py`, `station_review.py`, `blueprint_nl.py`, `blueprint_docs.py`, `blueprint_io_binder.py`, `blueprint_synthesizer.py` | 多格式工程资料（Excel IO / 博途 PDF / 上位机通信表 / DB 源）解析与溯源；两阶段 NL-to-Blueprint 合成（`/blueprint/analyze`、`/blueprint/generate`、3 轮自愈 + 确定性回退）；1 对 1 物理 IO 绑定与防捏造校验；多对话 3-way `rebase` |
| 网关 API | `gateway/app/routers/station_workspace.py` | `/api/v1/plc/af-workspace/projects*` 全套端点（含 `/documents*`、`/io-bindings*`、`/host-comm/apply`、`/blueprint/analyze`、`/blueprint/generate`、回放对比与 V19 原生交付） |
| 设计规范与前端入口 | `DESIGN.md`, `frontend/src/App.tsx`, `frontend/src/state/stationWorkspace.ts` | 工业制图设计系统 Token、响应式断点与 P2/P3 全套类型安全 API 客户端 |
| 5 步引导式工作台 | `frontend/src/shell/BlueprintWorkspace.tsx`, `BlueprintStepIntake.tsx`, `BlueprintStepBinding.tsx`, `BlueprintStepDelivery.tsx`, `BlueprintRuntimePanel.tsx`, `BlueprintCanvas.tsx`, `BlueprintStepEditor.tsx`（表单与模型互转的纯函数在同目录 `stepEditor.ts`）, `BlueprintImportModal.tsx`, `BlueprintReplayPanel.tsx`, `BlueprintDeliveryPanel.tsx` | ① 需求与资料 → ② 逻辑蓝图（全宽画布 + `+ 添加元件` + 选中步骤的步骤编辑器 + 一句话修改）→ ③ 实体 IO 与 `DB_Host` 绑定（IO 表解析完即自动绑定）→ ④ AF V3.0 合规体检、回放与 V19 归档 → ⑤ 调试运行（PLCSIM 仿真、下载、OPC UA 只读监控、蓝图亮灯），配合右侧滑出式变更审查与历史抽屉 |

## 1.5 五步引导式工程工作流

1. **① 需求与资料 (`BlueprintStepIntake`)**：输入工艺自然语言或选用工程模板，左侧进行 Stage 1 结构解析（工位、`Unit/EM`、标准 CM、可点击工程策略澄清与匹配预览）；右侧拖拽上传 `.xlsx/.xlsm/.csv/.pdf/.scl/.db` 并展示提取统计。传 IO 表时解析完就自动绑定一轮，提示里写明绑了几个、还剩几个。
2. **② 逻辑蓝图 (`BlueprintWorkspace` + `BlueprintCanvas` + `BlueprintStepEditor`)**：全宽两层 React Flow 蓝图（总图协作 + 站内扫描步序）、快捷 `+ 添加元件`；在工站里点一步，画布右侧出现步骤编辑器（等待 / 超时 / 周期检查 / 进入离开动作 / 跳转，以及上移下移、插入、删除，见下文）；按需展开的关系表 / YAML 源码，以及右侧滑出式变更审查与对话/版本抽屉。
3. **③ 实体 IO 与通信绑定 (`BlueprintStepBinding`)**：拿得准的点位已经自动绑好，每条标出依据（符号名匹配还是 AI 语义）；拿不准的留作「推荐待确认」，由人定；手工改绑时下拉里没绑过的点位在前、已绑给别的信号的在底部。另有来源行号溯源、防捏造地址约束（含显式 `allow_manual` 开关），以及上位机 `DB_Host` 通信字段勾选同步。
4. **④ 验证与生成博途 (`BlueprintStepDelivery`)**：展示 `AF V3.0 [uu][ee][t]` 与 `AF-01 ~ AF-16` 合规状态，集成循环扫描仿真回放与 TIA Portal V19 一键离线构建与校验归档。
5. **⑤ 调试运行 (`BlueprintRuntimePanel` + 画布实时态)**：把第 ④ 步的构建下载到 PLCSIM 仿真实例或真机，经 OPC UA 只读监控变量，左侧同一张蓝图实时点亮当前步、标出故障与阻塞（见 §1.6）。

**单一入口（2026-12-07）**：产品只保留这一条线——自然语言对话 → 生成工业控制器工程。页头的「← 返回」「旧版工具」已去掉，`?workspace=legacy` / `?workspace=station` 切换随之删除；旧版数字孪生画布工作台、旧版 Greenfield 通道和旧版工站编译页的前端代码整体移除，`frontend/src` 的文件数从 132 降到 28（源码 22 个），`index.css` 只留设计令牌与基础样式，`mermaid` / `elkjs` / `react-markdown` / `@fontsource/albert-sans` 四个依赖一并卸载。冻结基线 `tests/fixtures/greenfield/legacy_baseline.json` 去掉了已删的三个前端文件（`smartRoute.ts`、`WorkspacePanel.tsx`、`ChatDock.tsx`），其余条目不动。**后端里只有旧界面在用的接口还在**：`routers/plc.py` 的 76 个路由（工作台只用其中的 `POST /canvas/projects`）、`routers/greenfield.py` 的 24 个路由、`routers/station_workspace.py` 里单目录工作区的 11 个路由，以及它们背后的服务，需要单独一轮清理。

**进入工站与步序图的打开方式（2026-12-07）**：用户反馈「进不了站内节点」。复现出三个原因，都已修：① 保存下来的视口按原样恢复，窗口变矮或节点变高之后工站节点被顶出画布顶边，标题和「进入步序」一起被裁掉（点到的其实是画布上方的「+ 添加元件」输入框）；② 进入工站后整张步序图「整体适配」，ST60 的 41 个步节点被缩到 20%，看不清也点不中；③ 画布上的滚轮默认是缩放，滚动页面会把图缩成一团。现在的行为：恢复保存的视口时只要工站节点露不全就整体适配；工站步序图最低按 80% 打开并对齐到入口步（定位到某一步时居中到那一步），已保存的低于 60% 的缩放不再沿用；滚轮在工站里上下浏览、在总图上交给页面滚动，缩放走 Ctrl/⌘ + 滚轮和左下角的按钮；工具栏新增「适配视图」，选中工站后出现「进入工站 →」，工站节点的标题栏整条可单击进入。视口修正一律即时生效，并按节点范围自己计算（`getViewportForBounds`），不走库的 `fitView()`：它要等内部的测量队列，队列在节点量完之前被消费时会按残缺范围适配（直接顶到最大缩放）；动画过渡在动画帧被节流时也不会推进。单测见 `BlueprintWorkspace.test.tsx`（`enterableStation`、`stationBoxesInside`、`readableViewport`）。

**站内步骤编辑与 IO 自动绑定（2026-12-07）**：用户接着提了两件事——站内的运行逻辑怎么改，以及 IO 列表文档要能自动解析并自动做 AI 绑定、人工修改时优选没绑过的 IO（绑过的放底部）。

- **步骤编辑器（`BlueprintStepEditor.tsx`；表单与步序模型互转、算改动、规划挪动的纯函数在 `stepEditor.ts`）**：在工站里点一步，画布右侧出现编辑器，画布相应收窄，被选中的步骤即时居中；窗口窄于 980px 时编辑器落到画布下面，工具栏可以收起。表单分几块：名称；等待（等条件 + 连续确认时间 / 等一段时间 / 不等待）；超时处理（超时时间与报警必须成对）；跳转与调用（下一步、子流程、序列的返回步骤、`tool_on`、`no_guard`）；周期检查 `when`；进入动作 `do` 与离开动作 `then`（置位 / 调用 / 条件三种行，条件行下面可以挂子动作）。点「生成改动草案」仍走原来的 草案 → 审查抽屉看差异 → 应用，应用的是经过 AF V3.0 校验的版本。提交的只有真正改动的字段；清掉的项发 `null`，网关把那一行从源码里摘掉，不往源码里写默认值。规则上肯定过不了的搭配（调用步带等待 / 超时 / 周期检查、返回步骤又接了下一步、没有等待却设超时、超时缺报警等）直接在表单下面提示，不生成草案。表单里显示的如果是还没应用的草案，会说明新草案以已应用的版本为基础。
- **增删步与调顺序**：「在后面插入一步」取前一步和它的下一步之间的空号，挤不进去就往后找，并避开别的子流程的步号段（画布按步号归组子流程）；前一步改指向新步骤，新步骤接原来那一步，应用后自动选中它接着编辑。「删除这一步」把指向它的顺序出口接到它的下一步，初始 / 故障 / 子流程入口步骤不能删。「上移 / 下移」和相邻一步交换位置，涉及的 2–3 个顺序出口用 `set_step_exits` 一次改完（逐个改会经过「有步骤走不到」的中间状态而被校验拦下）。有 `goto` 或子流程返回直接指向这一段、这一步是汇合点、再往前是入口步骤时，按钮置灰并在悬停提示里说明原因，让人改用「下一步」逐个调整。
- **源码只动被改的地方（`gateway/app/services/plc/station_review.py`）**：改步、插入、删除都按文本位置改写，不整体重排 YAML，KUKA `ST60.yaml` 的 36 行注释一行不丢。`do` / `then` / `when` 列表按条目比较，只重写变掉的那一段，其余条目和它们之间的注释原样保留；新加的字段紧跟在这一步最后一个字段后面，新插入的步骤紧跟在前一步后面。被改写的值沿用源文件的行内写法（`{ if: "NOT Robot.CanAccept", alarm: { component: 机器人本体, … } }`），写不准的退回 JSON，而且重新解析必须等于原值。已知边界：整栏清空时这一栏内部的注释随之去掉；写成多行块式的条目被改写时，紧跟它的那一行注释会丢（KUKA 示例的列表条目都是行内写法，不受影响）；报警的 `reaction` 只原样带着，不在表单里改。
- **IO 自动绑定（`blueprint_projects.auto_bind_io_to_project`）**：IO 表上传解析完就自动绑定一轮；蓝图生成时先按规则绑一轮，再让 AI 语义补一轮；第 ③ 步的「自动绑定剩余信号」和 `POST /projects/{id}/io-bindings/auto` 可以随时再跑。只绑拿得准的：规则里符号名对得上的高置信匹配，以及 AI 语义推荐；一律一对一、方向和数据类型兼容，已经绑过的不动。只是关键词沾边的、一对多对不上的不自动绑，留在第 ③ 步标「推荐待确认」。生成时的那一轮规则绑定原先连 30% 的关键词匹配都会直接写进去，现在和上传用的是同一把尺子。每条自动绑定的依据记在项目 `meta.json` 的 `io_auto_binding` 里，绑定页据此标「已绑定 · 规则匹配」或「已绑定 · AI 语义」，并显示原因和分数；人工改绑后这个标记自动去掉。手工选地址的下拉分两组：没绑过的点位在前，已绑给别的信号的在底部并注明绑给了谁；本信号自己当前的地址仍算在前一组，免得一打开下拉就跳走。
- **验证方式与范围**：在运行中的服务上用一个一次性项目走完了全流程（事后删除，用户自己的工程没有被改动）：改第 31 步的等待条件并加连续确认 → 应用，源码只变了 2 行；改第 11 步第 4 条周期检查的报警附加信息 → 只有那一行变化，夹在处理器之间的两行注释还在；在 31 后插入 33 → 应用后自动选中 33；51 下移（50 → 52 → 51 → 53）；删除 33 并接回 31 → 32；通过第 ① 步的上传入口传一份 5 点的 IO 表 → 提示「已自动绑定 3 个（符号名匹配 2 个、AI 语义 1 个），还剩 18 个待绑定」，第 ③ 步的标签、依据和下拉顺序如上。内嵌浏览器的测试页不重绘，以上是用页面内的合成事件驱动、读 DOM 和接口返回核对的；**真实鼠标点击没有验证**，需要在自己的浏览器里过一遍。

**物理工位节点直达控制它的步骤（2026-12-07）**：用户问为什么只有 ST60 能进去编辑、工具工位不能。原因是 KUKA 单元里 `工具休息工位 1-3`、`换电位`、`机器臂末端` 是 `cell.yaml` 工位表里的物理位置，只挂信号，没有自己的工站文件；它们的动作都在 ST60 的步骤里（`Dock[DockNo]` 的打开 / 在位确认 / 关闭在 200、205、206、220、222、225）。节点提示原来写「双击定位关联工站」，实际只是选中这个接口并提示去第 ③ 步。现在 `interfaceLogicSteps`（`BlueprintCanvas.tsx`）按信号表和引用表算出控制这个位置的步骤：位置名下的信号被步骤直接用到，或接在这些信号上的设备（如 `Dock[1..3]`）被步骤用到；只出现在常驻监视里的不算。节点上直接写「由 ST60 的步骤 200、205、206、220、222、225 控制」；单击聚焦，并在画布下方列出每一步，点一步即进入编辑器；双击进到控制它的第一步。没有步骤用到的位置照旧只提示去绑 IO。验证：在一次性项目（事后删除，用户工程未改动）的页面里核对了节点文字、单击后的面板、点列表里的第 205 步进入编辑器；双击的处理函数有单测，页面上的真实双击未实测。这是在现有结构里的导航补丁——要让物理工位真正有自己的步序，得把它们建成独立工站（同属一个 Unit 的多个 EM），属于结构改动，尚未做。

**调度节点 + 物理工位（工位类型与实例，2026-12-07）**：用户接着提出三条——每个物理工位有自己的步序；process 节点只负责调度，不直接操作设备；驱动是公用的，每台设备有自己的编号，报警要能定位到哪台、哪个工位、哪一步。按讨论后确认的口径做成了通用能力（写法见 `docs/29` §4.1）：**能自己走完动作和反馈的物理工位才有步序；同一类工位写一份步序，实例用编号区分；调度节点只做调度，做成编译门禁；报警的工位号由编译器按实例填**。用户明确要求工具支持这个结构，不要拿 KUKA 示例项目去改，所以 `af-workspace/` 没有动。

- **第 ① 步**：工艺模板多了一个「调度节点 + 物理工位（同型工位多实例）」。分析预览里标出调度节点、每个工位类型的实例（`ST01 装配工位 1` …）和服务（夹紧气缸夹紧 / 松开、在位检测等待），以及调度节点按什么顺序调用它们。描述是流水线写法时，分析结果里多一项「用哪种结构」让人选。
- **第 ② 步**：总图节点上标明身份——`ST00 · 调度节点`、`ST02 · 实例 2/4 · 类型 T01`；顶部的工站标签写成「ST00 · 单元调度（调度）」「ST02 · 装配工位 2（实例 2/4）」。调度节点的端口多（每台实例的每个服务一对），一组超过 6 个就折叠，写「还有 N 个端口，展开看」，连线仍然全部保留。
- **步骤编辑器**：在实例里写明「这份步序属于工位类型「装配工位」，由 ST01、ST02、ST03、ST04 共用：在这里改一步，全部实例跟着变」；在调度节点里写明「只写对物理工位的请求、等它们的回执（端口），不直接操作设备」。改动预览里同类型的实例都算被触及。
- **`+ 添加元件`**：加到实例上就是加到类型上，每台实例各接一套自己的信号。给调度节点加气缸、电机这类带物理输出的设备会被拒（HTTP 422，`process_owns_device`），提示加到对应的物理工位。
- **验证方式与范围**：在运行中的服务上用一个一次性项目走完（事后删除）：同一句描述分别用规则解析和真实模型分析，结构一致（调度节点 ST00 + 工位类型「装配工位」4 个实例）；真实模型生成一次通过；编译后的报警表里工位 1–4 的报警由同一份步序自动带出各自的工位号，上位机状态里有调度节点的当前步和每台实例的当前步；在 ST02 上改第 10 步的超时，4 个实例一起变；页面里核对了节点标识、端口折叠和两种编辑提示（合成事件驱动，读 DOM）。**没有验证的**：真实鼠标点击；`af-workspace/` 的存量工程没有按这个结构重写（KUKA 单元仍是 ST60 一个工站的写法）。

**删除项目的保护（2026-12-07）**：最近项目里的「删除」原来点一下就直接删，没有确认，网关那边也是直接抹掉目录。排查时发现工作目录里少了一个此前一直在用的项目（`prj-bc215a8cc724`，「KUKA 工具单元」，版本 `fabec37bf383`）。查到的事实：它最后一次被确认存在是 12-07 16:28:15（项目列表接口的返回），21:23 发现列表里没有它、磁盘上的项目目录也不在；这段时间里没有页面自动化的调用，命令日志和安全钩子的记录里没有任何删除命令，17:00 到 20:01（机器重启）之间没有任何操作；用户目录、仓库和工具结果存档里都没有它的内容副本；覆盖那段时间的会话日志在超过 64 MB 时被重置了。所以**它是怎么没的没有查清**：16:40 用户说过要新建项目来测试，不排除是当时在页面上手动删的。补这层保护的那一轮操作里，删掉的只有自己建的一次性项目。能确定的只有一点：在这次修改之前，一次误点就足以让一个项目无法恢复。现在两处都补上：页面上第一次点变成「再点一次确认删除」，再点才真删；网关删除时把项目和它的对话挪进工作目录下的 `trash/`（列表里看不到，不自动清理），`POST /projects/{id}/restore` 可以找回。项目文件被占用删不掉时返回 409，不会留下删掉一半的状态。在一次性项目上实测：页面上两步删除 → 项目和 5 个对话进回收站 → 恢复接口原样找回（版本号、文件一致）→ 重复恢复返回 `restored: false`。

## 1.6 调试运行：仿真 → 下载 → OPC UA 只读监控 → 蓝图亮灯

产品定位是「AI 时代的 PLC IDE，后端是 Openness」：蓝图确认无误后一键生成工程，再在同一个工具里跑起来看逻辑状态。这一步对应开发计划里的 M4（OPC UA 诊断 + 阻断码反查 + 亮灯，`docs/af_plc_v3_0_dev_plan.md`）与 N2（仿真运行，`docs/af_plc_v3_0_next_steps.md`）。

| 层 | 核心文件 | 职责 |
|---|---|---|
| 生成器 | `plc_engine/af/station/monitor_map.py`（`emit.compile_workspace().monitor_map`） | 蓝图元素 ↔ 运行时变量的确定性对应表：每步的等待条件（AST）、动作/命令输出、Unit 模式/状态、首出故障。所有生成的 DB 默认对 OPC UA 开放，不改 PLC 代码；不进 `files`，存量链输出逐字节不变 |
| 桥接（C#） | `industrial/tia_openness_cli/src/TiaOpenness.Server/{PlcSimRuntime,OnlineService,SessionServer,OfflineProjectBuild}.cs` | PLCSIM Advanced 实例的启动/RUN/STOP/关机、环境自检（Softbus 无 OPC UA、虚拟交换机多网卡绑定）；新实例放进 PLCSIM 虚拟网卡子网；「编译块时支持仿真」检查；CPU 地址、OPC UA 服务器开关、硬件编译；Openness 下载（`DownloadProvider`，回调答案预置），失败时直接连实例给出连接诊断 |
| 网关 | `gateway/app/services/plc/{runtime_debug,opcua_monitor,runtime_expressions}.py`, `gateway/app/routers/runtime_debug.py` | `/api/v1/plc/af-runtime/*`：按需拉起常驻桥接；唯一的 OPC UA 会话（`asyncua`，订阅优先、轮询兜底、断线重连，只读）；每秒快照把实时值代入条件求值，算出当前步、阻塞变量、故障 |
| 前端 | `frontend/src/state/{runtimeDebug,useRuntimeDebug}.ts`, `frontend/src/shell/BlueprintRuntimePanel.tsx`, `BlueprintCanvas.tsx` | 仿真器/下载/连接三段式面板、变量监视表（按类别与文本过滤）、工站状态卡片；快照翻成与回放同形的 `scan`，画布共用一套渲染：当前步高亮、`⏸ 阻塞等待`/`⚠ 故障` 告警、「追查」跳到提供者 |

**两条硬约束**

- **下载只能由人触发。** 网关 `download()` 没有 `confirm=true` 直接拒绝（HTTP 409 `confirm_required`）；界面上「下载到 PLC…」只弹出确认框，写出目标（仿真实例名或真机 IP），点「确认下载」才发请求。AI 侧没有调用入口。
- **监控只读。** 网关、桥接、前端都没有写变量/强制变量的接口（单测断言路由表与前端模块导出里没有 `write`/`force`）。唯一的「操作」是仿真实例的 RUN / STOP / 关机。序列要往前走，需要在 TIA 在线监控表或 PLCSIM 序列里给入信号；IDE 内是否提供 HMI 命令面板（写 `HmiControlInterface`）是待定产品决策，那会是第一个写入口。

**工程锁与常驻会话。** 调试闭环没有一次性 CLI 替代（仿真实例随注册它的进程退出而消失），所以它按需把 `TiaOpenness.Server serve` 拉成网关的子进程，不看 `RESEARCHOS_TIA_SESSION=0`；但每次用完就 `/close` 工程，不把 `.ap19` 锁留给后续一次性 CLI（这正是默认关闭常驻会话的原因）。关工程不保存，所以下载期间的临时改动（仿真地址、OPC UA 开关）不会写回用户工程。整体关闭用 `RESEARCHOS_TIA_RUNTIME=0`。

**诊断反查。** `GET /af-runtime/projects/{id}/map` 同时带 `sourceMap`（`plc_engine/af/station/source_map.py`：每个生成的 SCL 行 ↔ 蓝图步骤/字段）。工站卡片里「查看生成代码」按字段（等待条件、进入时执行、每扫描执行、超时处理……）翻到步序块的对应行；首出故障的元件/问题编号经映射表翻译成名字。

**不碰冻结的存量链。** `FastWriteback.cs` 在 `tests/fixtures/greenfield/legacy_baseline.json` 的 sha256 基线里，改一个字 `test_frozen_legacy_files_have_zero_diff` 就红。改 CPU 地址和 OPC UA 开关需要它的独占访问租约（Portal 的 UI 冻结），所以 `OnlineService` 经反射调用它的私有 `TryAcquireExclusiveAccess` / `ReleaseExclusiveAccess`，而不是改可见性或另写一份；`OnlineServiceTests` 钉住这两个方法的形状，冻结文件日后变了先在单测红。

**环境前提与当前状态（2026-12-05 首测，2026-12-06 复测，如实记录）**

- Softbus 模式（PLCSIM 默认）不提供 OPC UA 服务器，连本机都没有；运行监控必须用 TCP/IP 模式。网关默认用 **TCP/IP 单适配器的 `<Local>` 绑定**：实例只挂在本机的虚拟交换机上，TIA 在 `Siemens PLCSIM Virtual Ethernet Adapter` 这个 PC 接口上能搜到它（2026-12-05 实测：默认路径启动的实例，扫描返回一台 `S7-1500 (PLCSIM)`），上电和绑定重置都不需要管理员。能搜到不等于能下载，下载见下面的复测记录。
- 多适配器模式下下载一定失败：实例被映射到 `vEthernet (Default Switch)`，这块网卡不在 TIA 的 PC 接口列表里，TIA 的四个接口都搜不到实例，于是报 `Connect to module failed`。本机不要用多适配器：实例映射到「默认开关」时 TIA 搜不到，绑定被重置后上电还会报 `-50`，重新绑定网卡需要管理员（`-59 AccessDenied`）。切到单适配器之后实例能搜到，但下载仍然失败，原因见下。
- 开机后（本机：VMware 虚拟机内嵌 Hyper-V，「默认开关」每次开机重建）单适配器上电会报 `-50 VirtualSwitchMisconfigured`，系统事件日志里同时有 `plcsimlwf` 的 “A communication adapter is already attached”。把绑定重置为 `<Local>` 后恢复：启动实例时桥接会自动重置并重试一次（结果里的 `bindingReset` 字段），不需要管理员；手动等价命令是 `"…\plc_project\industrial\tia_openness_cli\src\TiaOpenness.Server\bin\Release\net481\TiaOpenness.Server.exe" plcsim-repair`（面板「环境提示」里给的就是这一行，可以整行粘贴；不带 `--adapter` 时不需要管理员，绑定到指定网卡才需要）。两个已知边界：绑定调用只在 TCP/IP 模式下存在，Softbus 下返回 `-19 NotSupported`；TIA 的 PC 接口列表取决于当时的网络模式，Softbus 下只有 `PLCSIM`，TCP/IP 下才有 PLCSIM 虚拟网卡和物理网卡。
- 已实测：网关按需拉起桥接、环境自检、启动/关机仿真实例、监视表加载（KUKA 工程 211 个变量、41 个步骤的源映射）、下载确认框、连接失败的可读提示；按默认路径启动的实例能被 TIA 搜到；`plcsim-repair` 不提权也能把绑定重置为 `<Local>`。**未实测**：真实下载成功、OPC UA 读到值、画布实时亮灯；开机后自动重置绑定并重试这一步要到下次开机才会触发；TIA 侧的节点 id 数组写法、证书信任提示也待这一步之后验证。

**步骤④⑤复测（2026-12-06）**

- **步骤④通过。** KUKA 工具单元工程在工作台里做原生构建（作业 `fe4a1516baea`，IO 绑定留空）：14 个阶段全部通过，首次编译 0 错误 12 警告，分组后编译 0 错误 0 警告，重开后 42 个程序块齐全，OB 编号符合 `[uu][ee][t]`，归档 SHA-256 `e9fa1092261da5a6062307043d15fecb83cb80a3062ccdcf3dd6a6cdf9f59900`；回执里 `io_binding` 是 `pending`、`runtime` 是 `not_executed`。
- **步骤⑤的下载仍然失败**（用户授权对仿真实例触发，TIA 报 `Connect to module failed`）。逐项排查后是三层问题，前两层已经修掉：

  1. **工程没开「编译块时支持仿真」。** S7-PLCSIM Advanced 手册 3.6 / 6.1.3 把它列为下载到仿真实例的前提，Openness 新建的工程默认是关的（实测 `ProjectBase.IsSimulationDuringBlockCompilationEnabled = False`）。离线构建现在在 `create` 之后立刻打开它（新增 `simulationSupport` 阶段，工程从 14 个阶段变成 15 个）；下载路由在下载前也会打开，有变化时先重编软件。工程关闭时不保存，所以不会写回用户的工程——上面那份归档里这个选项仍是关的，要拿到开着它的归档需要重新做一次步骤④。
  2. **实例没有地址。** 没下载过工程的实例在 TCP/IP 模式下是 `0.0.0.0`，TIA 里只能按 MAC 选中它，而 Openness 的 `Download` 只接受 IP（MAC 文本被拒）。手册 5.2.1 要求 PLCSIM 虚拟网卡和实例地址在同一子网；本机这块网卡是 APIPA `169.254.0.43/16`，工程里的 CPU 地址 `192.168.0.1/24` 用不上。启动实例时桥接现在把新实例放进虚拟网卡的子网（`SetIPSuite`，结果里多一句 `addressAssignment`；实测 `169.254.0.200/255.255.0.0`），单适配器模式下 `mappedAdapter` 改指虚拟网卡，网关从状态里取这个地址，下载时临时写进工程 CPU、下载完恢复。上一个网关进程被强制结束时留下的同名实例，现在会被断电注销后重新注册。
  3. **仿真器在建立连接途中复位连接。** 前两条都满足之后仍然失败。从本机绑定 PLCSIM 虚拟网卡直接连实例：TCP 连得上，ISO 连接请求被确认（COTP CC），但到 S7 通信协商或读模块识别信息（SZL）时连接被模拟 CPU 复位，断点随实例状态前后移动。换一个只有 CPU 的最小对照工程、Softbus 和 TCP/IP 两种模式、通用型号和指定型号实例（占用 2.4 GB，复测时还有 6 GB 可用提交）结果都一样，所以不是 IP 子网、工程编译结果或内存的问题。**这一层在本工具里修不了**，是 S7-PLCSIM Advanced 一侧的问题。

- **诊断入口。** 下载失败的响应多一个 `connection` 对象（断在 `unreachable` / `iso_*` / `s7_*` / `identification_*` 哪一步，`message` 是对应的结论），面板在 TIA 的报错后面直接显示这句结论：连不到实例提示手册 5.2.1 的子网规则，仿真器侧复位给出下面三条。
- **要在本机继续排查的，按成本排序，都还没做：** (1) 手册 4.1.2 指出监控进程和通信行为的杀毒软件 / ATP 会显著影响 PLCSIM 的运行时和通信，要求把 `C:\Program Files\Common Files\Siemens\PLCSIMADV\Drivers`、`C:\Program Files (x86)\Common Files\Siemens\PLCSIMADV`、`C:\Program Files (x86)\SIEMENS\Automation\PLCSIMADV\bin` 加入排除项（本机 Defender 实时保护开着，查看和修改排除项需要管理员）；(2) 修复或重装 S7-PLCSIM Advanced；(3) 在博途界面里对同一个实例手动下载一次，看 TIA 给出的详细错误。

## 2. 两层蓝图与节点交互约定（`B-01`–`B-03`、`G-01`–`G-05`）

- **项目总图**：
  - **可执行工站**（`StationNode`，如 KUKA `ST60`）：单击标题栏（或「进入步序 →」、工具栏的「进入工站 →」、顶部的工站标签）进入站内步序图，双击亦可；单击端口选中并高亮直接上下游；支持端口拖拽兼容预览与非法连接原地提示。
  - **调度节点与工位类型的实例**：也是 `StationNode`，标题里标明身份（`ST00 · 调度节点`、`ST02 · 实例 2/4 · 类型 T01`，`stationRoleLabel`）。同一组端口超过 6 个时多出来的先折叠（`bp-node__port--folded`，连线仍然保留），点「还有 N 个端口，展开看」展开；`role`、`station_type`、`station_type_name`、`instances` 由总览接口给出，不进 `classify_nodes()` 的生成物，存量输出不变。
  - **外部接口 / 物理工位**（`InterfaceNode`，如 KUKA `工具休息工位 1-3`、`换电位`）：自己没有步序；节点上写明由哪个工站的哪些步骤控制（`interfaceLogicSummary`，连续步号压成区间），单击展示信号列表与 `IO 待绑定` 状态，并在画布下方列出控制它的步骤，点一步即进入编辑器；双击直接进入控制它的第一步（§1.5）。**上位机**（`HostNode`）：无独立执行步序，单击或双击展示引用与详情面板。
  - **待确认导入对象**（`ImportedNode`）：对尚未还原为可执行 YAML 规格的 TIA 对象标明只读与待确认状态。
  - **收线与布局**：多区域自动折叠且故障/阻塞告警穿透显示；同 `relation` 连线按业务关系归并收线并可点击展开；视口与坐标写入独立 `view.json`，不改变 `spec_hash` 或 `source_sha256`。
- **站内图**：展示 `guards` 常驻监视范围，分离执行流（`next`/`when`/`call`/`return`/`timeout_ms`）与数据引用（`Port.*`/`IO.*`/`Host.*`/`Param.*`），支持子流程 `SubflowNode` 折叠与回放阻塞条件溯源。单击步骤节点选中它并打开右侧的步骤编辑器（§1.5）；从步骤的顺序出口拖线到另一步的入口即改接下一步，同样先成草案。

## 3. 已验证测试基线（2026-12-02）

| 套件 | 命令 | 结果 |
|---|---|---|
| Python 全量（含存量链冻结守卫 `test_greenfield_legacy_guard.py`；2026-12-05 复测） | `cd plc_project; uv run pytest -q` | **1367 passed, 2 skipped, 2 xfailed**（2026-12-05 复测，含调试闭环与冻结基线守卫） |
| AF 核心、编译器、资料解析、NL 合成与 API 契约 | `cd plc_project; uv run pytest tests/unit/test_af_engine.py tests/unit/test_af_station_frame.py tests/unit/test_af_station_compiler.py tests/unit/test_af_station_replay.py tests/contracts/test_blueprint_projects.py tests/contracts/test_af_workspace_api.py tests/contracts/test_blueprint_docs_and_io.py tests/contracts/test_blueprint_synthesizer.py -q` | **148 passed, 1 skipped**（2026-12-07 复测；含站内编辑、IO 自动绑定、调度节点 + 工位类型的契约测试） |
| 网关契约全量 | `cd plc_project; uv run pytest tests/contracts -q` | **92 passed**（2026-12-07）。其中 `test_blueprint_projects.py` 20 个：改步 / 插入 / 挪动 / 删除后 36 行注释不变、动作与处理器列表按条目改、新字段与新步骤的位置、行内写法不改变取值，删除的项目连同对话进回收站并可原样恢复；`test_blueprint_docs_and_io.py` 10 个：上传即自动绑定、只绑拿得准的、不覆盖人工绑定、按需接口没有可绑的不再出版本；`test_blueprint_synthesizer.py` 16 个：生成后的自动绑定带依据；调度节点 + 工位类型的规划（数量写在名字前、夹在动词后都认，「一个装配单元」是整个单元不算工位，编号不当数量，「压装气缸」是一台设备）；默认调用顺序是每个实例先正向、再倒序回位；模型的规划先过规格校验再用；在实例上改一步全部实例跟着变、加设备每台各一套信号、调度节点不能加执行机构 |
| 架构治理与存量链守卫 | `cd plc_project; uv run pytest tests/unit/test_arch_governance.py tests/unit/test_greenfield_legacy_guard.py tests/unit/test_af_refactor_hardening.py tests/unit/test_af_phase4.py tests/unit/test_af_station_frame.py -q` | **49 passed**（2026-12-07） |
| TIA Openness CLI (C#) | `cd plc_project; dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal` | **135 passed**（2026-12-06 复测；含 `PlcSimRuntimeTests` 26 个、`OnlineServiceTests` 2 个） |
| V19 原生构建（KUKA 工程，演示点表绑定 IO） | `cd plc_project; uv run python -m tools.build_station_v19 --workspace <绑定后的工作区> --output <目录> --name <工程名>` | **14 个阶段全部通过；首次编译 0 错误 13 警告，归档重开再编译 0 错误 1 警告**（2026-12-05，`evidence/kuka-tool-cell-v3-bound-demo-native-receipt.json`） |
| V19 原生构建（工作台步骤④，KUKA 工程，IO 未绑定，作业 `fe4a1516baea`） | 第 ④ 步「生成博途 V19 工程」 | **14 个阶段全部通过；首次编译 0 错误 12 警告，分组后编译 0 错误 0 警告；42 个程序块齐全**（2026-12-05）。加入 `simulationSupport` 阶段后用同一份输入重跑：15 个阶段全部通过，编译结果相同，新工程的该选项由关变开（2026-12-06，桥接在 PowerShell 里运行） |
| V19 原生构建（KUKA 工程，HR001 真实点表，11/21 绑定） | 同上 | **14 个阶段全部通过；首次编译 0 错误 13 警告，归档重开再编译 0 错误 1 警告**（2026-12-05，`evidence/kuka-tool-cell-v3-hr001io-native-receipt.json`） |
| 博途打印 PDF 变量表解析（HR001 `PLC_IO.pdf`，113 点） | 第 ③ 步的资料上传路径 `blueprint_docs.parse_tia_pdf_bytes` | **与 `PLCTags.xml` 逐点一致：名称、地址、数据类型 113/113，注释去掉空白后零差异** |
| IO 表只采用物理 IO（Excel/CSV 与博途 PDF 变量表同一口径，2026-12-07） | `cd plc_project; uv run pytest tests/contracts/test_blueprint_docs_and_io.py -q` | **非 IO 变量（`%M` 中间变量、DB 变量、没写地址的符号）只计数、不采用，上传不再被它们拦住**：`113` 条物理 IO 加 `21` 条中间变量的表返回 200，`io_count=113`、`non_io_count=21`；上传提示改为「IO 变量 N 个，非 IO 变量 M 个（未采用）」。仍然拦住的只有物理 IO 行自身的问题（缺变量名、地址重复、方向与地址不符）和 PDF 丢行（表头条数比“IO + 非 IO”多）。像物理 IO 但写法不合法的地址（如 `%I10`）按非 IO 处理并在资料列表里提示 |
| 前端类型与生产构建 | `cd plc_project/frontend; npm run build` (`tsc -b && vite build`) | **0 错误** |
| 前端全量（蓝图工作台的 8 个测试文件） | `cd plc_project/frontend; npm test` | **8 个文件 83 passed**（2026-12-07；`stepEditor.test.ts` 12 个、`BlueprintStepEditor.test.tsx` 5 个（含调度节点 / 共用步序的提示）、`BlueprintWorkspace.test.tsx` 25 个（其中 5 个是物理工位的控制步骤、步号压缩与双击处理，另有调度节点与实例的身份标识、端口折叠、删除要点两下）、`stationWorkspace.test.ts` 9 个、`BlueprintSteps.test.tsx` 3 个、`runtimeDebug.test.ts` 18 个、`BlueprintRuntimePanel.test.tsx` 8 个、`projects.test.ts` 3 个） |
| 工位类型与实例、调度节点门禁、服务进程识别、项目回收站 | `cd plc_project; uv run pytest tests/unit/test_af_station_types.py tests/unit/test_devctl.py tests/unit/test_project_store.py -q` | **21 passed**（2026-12-07；AF 核心、契约、治理与守卫合在一起跑是 316 passed, 2 skipped, 1 xfailed） |
| 调度节点 + 物理工位（真实服务 + 页面，2026-12-07） | `devctl` 起服务栈 → 在一次性项目里操作 | **已验证**（页面内合成事件 + 网关接口，见 §1.5）：规则解析和真实模型分析出的结构一致；真实模型生成一次通过；报警按实例带工位号；改一步四个实例一起变；调度节点加气缸被拒；总图上的身份标识、端口折叠、两种编辑提示；两步删除 → 回收站 → 恢复。**未验证**：真实鼠标点击；没有在 PLC 或仿真上运行过 |
| 站内编辑与 IO 自动绑定（真实服务 + 页面，2026-12-07） | `devctl` 起服务栈 → 在一次性项目里操作 | **已验证**（页面内合成事件，见 §1.5）：点一步打开编辑器并与画布左右分栏（1280 宽下画布 750px + 编辑器 420px，选中步骤居中）；改等待条件 → 应用后源码只变 2 行；改一条周期检查 → 只变那一行；插入 → 自动选中；下移、删除后步序接回；上传 IO 表 → 自动绑定 3 个并提示；绑定页标签、依据与下拉顺序。**未验证**：真实鼠标点击与拖拽（测试页不重绘），需要在自己的浏览器里过一遍 |
| 调试运行（网关） | `cd plc_project; uv run pytest tests/unit/test_runtime_debug.py tests/unit/test_af_station_monitor_map.py -q` | **32 passed**（2026-12-06；表达式求值、阻塞定位、下载必须确认、用完关工程、常驻会话按需拉起、只读守卫、源映射反查） |
| 调试运行（真实环境，浏览器实测） | `devctl` 起服务栈 → 第 ⑤ 步 | **已验证**：网关按需拉起桥接、环境自检提示、启动/RUN/STOP/关机仿真实例、监视表（KUKA 211 变量）与源映射（41 步）、连接失败可读提示；2026-12-06 另外验证了新实例自动拿到虚拟网卡子网内的地址（`169.254.0.200/16`）。**未验证**：真实下载成功与 OPC UA 读值——单适配器下实例能被 TIA 搜到，下载报 `Connect to module failed`，已定位到仿真器在建立连接途中复位连接（§1.6） |
| Microsoft Edge 端到端实测 | `edge-devtools` MCP (`http://localhost:5173/`, `1440x900` + 移动端视口) | **Console 0 报错 · Network 0 失败 · 无横向溢出** |
| 目标架构收敛审计与 OPC UA 环回闭环（2026-12-08） | 见 [目标架构收敛审计](file:///c:/Users/vboxuser/Desktop/Project/Code/PLC_chat/plc_project/docs/32-target-architecture-audit.md) | **已验证**：`AF-17`/`AF-18`、`device_id`/`location` 全链路贯通、旧 AI 写码端点默认 403、`asyncua.Server` 真实环回（`ns=3` 命名空间、订阅与保活、状态/阻塞/故障物理定位）及前后端 C# 构建与单测全部通过 |
| 多轮 LLM 工艺引导与蓝图 NL 理解门禁（2026-12-09） | 见 [目标架构收敛审计 §5](file:///c:/Users/vboxuser/Desktop/Project/Code/PLC_chat/plc_project/docs/32-target-architecture-audit.md) 及 `edge-devtools` MCP (`http://127.0.0.1:5173/`) | **已验证**：Step 1 槽位驱动多轮引导（`blueprint_intake.py`）、Step 2 LLM 优先理解门禁 + 高影响两步 `confirm_plan`（`blueprint_nl.py` / `blueprint_projects.py`）；单测与契约 **20 + 229 passed**、前端 **88 passed**；Edge `1440x900` 与窄视口 Console 0 报错、73/73 请求全 200、真实 `deepseek-flash` 多轮引导返回完备度 35% + 3 项 L1 阻塞追问 + L2 假设，无横向溢出 |
