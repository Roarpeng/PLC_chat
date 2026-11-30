# AF-PLC v3.0 开发计划

> **2026-11-28 交互决议**　项目入口、多对话、可编辑的两层蓝图和复杂画布收线，以[《项目蓝图工作台 · 开发需求与验收规范》](./af_plc_blueprint_requirements.html)为准。下文 C1、D2 及 M3 中“仅对话编辑、只读图”的设定已由新规范取代。

> **依据**：目标态 = [`af_plc_v3_0.html`](./af_plc_v3_0.html)；现状 = `main@f9d4a3d` 工作树实测（2026-11-26）+ 本地分支 `refactor/v2-full@267c9eb` 只读评估。
> **定位**：v3.0 文档回答“做成什么样、分四步走”；本计划回答“仓库里已有什么、还缺什么、按什么顺序做、怎么证明做完了”。
> 文档没讲清、或与仓库事实冲突的地方集中在 §3 和 §10，逐条摆出，不静默假设。

---

## 0. 一页结论

**文档要做的事**：工程师在对话框里用自然语言或 EPLAN 表驱动 AI 修改纯文本 `STxx.yaml`；气泡里由算法确定性渲染 SVG 供肉眼核对；点击确认后，注册表驱动的确定性编译器按 AF 三层骨架生成 SCL 并植入 OPC 诊断块，经 Openness 增量写入博途，同时提交 Git；现场停机时经 OPC UA 读诊断块，同一张 SVG 亮灯指到跨站物理端子。

**仓库现状一句话**：这不是从零开始。main 上已有 Greenfield 通道（强类型 IR、冻结契约、门禁状态机、交付链）、KUKA 工具单元批次（未提交，V19 原生编译 0 错）、常驻 Openness 会话与极速回写栈；`refactor/v2-full` 上另有一套成熟内核（原子 Patch 契约、DriverCatalog、图校验、模拟器、故障注入矩阵）。**完全没有的**是：驱动注册表与四类范式、`STxx.yaml` 工作区、EPLAN 解析、Git 引擎、OPC UA 客户端、对话内确定性 SVG、Custom FC 插槽。

**计划骨架**：

| 阶段 | 内容 | 文档对应 |
|---|---|---|
| M0 | 工作树归位、测试基线归零、依赖清单同步、三支前置探针 | 文档缺失，新增 |
| M1 | 注册表 + `STxx.yaml` 契约 + 四步编译器 + Openness 热同步闭环 | M1（第 1–2 周） |
| M2 | 三管线 Agent + 原子 Patch 自愈环 + EPLAN + Git + 应用事务 | M2（第 3 周） |
| M3 | `YamlToSvgCard` 核对态 + HITL 确认 + 源码抽屉 + Git 时间线 | M3（第 4 周） |
| M4 | OPC UA 诊断 + 阻断码反查 + SVG 亮灯 | M4（第 5–6 周） |
| X | 横切：v2-full 收割、安全与合规、文档勘误 | — |

**开工前必须先定的 6 件事**（详见 §10.1）：AF 骨架与命名权威（D1）、连线画布是否确认废弃（D2）、编译内核路线（D3）、OPC UA 客户端放在哪一层（D7）、`af-workspace` 的 Git 边界（D8）、未提交的 KUKA 批次去哪（D9）。

**开工前必须先拿到的 4 样东西**（详见 §10.2）：团队 AF 全局库接口（I1）、EPLAN 导出样本（I2）、常驻博途会话的使用约定（I3）、OPC UA 服务器侧环境（I4）。

---

## 1. 对 v3.0 计划的理解

### 1.1 五条红线（全计划不可违背）

| # | 红线 | 对开发的硬约束 |
|---|---|---|
| 1 | 不做自由连线画布 | 前端只有对话流 + 气泡内只读 SVG，不引入拖拽连线编辑 |
| 2 | AI 严禁直出博途代码 | LLM 只产出受 Schema 约束的原子 YAML Patch；Custom FC 是唯一例外且须经试编译 |
| 3 | L3 驱动层完全只读 | 编译器只实例化调用库块；同步时库块、F 块一律不可写 |
| 4 | 诊断通信编译期植入 | 每次生成强制带 `DB_AF_OPC_Diag` 与全局唯一的 `wBlockCode` |
| 5 | Git 只追踪纯文本 | 不提交 `.ap19` 等二进制与大体积 Demo；只同步 YAML、生成 SCL、诊断映射 |

> 文档第 08 节的 AGENTS.md 把它写成 6 条（多出“注册表驱动编译”，并把 Agent 隔离与 Git 拆开）。本计划按 6 条执行，见 §3 的 C8。

### 1.2 五层架构

1. **对话前端**：自然语言 / Excel 输入；气泡内 `YamlToSvg` 渲染器（离线核对 / 在线亮灯）；右侧源码抽屉；左侧 Git 回退。
2. **Python 内核**（FastAPI）：受控 Agent（意图路由、原子 Patch、3 次自修）→ 确定性编译器（零 LLM）→ HITL 断点。
3. **纯文本 Git 工作区** `af-workspace/`：注册表、`cell.yaml`、`stations/STxx.yaml`、`custom_scl/`、`generated/`。
4. **C# 工业桥接**：TIA Openness 单块热替换 + 编译反馈；OPC UA 读诊断块。
5. **博途与现场 PLC**。

### 1.3 AF 三层与编译规则

| 层 | 块集合 | 编译器职责 | 修改权限 |
|---|---|---|---|
| L1 整机主控 | `OB1`、`FB_AF_Main`、`DB_AF_Main`、`DB_AF_OPC_Diag` | 广播整机模式树；诊断库汇总各站 `iCurrentStep`、`bStepTimeout`、`wBlockCode` | 编译器维护 |
| L2 标准工站 | `DB_STxx_Data`、`FC_STxx_IO`、`FB_STxx_Mode`、`FB_STxx_Interlock`、`FB_STxx_Auto`、`FB_STxx_Home` | 集中声明实例；集中做 `%I/%Q` 映射；互锁产出 `i_bInterlockOK` 并锁存阻断码；Auto 由 YAML 步序编译；Home 由 Kahn 拓扑排序合成 | YAML 确定性生成 |
| L3 设备驱动 | `FB_AF_*` 驱动母版 | 接口签名登记在注册表，供编译器与 AI 白名单共用 | 只读锁死 |

### 1.4 三条管线与工具矩阵

| 管线 | 职责 | 可用工具 | 风险属性 |
|---|---|---|---|
| A 逻辑编辑 | NL / EPLAN → 原子 Patch → 四道门禁 → 自修 ≤3 次 → 推 SVG 等确认 | `get_station_context`、`parse_eplan_excel`、`propose_yaml_patch`、`ask_clarification` | 内存沙箱，不落盘 |
| B OPC 诊断 | 读诊断块 → 查映射表 → 锁定跨站端子 → AI 写两句白话 | `get_station_context`、`read_opc_diagnosis`、`get_git_history` | 纯只读 |
| C 只读问答 | “Step 30 依赖哪些互锁”“%I0.4 绑在哪”“昨天谁改了保压延时” | `get_station_context`、`get_git_history` | 纯只读 |

`apply_proposal_and_sync` 只属于前端确认按钮，不在任何 LLM 工具集里。

### 1.5 确定性编译四步

| 步骤 | 做什么 | 文档指标 |
|---|---|---|
| 01 PARSE | 字段合法性、`%I/%Q` 重复冲突、对照注册表拦非法命令与缺参 | — |
| 02 GRAPH | 抓死循环 / 孤立步；Kahn 推导防撞归航；同环产出互锁与 `opc_diag_map.json` | — |
| 03 EMITTER | Jinja2 渲染 L1/L2 骨架，字节级幂等 | < 50 ms |
| 04 MERKLE DIFF | 对比上次同步快照，只推变动块 | < 2 s |

### 1.6 四类范式与逃生口

注册表把所有执行件归入四种行为范式，编译器不写 `if type == "cylinder"`：

| 范式 | 典型设备 | 契约 |
|---|---|---|
| `discrete` | 气缸、夹爪、真空、阻挡器、三色灯 | 下发目标状态 → 等反馈信号；参与归航排序 |
| `motion_job` | 伺服、电爪、机器人 | 写位置 / Job 号并启动 → 等 InPos / JobDone |
| `process_handshake` | 相机、拧紧枪、压机、测漏仪 | 写程序号并启动 → 等 Done，按 OK/NG 分支 |
| `continuous` | 比例阀、变频器、温控 | 使能并写设定值 → 等进入公差带 |

5% 非标逻辑走 Custom FC：步骤里声明调用，FC 存 `custom_scl/`，必须是纯计算、禁写 `%Q`、试编译 0 错才入库。

### 1.7 两种 SVG 模式与 Git

- `mode="verify"`：输入 `proposedYaml` + `diffMap`，绿框新增、黄框修改，并行动作同框，分支自动分栏汇合；点节点看驱动母版与端子；支持单步仿真高亮。
- `mode="diag"`：同一组件，已过步绿灯、卡死步红灯脉冲，图底直指真凶端子；拧紧传感器后点「刷新 OPC」由红转绿。
- Git：每次确认后自动提交 YAML、生成 SCL、诊断映射，提交日志带原始 Prompt 与块哈希；左侧一键回退并重新同步博途。

### 1.8 文档里程碑原文

| 里程碑 | 标题 | DoD |
|---|---|---|
| M1 第 1–2 周 | 编译器、注册表与 Openness 闭环 | 命令行编译 `ST20.yaml` 生成全套 AF 块并导入 TIA，0 Error；单参数热同步 < 3 s |
| M2 第 3 周 | Agent、EPLAN、Git | 20 条指令合法 YAML 输出率 100%；EPLAN Excel 10 秒生成 devices 与 IO 映射 |
| M3 第 4 周 | 气泡内 SVG 与核对交互 | 一句话 → SVG Diff → 确认写入博途与 Git，全程 30 秒内 |
| M4 第 5–6 周 | OPC UA 与亮灯诊断 | 拔掉上游传感器，2 秒内亮红灯并报出物理端子 |

### 1.9 文档自身需要澄清的点

这些是文档内部的不一致或留白，M1 定契约时必须补上：

1. **`ST20.yaml` 样例不自洽**：步 100 用到 `ST20_Handover.Release(ST30)`，但 `devices` 里没有声明这个设备；`Cyl_Z` 的互锁条目 `addr: "DB_ST20"` 不是地址；`home_action` 对轴是 `Move(Home)`、对机器人是 `GoHome`，命名规则没说明。
2. **阻断码编码未定义**：YAML 写 `code: 202`，诊断 JSON 返回 `16#0202`，二者如何对应、如何保证跨站唯一，没有规则。
3. **接口名不统一**：架构图写 `POST /api/chat/propose & /apply`，契约页写 `POST /api/workspace/apply`，工具表叫 `apply_proposal_and_sync`。
4. **缺 M0**：分支归位、测试基线、依赖清单、TIA 访问授权都没有落点，但它们是 M1 第 1 周就会撞上的事。
5. **`do` / `wait` 是字符串迷你语言**（`"Cyl_Z.AtWork && Delay(1.5s)"`），校验、白名单、SVG 渲染都要解析它，而它由 LLM 生成。见 D4。
6. **第四道门禁“试编译”的位置**：试编译要跑博途，耗时远超前 3 道门禁且不一定可用，放进自愈环需要异步化与降级口径。见 D5。

---

## 2. 现状盘点（实测）

### 2.1 基线事实

| 项 | 实测 |
|---|---|
| 当前分支 | `main@f9d4a3d`，工作树有 58 项未提交变更：14 个修改、28 个根目录一次性脚本被删、16 项未跟踪 |
| 相关分支 | `main` ⊂ `dev/greenfield-wp`（11-08，领先 5 个提交）⊂ `refactor/v2-full`（11-20，领先 19 个提交）。KUKA 批次未提交，只存在于工作树 |
| TIA 版本 | 仓库全链按 **V19** 验证（`.ap19/.zap19`、csproj 自述 “V19 PublicAPI”、KUKA 批次 11-21 原生回执：0 错 / 74 警告） |
| 常驻会话 | `SessionServer`（:8791）已存在，带 `/open /close /save /import-xml /generate-from-source /compile-plc /fast-writeback`；默认关闭（`RESEARCHOS_TIA_SESSION=0`，原因是一次性 CLI 与常驻会话争抢同一工程） |
| AF 全局库文件 | 仓库目录内**未找到** `.al19/.zal19`；只有 HR001 AF V1.2 的 41 个 FB 的 SCL 导出 |
| `PLC_Openness_data/` | 本地 1.4 GB；虽已写进 `.gitignore`，HEAD 仍跟踪 567 个文件 / 68.8 MB |
| 网关运行环境 | devctl 启动的环境是 Python 3.14.2；可导入 `yaml`、`openpyxl`、`langgraph`、`pydantic`；**不可导入 `jinja2`**；`pyproject.toml` 的必选依赖里没有 `pyyaml`、`openpyxl`，`langgraph` 只在可选的 `agent` 组里 |
| 安全扫描 | Mimosa 提交前扫描未取得完整结论（`scanner_enobufs`） |

**测试基线（2026-11-26，本次实跑）**

| 套件 | 结果 |
|---|---|
| `pytest tests/unit` | 1174 passed / 4 failed / 1 xfailed（457 s） |
| `pytest tests/contracts` | 37 passed |
| 前端 `vitest` | 20 文件 / 278 passed |
| C# `dotnet test` | 本次未跑 |

4 个失败的根因：

| 用例 | 根因 | 性质 |
|---|---|---|
| `test_af_engine::test_get_startup_zip`、`test_af_phase3::test_api_new_project_with_af_template` | `Automation_Framework_Startup_PROJ_V1_2.zip` 不在本机（`docs/*.zip` 被 ignore，需按需下载） | 环境缺件 |
| `test_greenfield_legacy_guard::test_frozen_legacy_files_have_zero_diff` | `ChatDock.tsx` 内容没变；`core.autocrlf=true` 把工作树换行转成 CRLF（650 处），守卫却按原始字节算哈希 | 测试基建缺陷 |
| `test_af_import::test_hr001_real_import_roles_and_freeze` | `FB1060_AutoStep` 期望 `em` 实得 `global`；相关源码相对 HEAD 无改动 | 根因未定位，M0 查清 |

### 2.2 main 上与 v3.0 相关的已有资产

| v3.0 能力 | 现状 | 位置 |
|---|---|---|
| 强类型规格 | 有。`GreenfieldIR`（JSON，ISA-88 Unit/EM/CM）是服务端权威规格，带 `ir_sha256` | `plc_engine/af/greenfield_ir.py` |
| 工站 YAML | 部分。KUKA 批次能从同一配置生成工站 YAML，但仍是符号级、只覆盖该案例 | `plc_engine/af/tool_cell_emit.py` |
| 驱动注册表 / 四范式 | 无。只有 10 个 LBC 设备类型枚举 | `plc_engine/af/af_model.py` |
| 结构与图校验 | 部分。有边白名单、分支配平、原子 `apply_patch`；没有孤立步、死循环、归航排序 | `plc_engine/af/greenfield_validator.py` |
| 互锁 | 部分。IR 有联锁对象，AI 推断的会进“待确认”；没有阻断码 | `greenfield_ir.GFInterlock` |
| 发射器 | 有。`af_generator.py` 1049 行，字符串模板；docs/18、docs/26 记载其产物经 V19 真机编译验证 | `plc_engine/af/af_generator.py` |
| 块级哈希与增量 | 有。`filter_dirty` 按哈希筛脏块，依赖闭包标记接口变更，C# 侧有增量编译路径 | `plc_engine/mega_source.py`、`dependency_closure.py`、`writeback_pipeline.py`、`FastWriteback.cs` |
| 离线原生构建 | 有（未提交）。一个会话内完成创建 → 导入 → 编译 → 归档 → 重开，逐阶段留回执 | `OfflineProjectBuild.cs`、`tools/export_tool_cell_v19.py` |
| 自愈 ≤3 次 | 有，面向编译错误，带熔断 | `plc_engine/writeback_heal.py`、`gateway/.../fix_loop.py` |
| 原子 Patch | 雏形。`IRPatch` 只有 4 种边级操作；KUKA 的 decisions 端点带期望哈希、整批拒绝 | `greenfield_ir.IRPatch`、`routers/greenfield.py` |
| HITL 门禁 | 有。阶段状态机 `DRAFT/LINKABLE/VALIDATING/FROZEN/LOCKED`，`explicit` 确认，确认前动作禁用 | `plc_engine/af/greenfield_ports.py` |
| 冻结契约 | 有。IO / DB / OB / F 块六类物理不可变 | `plc_engine/af/greenfield_contract.py`、`greenfield_upload.py`、`io_import.py` |
| LLM 结构化输出 | 有。JSON 输出 + 本地校验 + 重试；提示词要求“含糊处按常识补全” | `greenfield_draft_llm.py`、`greenfield_chat.py` |
| 反问 | 部分。KUKA 访谈有 4 个固定问题与依据留痕 | `plc_engine/af/tool_cell.py` |
| 变更账本 | 有。PCEC 事务、工程基线漂移检测、`rolled_back` 状态 | `plc_engine/pcec.py` |
| 对话内 SVG | 部分。`ToolCellCard` 有逐步 SVG 轨迹，KUKA 专用 | `frontend/src/shell/ToolCellCard.tsx` |
| EPLAN / Git / OPC UA 客户端 / Custom FC | 无 | — |

### 2.3 `refactor/v2-full` 上可收割的资产

KUKA 实施文档已明确“产品基线是 `main@f9d4a3d`，`refactor/v2-full` 仅作复用评估”。该分支的末端提交删了 2.1 万行并重排了前端，不适合整体合并；适合按文件定点收割。

| 资产 | 路径（分支内） | 对应 v3.0 |
|---|---|---|
| 原子 Patch 契约：13 种 op，带 `base_revision` 与 `request_id`，未知 op 拒绝 | `docs/v2/contracts/patch_v2.schema.json`、`plc_engine/engineering_ir/patch.py` | 原子 YAML Patch |
| DriverSpec：类型化端口、虚构地址拦截、`compile_mode`、未知类型进问题队列 | `plc_engine/components/driver_spec.py`、`catalog.py`、`driver_validation.py` | 驱动注册表 |
| GuardAST、可达性 / SCC 环 / 单写者校验、扫描周期模拟器、SourceMap | `plc_engine/process/` | GRAPH 步、单步仿真 |
| 工站设备目录：31 种设备，16 种可生成驱动 | `plc_engine/engineering_ir/station_catalog.py` | 注册表初稿 |
| 自动归航 | `frontend/src/core/algorithms/autoHomingSynth.ts`、`tests/unit/test_station_homing.py` | Kahn 归航（需移植到 Python） |
| 跨站降级与信号 | `plc_engine/process/station_lowering.py`、`station_signal_lowering.py` | 跨站互锁 |
| 故障注入矩阵 15 类 | `gateway/app/services/plc/fault_injection_v2.py` | 守卫测试 |
| 账本、项目锁、幂等键、崩溃恢复 | `gateway/app/services/plc/workspace_v2.py` | 应用事务 |
| 回执防伪：`V19_real` 只能从原始回执派生 | `scripts/tia_delivery_chain_v2.py` | 证据分级 |
| 钉版 AF Profile（V19 Basic Folder） | `docs/v2/contracts/af_profile.json` | profile |

该分支有真实 V19 全链回执（编译 `errorCount=0`、归档、重开），但要连同它的两条范围限定一起看：用的是预制 CPU 骨架，`OB_Main` 未纳入真机导入。

---

## 3. 文档与仓库的冲突及裁定建议

| # | 冲突 | 事实依据 | 建议 |
|---|---|---|---|
| C1 | **交互范式**：Greenfield PRD 把“三视图 Mermaid + 用户手动连线画布”列为核心交付和不可推翻决策；v3.0 红线 01 是“不做连线画布” | `docs/greenfield/01-greenfield-prd.md` §0 决策 3、P0-7；main 上有 `GreenfieldLinkPanel`、`/links` 端点 | 需要你明确确认范式切换。确认后连线画布与三视图冻结不删，新通道并行存在。见 D2 |
| C2 | **AF 分层与命名**：仓库钉的是西门子 AF V1.2 / Basic Folder V19 / Unit-EM-CM；v3.0 写的是“OpCon 模式树 + `FB_AF_*` / `FB_STxx_*`” | `docs/17`、`18`、`23`、`26`；`af_profile.json`；HR001 实库块名是 `CallUnit`、`Sequence`、`FB1060_AutoStep`、`FB1040_HomePos`、`FB1081_ValveCall` 等，**没有** `FB_AF_Actuator2Pos`、`FB_AF_RobotJob`。`docs/26` 已勘误“博世 OpCon”与仓库不同源 | 三层的职责划分两边其实一致（Unit ↔ L1，EM ↔ L2，CM ↔ L3），差别在块名。把 v3.0 的块名当逻辑角色，物理块名放进 profile 模板，L3 通过注册表绑定实库接口。见 D1 |
| C3 | **TIA 版本**：v3.0 写“复用 V14 SP1–V17 资产”，示例用 `.ap17` | 仓库全链按 V19 验证 | 全计划按 V19，文档勘误 |
| C4 | **会话模型**：v3.0 要常驻 STA 守护；仓库默认关闭常驻会话，`docs/26` 记载演进方案不建议持久会话 | `services.toml` 注释：会话持有时一次性 CLI 再开工程会被 TIA 拒绝 | 热同步必须走常驻会话，所以要把“写入与编译全部改走会话 API”做完，不能两条路并存。这是 M1 的真实工作量，见 G2 与 M1-9 |
| C5 | **唯一事实源**：main 是服务端 `GreenfieldIR` JSON；v3.0 是 Git 工作区里的 `STxx.yaml` | `greenfield_ir.py` 模块说明 | 新通道只读写 `af-workspace`，`GreenfieldIR` 不再作为 v3.0 的持久化规格。见 D3 |
| C6 | **性能指标**：文档写热同步 < 3 s、Merkle Diff < 2 s | `docs/26`：极速回写实测最优 28.22 s（41 块批次），瓶颈是博途项目数据库编译 | 先用常驻会话实测单块热替换耗时，再定 DoD 口径。见 G2 |
| C7 | **AF 隐形**：仓库原则是用户可见文案不出现 AF 术语；v3.0 界面有“AF 源码抽屉”“AF 驱动母版” | `docs/23` §0、Greenfield PRD BR-6 | 源码抽屉属于工程视角，可保留 AF 字样；气泡与卡片用业务化文案 |
| C8 | **AGENTS.md**：v3.0 提供“一键复制全文覆盖”；现文件承载 GraphFlow 与启停宏约定 | 仓库根 `AGENTS.md` | 合并而不是覆盖；红线统一成 6 条 |
| C9 | **目录**：v3.0 画的是顶层 `af-compiler/`、`af-agent/`、`bridge-csharp/`；仓库是 `plc_project/` 单工程 | Greenfield PRD“不新建平行技术栈” | 落到现有包里，见 §4 |
| C10 | **含糊处怎么办**：现有提示词要求“按工业工程常识合理补全”；v3.0 要求“拒绝瞎猜，主动反问” | `greenfield_draft_llm.py` 提示词末段 | 新管线按 v3.0；KUKA 批次已朝这个方向走 |
| C11 | **诊断块 OPC 可读性**：文档说编译器“强制开启 Accessible from HMI/OPC UA” | SCL 外部源只能控制块自身属性；CPU 级 OPC UA 服务器开关、服务器接口、安全与证书不是 SCL 能设置的 | 先做探针确认最小配置集与哪些可经 Openness 完成。见 G3 |

另有一处命名易混：仓库里已有一份“V3.0”（`plc_project/docs/plc_chat_v3_0.html` 及其审计 `docs/26`），与本次的 AF-PLC v3.0 不是一回事。建议提交信息与文档用统一代号区分。

---

## 4. 目标落位：文档目录 → 仓库位置

| v3.0 文档 | 建议落点 | 说明 |
|---|---|---|
| `af-workspace/` | 独立 Git 仓库；默认目录 `PLC_chat/af-workspace/`，产品仓 `.gitignore` 排除 | 见 D8 |
| `af-compiler/` | `plc_project/plc_engine/af/station/`（新子包：`spec`、`registry`、`graph`、`emit`、`diag_map`、`diff`、`cli`） | 纯算法，零 LLM、零 TIA |
| `af-agent/` | `plc_project/gateway/app/routers/af.py` + `gateway/app/services/plc/af_*.py` | 在现有 FastAPI 网关内 |
| `bridge-csharp/` | `plc_project/industrial/tia_openness_cli/src/TiaOpenness.Server/` | 扩展 `SessionServer` 与 `FastWriteback`；OPC 服务独立进程 |
| `frontend/` | `plc_project/frontend/src/shell/Af*.tsx` + `src/state/afStation*.ts` | React 19，沿用现有 shell |
| `AGENTS.md` | 仓库根，合并 | — |

**接口命名**（沿用仓库 `/api/v1/plc/...` 约定，M1 定稿）：

| 用途 | 端点 |
|---|---|
| 提案 | `POST /api/v1/af/chat/propose`，返回 `PROPOSAL` 或 `CLARIFY` |
| 人工确认后应用 | `POST /api/v1/af/workspace/apply`（必须带 `proposalId` 与确认时的规格哈希） |
| 回退 | `POST /api/v1/af/git/rollback`、`GET /api/v1/af/git/log` |
| 诊断 | `GET /api/v1/af/opc/diagnose?station=ST20` |
| 桥接同步 | 常驻会话新增 `POST /sync-blocks`，或直接复用 `/fast-writeback` |

---

## 5. 关键设计要点

以下是 M1 定契约时的起点，都是建议，以 M1-1 的定稿为准。

### 5.1 工作区布局

```
af-workspace/                    # 独立 Git 仓库
├── af-driver-registry.yaml      # 驱动注册表（对应博途只读全局库）
├── af_profile.yaml              # 钉版信息与块名模板（TIA 版本、库版本）
├── cell.yaml                    # 整机配置：CPU 型号、TIA 版本、工站列表、跨站信号
├── stations/ST10.yaml
├── stations/ST20.yaml
├── custom_scl/                  # Custom FC
└── generated/
    ├── scl/*.scl
    ├── opc_diag_map.json
    └── manifest.json            # 规格哈希、块哈希、上次同步回执
```

三条硬规则：

1. **规范序列化**：固定键序、禁用锚点与别名，保证 `dump(load(x)) == x`。否则 Git Diff 与哈希都不稳定。
2. **地址来源**：`%I/%Q` 只能来自导入（EPLAN / PLCTags）或用户录入，LLM Patch 里出现的新地址一律拒绝。
3. **诊断同源**：`opc_diag_map.json` 与 `FB_STxx_Interlock` 里的阻断码来自同一份数据，不能各算各的。

### 5.2 规格与注册表

**阻断码**（补文档留白）：建议 `站号 × 100 + 序号`，四位十进制数按十六进制显示，即 ST20 的第 2 条是 202，显示为 `16#0202`。全 cell 唯一，由 GRAPH 步校验。

**注册表**在文档基础上补三样：

- **引脚别名**：实库接口并不规整（`FB1080_Component` 是 `bit0..bit20`，`FB1001_SysMode` 混用 `i_` 与 `I_`），注册表要能把逻辑动作映射到物理引脚。
- **置位 / 复位成对声明**：文档样例只有 `set`。两位执行件下发 Home 时必须同时释放 Work，互斥应由发射器保证，而不是指望 YAML 作者。
- **库块清单**：注册表列出的物理块名进入同步守卫的禁写集合，落实红线 3。

**步骤表达**见 D4。

### 5.3 原子 Patch 契约

- 操作集：`add_step`、`remove_step`、`update_step`、`add_device`、`update_device`、`bind_io`、`add_interlock`、`remove_interlock`、`set_param`。
- 每个 Patch 带：目标工站、`base_hash`（基于哪一版规格算的，过期则 409）、`patch_id`（幂等键）、`rationale`（附本轮用户原话片段）、`questions[]`。
- 整批原子：任一 op 非法则整批拒绝，不产生半成品。

可从 v2-full 的 `patch_v2.schema.json` 与 main 的 `apply_patch` 模式起步。

### 5.4 四道门禁与自愈环

| 门禁 | 内容 | 无博途时的降级 |
|---|---|---|
| G1 Schema | Pydantic 校验 + 规范序列化往返 | 不需要 |
| G2 注册表白名单 | 驱动键、动作名、参数名存在；地址来源合法；互锁引用可解析 | 不需要 |
| G3 静态 Linter | 可达性、受困环、分支与超时路径、反向命令冲突、单写者、阻断码唯一、归航无环 | 不需要 |
| G4 试编译 | 离线预检 + 原生编译 | 原生部分如实标注 `pending_native` |

自修环最多 3 次，每次把结构化报错回喂；3 次仍不过则转 `CLARIFY` 返回，不输出带伤提案。见 D5。

关于“死循环”：工站自动流程本来就会从末步回到首步，所以判定规则要区分“回到待机步的正常循环”和“没有出口的受困环”，不能见环就报。

### 5.5 应用事务

确认按钮触发，按固定顺序执行，每一步留回执：

```
预检（提案哈希 = 确认哈希；目标工程无漂移）
  → 编译（与提案预览逐字节一致）
  → 差异（对比 manifest，取脏块及其依赖闭包）
  → 守卫（脏块不含库块、F 块；路径在白名单内）
  → 同步（常驻会话，只推脏块，标记接口变更）
  → 原生编译
  → 回执（证据等级只从原始回执派生）
  → Git 提交
```

原生编译失败则不提交，保留失败回执并提供回滚同步。同一确认重放不重复写入。工程漂移检测可复用 PCEC 的 `project_baseline`。

### 5.6 SVG 布局

布局是前端纯函数：`layoutStation(spec) → LayoutModel`，再由 `LayoutModel` 渲染 SVG。主链左到右，分支上下分栏并汇合，并行动作在步节点内并排。同输入必得同输出，用 golden 快照锁住。`diffMap` 只影响颜色，不影响布局。

### 5.7 OPC 诊断数据流

```
OPC UA 订阅 → DB_AF_OPC_Diag 快照 → 按 wBlockCode 查 opc_diag_map.json
  → 根因 {ref, addr, desc, crossStation} → AI 两句白话 → YamlToSvgCard mode="diag"
```

三种异常要分开显示：映射过期（映射里的规格哈希与现场不符）、连接丢失、未知阻断码。

### 5.8 Agent 编排

手写显式状态机，三条管线各有一套工具集。编辑管线的 HITL 断点就是一个持久化的提案加一个必须由人调用的确认端点，与 main 现有做法一致。见 D6。

---

## 6. 开发计划

规模：S ≤ 2 人日，M 3–5 人日，L 6–10 人日。完成证据一栏都要求可复核。

### M0 归位与前置探针（第 1 周前半）

| ID | 任务 | 完成证据 | 规模 |
|---|---|---|---|
| M0-1 | 工作树归位：KUKA 批次提交到指定分支；28 个根目录脚本的去留定案；`backup/` 加入 ignore；从 `main` 切出 `feat/v3-af-core` | `git status` 干净，分支已建 | S |
| M0-2 | 测试基线归零：legacy guard 改为按规范化内容哈希；查清 HR001 角色断言；两个缺模板的用例在资产缺失时显式跳过 | 记录基线：已知失败清单为空或每条有归因 | S |
| M0-3 | 依赖清单同步：`pyproject.toml`、`uv.lock`、`services.toml` 的启动依赖三者一致；devctl 健康检查加“关键模块可导入” | 在 devctl 网关环境里 `import jinja2` 成功（或确定不用） | S |
| M0-4 | 把 `PLC_Openness_data/` 移出跟踪（`git rm --cached`，本地保留） | `git ls-files` 计数为 0；桥接仍能启动 | S |
| M0-5 | `AGENTS.md` 合并（不覆盖），红线统一为 6 条 | 现有 GraphFlow 与启停宏章节仍在 | S |
| M0-6 | 重跑 Mimosa 完整审计 | 取得完整扫描结论 | S |
| **G1** | **探针 · AF 库接口盘点**（离线）：解析 HR001 的 41 个 FB 接口，产出候选注册表 v0、四范式归类、接口不规则清单 | `af-driver-registry.yaml` 草稿 + 归类表；作为 D1 的输入 | M |
| **G2** | **探针 · 常驻会话热同步耗时**（需博途）：对工程副本做单块导入 + 增量编译，取 P50 / P95 | 实测报告；据此改写 M1 的性能 DoD | M |
| **G3** | **探针 · OPC UA 连通**（需 PLC 或 PLCSIM Advanced）：客户端读到一个 DB 节点，记录最小配置集 | 连通回执 + 配置清单；决定 M4 可行性 | M |

文档的 m1_1（切分支、剥离大体积 Demo）由 M0-1 与 M0-4 覆盖。G2、G3 可以晚几天启动，但不能晚于第 2 周。

### M1 确定性编译内核与 Openness 闭环（第 1–2 周）

| ID | 任务 | 完成证据 | 规模 |
|---|---|---|---|
| M1-1 | 契约定稿：`cell.yaml`、`STxx.yaml`、注册表、profile 的 Pydantic Schema 与规范序列化；修正后的 ST10 + ST20 样例工程 | 往返幂等测试；样例通过 G1–G3 | M |
| M1-2 | 注册表 v1：四范式的动作契约、引脚别名、`home_action`、库块清单；校验器 | 每范式至少 2 个驱动的契约测试；非法动作与虚构地址被拒 | L |
| M1-3 | PARSE：加载工作区为类型化模型；cell 级跨站信号索引 | 契约测试 | M |
| M1-4 | GRAPH：可达性、受困环、分支与超时路径、反向命令冲突、阻断码唯一、Kahn 归航 | 正反例各一组；归航有 golden 快照 | L |
| M1-5 | EMIT：Jinja2 模板渲染 L1 与 L2 全部块及实例 DB | 连编两次逐字节相同；golden 快照 | L |
| M1-6 | 诊断同源生成：`opc_diag_map.json` 与阻断码锁存同源 | 一致性测试 | S |
| M1-7 | DIFF：块级 SHA-256 清单、与上次同步快照比对、依赖闭包 | 改一个参数只产生预期的脏块集 | M |
| M1-8 | 命令行入口：一键编译，可选 `--sync` | 帮助文档 + 冒烟测试 | S |
| M1-9 | C# 桥：常驻会话按块哈希只推脏块，回传结构化编译结果；库块与 F 块禁写 | C# 测试；禁写用例被拒 | L |
| M1-10 | 原生验收：样例工程离线原生构建 0 Error，归档并重开有回执；热同步耗时按 G2 口径 | 原生回执文件 | M |

M1-9 的真实工作量在 C4：要让写入与编译全部走常驻会话，否则工程锁争抢会让热同步不稳定。

**M1 DoD**：命令行编译 `ST20.yaml` 生成全套 AF 块并导入 TIA，0 Error（硬门禁，保留原文）；热同步耗时按 G2 实测改写（见 C6）。

### M2 Agent、EPLAN、Git 与应用事务（第 3–4 周）

M2 原定一周，实际内容偏多，建议拆成两段并行，见 §7。

| ID | 任务 | 完成证据 | 规模 |
|---|---|---|---|
| M2-1 | 三管线状态机与路由；按管线装配工具集 | 守卫测试：编辑管线的工具集不含 apply、commit、sync | M |
| M2-2 | 上下文注入：当前工站 YAML + 注册表白名单 + 跨站信号索引 | 上下文体积有上限并有测试 | S |
| M2-3 | 原子 Patch 契约与四道门禁；3 次自修环；失败转 `CLARIFY` | 契约测试；注入非法 op 整批拒绝 | L |
| M2-4 | LLM 输出约束：结构化输出；提示词去掉“按常识补全” | 评测集上的非法输出率 | M |
| M2-5 | 评测集：20 条典型改逻辑指令与期望 Patch；跑分脚本 | 跑分报告 | M |
| M2-6 | EPLAN 解析：列映射 profile、确定性清洗、按 IEC 字母码做设备聚类初稿，LLM 只处理歧义行 | 2–3 份真实样本的回执测试 | L |
| M2-7 | Git 引擎：初始化、提交、日志、回退；子进程参数白名单 | 集成测试（临时仓库） | M |
| M2-8 | 应用事务：§5.5 的完整顺序；幂等；失败不提交 | 故障注入用例：每个阶段失败后的状态都正确 | L |

**M2 DoD**：20 条指令合法输出率 100%（评测集自建）；EPLAN Excel 10 秒内生成 `devices` 与 IO 映射（依赖 I2 的样本）。

### M3 对话气泡内的 SVG 与确认（第 4–5 周）

| ID | 任务 | 完成证据 | 规模 |
|---|---|---|---|
| M3-1 | 布局引擎：纯函数，分支分栏汇合、并行动作并排 | golden 快照 | M |
| M3-2 | `YamlToSvgCard` 核对态：Diff 着色、节点浮层（驱动母版与端子）、YAML 折叠区 | vitest + 浏览器走查 | L |
| M3-3 | HITL：气泡底部确认按钮，绑定提案 ID 与规格哈希；门禁未过或试编译进行中时禁用并说明原因 | 前后端双向断言：确认前零写盘 | M |
| M3-4 | 右侧源码抽屉、左侧 Git 时间线与一键回退 | 浏览器走查 | M |
| M3-5 | 单步仿真高亮 | 与模拟器输出一致 | S |

**M3 DoD**：一句话 → SVG Diff → 确认写入博途与 Git，30 秒内（以常驻会话为前提，实测后确认）。

### M4 OPC UA 实时诊断（第 6 周，G3 须提前完成）

| ID | 任务 | 完成证据 | 规模 |
|---|---|---|---|
| M4-1 | OPC UA 客户端：订阅、断线重连、快照缓存；与写入链物理隔离 | 用本地测试服务器跑自动化测试 | L |
| M4-2 | 反查引擎：阻断码 → 根因；三态异常区分 | 契约测试 | S |
| M4-3 | `mode="diag"`：绿灯、红灯脉冲、真凶卡、刷新 | vitest + 浏览器走查 | M |
| M4-4 | 诊断块可读配置：按 G3 结论实现或写成组态清单 | 配置步骤可复现 | S |
| M4-5 | 全链路压测：改逻辑 → 写入 → 拔传感器 → 亮灯 → 恢复 | 压测记录 | M |

**M4 DoD**：保留原文。2 秒指故障发生到亮灯，与博途无关，订阅周期 1 秒内即可达成。

### X 横切工作

| ID | 任务 | 完成证据 |
|---|---|---|
| X1 | v2-full 收割：按 §2.3 清单，用 `git checkout refactor/v2-full -- <路径>` 文件级拉取，不做分支合并；每个收割件补测试 | 每件有测试且有来源标注 |
| X2 | 安全：路径白名单、Git 子进程参数白名单、YAML / EPLAN / OPC 内容只作数据不进系统提示、确认端点必须带人工确认令牌 | 守卫测试 |
| X3 | 文档：v3.0 文档勘误（C3、C6、接口名、§1.9）；README 与文档索引更新 | 勘误提交 |

---

## 7. 依赖与排期

### 7.1 关键路径

```
M0-1 → M0-2 → M1-1 ─→ M1-4 ─→ M1-5 ─→ M1-7 ─→ M1-9 ─→ M1-10
              │        ↑
   G1 ────────┘   X1（归航、图校验）
```

M1-10 依赖 M1-9，M1-9 依赖 G2 的结论（常驻会话是否稳定、耗时多少）。G1 没做完就不该定稿注册表，所以 G1 是整条链的起点。

### 7.2 泳道

| 泳道 | W1 | W2 | W3 | W4 | W5 | W6 |
|---|---|---|---|---|---|---|
| 内核与桥接 | M0、G1、M1-1~4 | M1-5~10、G2 | M2-8 应用事务 | | | M4 |
| Agent 与数据 | | | M2-1~5 | M2-6、M2-7 | | |
| 前端 | | M3-1 布局引擎 | M3-2 核对态 | M3-3~5 | 端到端联调 | M4-3 |
| 探针 | G1 | G2 | G3 | | | |

M3-1 可以提前到第 2 周：布局引擎只依赖 M1-1 定下的规格形态，不依赖 Agent。

### 7.3 六周目标成立的前提

- 至少两条泳道并行（内核与桥接 / Agent 与前端）。单泳道串行估计要 8–9 周。
- G1–G3 在第 1–3 周内完成。
- I1–I4 在第 1 周到位。
- §10.1 的各条决策在 M0 结束前拍板，其中 D1（命名）和 D3（内核路线）拖一天，M1-1 就拖一天。

---

## 8. 验收矩阵

| DoD | 怎么验 | 自动化程度 |
|---|---|---|
| 编译 0 Error | 原生构建回执 | 自动（需博途） |
| 热同步耗时 | G2 实测报告 | 半自动 |
| 发射字节级幂等 | golden 快照 | 自动 |
| 归航顺序正确 | golden 快照 + 环检测反例 | 自动 |
| 20 条指令合法输出 100% | 评测集跑分 | 自动（需模型） |
| EPLAN 10 秒生成映射 | 样本回执测试 | 自动（需样本） |
| 确认前零写盘 | 前后端双向断言 | 自动 |
| 编辑管线拿不到写权限 | 工具集守卫测试 | 自动 |
| 库块不可写 | 故障注入用例 | 自动 |
| Git 回退后重编译一致 | 临时仓库集成测试 | 自动 |
| 30 秒端到端 | 计时走查 | 人工 |
| 拔传感器 2 秒亮灯 | 压测记录 | 人工（需现场环境） |

---

## 9. 风险登记

| # | 风险 | 影响 | 对策 |
|---|---|---|---|
| R1 | 注册表与实库接口对不上：实库接口不规整，且伺服、视觉、拧紧等驱动不在本机 | M1 返工，波及全部四范式 | G1 前置；引脚别名层；I1 尽快到位 |
| R2 | 常驻会话不稳定或与他人打开的博途冲突 | 热同步失败，M1 DoD 不达标 | G2 先测；I3 约定独占；失败回执与回滚同步 |
| R3 | OPC UA 服务器侧配不通（许可、接口、证书） | M4 无法验收 | G3 第 3 周前出结论；备选是用录制的快照驱动亮灯，保证可演示但如实标注 |
| R4 | 性能指标定得过高 | DoD 形同虚设 | 按 G2 实测改写 |
| R5 | M2 内容过载 | 拖累 M3 | 拆成两段并行 |
| R6 | v2-full 收割件与它的 `models.py` 耦合 | 收割变移植 | 只收纯函数件，带测试 |
| R7 | 两套规格并存期间互相踩 | 事实源不清 | 新通道只读写 `af-workspace`；Greenfield 冻结 |
| R8 | 模型对中文工艺的理解与结构化输出不稳定 | 合法率与正确率不达标 | 评测集；CLARIFY 兜底；合法不等于正确，两项分别统计 |
| R9 | 安全扫描不完整 | 合入前无法给出安全结论 | M0-6 重跑；此前不宣称安全 |
| R10 | 运行环境与依赖清单不一致 | 测试通过但网关启动失败 | M0-3；devctl 健康检查 |
| R11 | 批量生成的 YAML 若被人工手改 | 哈希与提案不一致 | 应用事务预检哈希；漂移则重新提案 |

---

## 10. 需要你决定和提供的事

### 10.1 决策

每条都给了推荐默认值。不回复则按推荐执行，但 D1、D2、D3 强烈建议明确表态。

| # | 决策 | 推荐 | 理由 |
|---|---|---|---|
| D1 | AF 骨架与命名的权威是什么（C2） | v3.0 的块名作逻辑角色；物理块名放 profile 模板，默认取 v3.0 命名；L3 经注册表绑定实库接口；“OpCon”改称“整机模式树” | KUKA 批次已证明 `FB_AF_Main`、`FB_ST60_Auto`、`DB_ST60_Data` 这套名字在 V19 能编译；改名只动 profile，不动发射器 |
| D2 | 是否确认废弃连线画布（C1） | 确认。冻结不删 | 这是 v3.0 的第一条红线，但它推翻了 Greenfield PRD 的“不可推翻决策”，需要你亲口确认 |
| D3 | 编译内核走哪条路（C5） | `af-workspace` YAML 为持久事实源，配新的工站规格模型；算法从 main 与 v2-full 定点收割 | v3.0 的模型（工站 / 步序 / 阻断码）与 `GreenfieldIR`（Unit/EM/CM + 边 + 视图）差异大，硬套会背上一堆用不着的字段 |
| D4 | 步骤的 `do` / `wait` 用什么形态 | 结构化对象；字符串写法只作展示 | 字符串迷你语言由 LLM 生成，校验、白名单、SVG 都要再解析一遍，出错面大 |
| D5 | 试编译在自愈环里的位置 | 作为异步任务；有博途则原生，否则离线并标注 `pending_native` | 原生编译是分钟级，不能卡在对话轮次里 |
| D6 | Agent 编排 | 手写状态机，不把 LangGraph 引入网关运行时 | 仓库现有的 HITL 就是“持久化提案 + 确认端点”；网关代码没有 import LangGraph，只有一个连向独立 researchos 运行时的 HTTP 客户端 |
| D7 | OPC UA 客户端放哪一层 | Python（`asyncua`），在网关侧做只读模块 | 不动 net481 工程；可用本地测试服务器做无硬件自动化测试；与可写的桥接进程天然隔离。文档原案是 C#，若团队有统一要求则改回 |
| D8 | `af-workspace` 的 Git 边界 | 独立仓库，不进产品仓 | 否则每次确认都会往产品仓提交生成物，还会触发产品仓的提交前扫描 |
| D9 | 未提交的 KUKA 批次去哪 | 单独提交为一个特性分支 | 它是 v3.0 的直接前身（W2–W6 的完成度记录就是现状基线），不该散落在工作树里 |

### 10.2 需要提供的输入

| # | 输入 | 用在哪 | 没有它会怎样 |
|---|---|---|---|
| I1 | 团队 AF 全局库：`.al19/.zal19` 或全量接口导出，尤其是伺服轴、视觉、拧紧、电爪 | 注册表定稿（M1-2） | 四范式里只有 `discrete` 能对上实库，其余三类的注册表只能先用占位 |
| I2 | 2–3 份真实 EPLAN 导出（IO 表、端子表、设备表）及期望的聚类结果 | EPLAN 解析（M2-6） | 只能按猜测的列名开发，10 秒 DoD 无法验 |
| I3 | 目标 TIA 工程路径与 CPU 型号；谁会同时打开博途 | G2、M1-9、M1-10 | 热同步无法实测 |
| I4 | OPC UA 服务器侧：实机 S7-1500（含许可）或 PLCSIM Advanced 的版本；安全策略与证书 | G3、M4 | M4 无法验收 |
| I5 | 20 条典型改逻辑指令及期望结果 | 评测集（M2-5） | 自拟的评测集可能不代表真实用法 |
| I6 | 确认目标博途版本就是 V19 | 全计划 | — |

### 10.3 已定事项（2026-11-26）

工程师答复后，下面几条有了结论，§10.1 和 §10.2 的对应条目以此为准。

| 条目 | 结论 |
|---|---|
| D1 命名与驱动库 | 不沿用本机 HR001 工程，按 v3.0 的命名重新设计驱动库 |
| I1 团队 AF 全局库 | 不再需要。注册表以新设计的驱动为准 |
| I3 博途环境 | 新建独立工程，V19。先用测试 CPU `6ES7 511-1AK01-0AB0`，工程师后续自行更换。Openness 访问已确认 |
| I6 TIA 版本 | V19，已确认 |
| IO 绑定 | 放到最后。工程师提供 PLC 变量表或 EPLAN 导出的 Excel、CSV |
| 首个落地对象 | KUKA 多工具作业单元。工艺规则与接口见 `docs/tool-cell/01-rules-and-interfaces.md` |
| 进度 2026-11-26 | 这个单元已由项目自己编出来：`af-workspace/` 的 YAML 经编译器生成 SCL，新建博途 V19 工程原生编译 0 错误，重开后再编译 0 错误 0 警告。只证明了能编译，没有在 PLC 或仿真上运行过 |

M1 里已经做到的：注册表、`STxx.yaml` 契约、发射器、命令行入口、离线原生构建（对应 M1-1、M1-2、M1-5、M1-8、M1-10）。
M1 里还没做的：图检查目前只查跳转目标和可达性，没有孤立步和 Kahn 归航（M1-4 的大部分）；没有块哈希差异和依赖闭包（M1-7）；常驻会话的按块热同步没有做，目前是每次新建工程（M1-9）。

工程记录在 `plc_project/docs/29-af-station-compiler.md`。

## 11. 下一步

2026-11-26 用首个真实需求试跑了一遍，碰到的问题和整理出的工作项见 [`af_plc_v3_0_next_steps.md`](./af_plc_v3_0_next_steps.md)，其中也有和本计划 M0–M4 的逐项对照。本周可动手的事以那份文档为准，下面这段保留作历史记录。

仍未定：D2、D3、D4、D5、D6、D7、D8、D9，以及 I4（OPC UA 环境）、I5（评测集）。

---

## 12. 首次编制时列的可动手事项（历史记录）

当时写的是“不依赖任何决策，今天就能动手”。其中第 3 项已不需要做（驱动库改为重新设计），其余已被第 11 节的下一步计划取代：

1. M0-2：修 legacy guard 的 CRLF 误报；定位 HR001 角色断言。
2. M0-3：依赖清单同步。
3. G1：离线解析 HR001 的 41 个 FB 接口，出注册表草稿。这件事不需要博途，也是 D1 的依据。
4. M0-4：把 `PLC_Openness_data/` 移出跟踪。
5. M0-5：`AGENTS.md` 合并稿。

需要你先表态才能动的：M0-1（KUKA 批次去留）、M1-1（等 D3）。
