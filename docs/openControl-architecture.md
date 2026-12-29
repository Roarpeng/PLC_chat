# openControl 架构设计基准（As-Is / Known Gaps / To-Be）

> **核心定位**：**openControl** 是面向工业自动化的**受控 AI + 声明式 AF 确定性控制工程平台**。它基于 `plc_project` 渐进演进，遵循 **Automation Framework（AF）分层语义、单向数据流与安全隔离契约**，面向 **`1 份逻辑蓝图 × N 份目标平台/硬件绑定 → N 个目标工程`** 模型，支持从同一份已验证工艺蓝图确定性导出 **西门子 TIA Portal V19（L2 原生 `.zap19`）** 与 **标准 CODESYS V3.5（L1 `PLCopen TC6 XML` + IEC 61131-3 ST）**。

> **文档诚实性约定（Honesty Contract）**：本文档作为仓库唯一架构基准，严格区分以下三类状态，绝不将未落地或局部实现的能力叙述为既成事实：
> - **As-Is（已落地现状）**：当前仓库代码已实际实现且可验证的行为。
> - **Known Gaps（已知边界与技术债）**：现状实现中存在的缺口、语义隐患或覆盖盲区。
> - **To-Be（演进目标）**：按 **P0 → P3** 路线图规划落地的架构与门禁目标。

---

## 1. 设计原则、工程红线与落地状态矩阵

1. **受控 AI，严禁直接写代码（No-Codegen Guard）**
   - LLM 仅负责自然语言工艺理解、点表/资料对齐、逐题 Gap 访谈，以及提出结构化 **AF 蓝图草案 / 增量 Patch 提案**。
   - 任何包含底层 PLC 代码片段或 XML 块定义的 AI 输出必须在网关与服务层硬拦截。
2. **签核与门禁不可跳过**
   - 工艺缺口未确认、静态拓扑校验失败、AF 结构门禁未通过时禁止交付。
   - 变更按语义分级（`SAFETY_CRITICAL` / `PROCESS_LOGIC` / `TIMING_ONLY`），安全关键变更需人工显式二次确认；下载到控制器始终需人工显式确认。
3. **安全边界绝对隔离（`AF-05` / `AF-16` / `CDS-08`）**
   - openControl **绝不生成或修改安全程序（F-PLC / Safety Task）**。
   - 标准程序仅允许只读访问安全交互接口（如 `DataFromSafety`），禁止反向写入。
4. **交付等级诚实声明（L1 vs L2）**
   - **L1（零依赖离线可导）**：生成完整多文件标准工程包（`PLCopen TC6 XML` + IEC 61131-3 `.st` + `GVL_IO.st` + 报警表 + `source-map.json` + SHA-256 清单 + 结构门禁报告），明确标注“待目标 IDE 导入编译”。
   - **L2（原生 IDE 编译归档）**：经独立 IDE 桥接器（如 [industrial/tia_openness_cli/](../plc_project/industrial/tia_openness_cli/src/TiaOpenness.Server/OpennessGuardrails.cs)）原生导入、编译零错误并导出归档（`.zap19` / 未来 `.projectarchive`），附带哈希回执。
5. **渐进演进，禁止推倒重来**
   - 以现有 [plc_engine/af/station/](../plc_project/plc_engine/af/station/emit.py)、[plc_engine/targets/](../plc_project/plc_engine/targets/__init__.py) 与 [gateway/app/](../plc_project/gateway/app/routers/station_workspace.py) 为唯一主干演进，不另起炉灶重写内核。

### 工程红线落地状态矩阵

| 工程红线 | 当前实现（As-Is） | 已知缺口（Known Gaps） | 加固目标（To-Be） |
|---|---|---|---|
| **No-Codegen Guard** | [blueprint_nl.py](../plc_project/gateway/app/services/plc/blueprint_nl.py) 与 [blueprint_intake.py](../plc_project/gateway/app/services/plc/blueprint_intake.py) 通过正则 `_CODEGEN_FORBIDDEN_RE` 拦截 `FUNCTION_BLOCK` / `END_FUNCTION_BLOCK` / `VAR_INPUT` / `VAR_OUTPUT` / `<SW.Blocks.` / `<?xml`。 | 属于黑名单正则拦截，漏拦 `PROGRAM`、`FUNCTION`、`DATA_BLOCK`、`VAR_GLOBAL` 及散落 ST 赋值语句，且两处重复定义。 | **P2**：升级为协议层 Structured Output 白名单领域 Patch DSL（如 `AddStep`/`UpdateGuard`/`ConnectPort`），正则仅作展示层最后兜底。 |
| **变更语义分级与签核** | [blueprint_projects.py](../plc_project/gateway/app/services/plc/blueprint_projects.py) 的 `_compute_graph_diff` 产出增删改字段清单与受影响工站/端口列表。 | **`SAFETY_CRITICAL` / `PROCESS_LOGIC` / `TIMING_ONLY` 分级逻辑尚未实现**，无安全关键变更独立签核拦截。 | **P0**：基于 `_compute_graph_diff` 落地风险分级器，凡触及 `guards`、安全信号、`tool.allow`、`stop_step`/`fault_step`、联锁链路或删步骤/设备，强制 `SAFETY_CRITICAL` 二次确认与审计票据。 |
| **硬件适配门禁（Hardware Fit）** | [fit_check.py](../plc_project/plc_engine/hardware/fit_check.py) 与 [opencontrol_extensions.py](../plc_project/gateway/app/routers/opencontrol_extensions.py) 提供控制器容量、IO 语法/冲突与安全通道检查 API 及前端面板。 | **仅作展示/查询，未接入编译或交付阻断链**；且 `get_project_hardware_profile` 默认预填 `%I0.0` 安全地址，导致 `H002_SAFETY_CHANNEL_UNBOUND` 默认直接放行。 | **P0**：移除默认伪安全地址（改为空值待绑定），并将 `H002` / `H004` / `H006` 错误级发现接入交付导出硬阻断。 |
| **安全边界隔离** | 编译器静态门禁已强制标准程序禁止写入 `DataFromSafety`（`AF-16` / `CDS-08`）；Openness 侧 [BlockService.cs](../plc_project/industrial/tia_openness_cli/src/TiaOpenness.Server/BlockService.cs) 的 `SclLooksLikeSafety` / `XmlLooksLikeSafety` 拒绝安全块导入。 | Openness 侧主要依赖块名/语言前缀启发式识别安全块。 | 结合硬件绑定清单中的安全通道与 F-CPU 声明做强校验，阻断越权地址与非安全通道映射。 |
| **下载确认与只读监控** | [runtime_debug.py](../plc_project/gateway/app/services/plc/runtime_debug.py) 强制 `confirm=true` + 交付票据消费；[opcua_monitor.py](../plc_project/gateway/app/services/plc/opcua_monitor.py) 为纯只读会话；[useRuntimeDebug.ts](../plc_project/frontend/src/state/useRuntimeDebug.ts) 校验 `spec_hash`/`job_id` 防版本错位。 | 无现场热修漂移校验；OPC UA 仅适配西门子 S7 节点格式。 | **P2**：下载前比对 `DIAG_DB.sBuildIdentity` 与块哈希做漂移阻断；抽象 `OpcUaAddressMapper` 支持 CODESYS 符号监控。 |

---

## 2. 端到端生命周期（五步工作台）与跨平台闭环现状

```text
① 需求与资料 (Intake & Gap Gate)
   自然语言工艺 / Excel·CSV·TIA PDF 点表 / DB 契约
   -> 逐题澄清访谈 (blueprint_intake.py) -> 受控 AF 蓝图草稿 (No-Codegen Guard)
        │
        ▼
② 逻辑蓝图与审查 (Blueprint & Review)
   统一工程总图 + 站内垂直 SFC + 常驻安全监视 Guards + 语义 Diff 审查
   -> 静态校验 (spec.py / graph.py) + 工位标准模板 (STD-REST / STD-P&P / STD-WORK)
        │
        ▼
③ 实体 IO 与通信绑定 (IO & Hardware Binding)
   逻辑信号 ↔ 物理地址 (%I/%Q) / 上位机 DB_Host / 硬件选型配置 (Hardware Profile)
   -> 冲突检测与绑定进度校验 (当前仍局部耦合于 cell.yaml，P1 彻底解耦至 bindings/*.yaml)
        │
        ▼
④ 验证与多平台确定性生成 (Verify & Deterministic Targets)
   目标选择: siemens (AF V3.0 -> TIA V19 L2) | codesys (AF -> CODESYS V3.5 L1)
   -> AF 结构门禁 (AF-01~AF-18 / CDS-01~CDS-10)
   -> 离线扫描回放 (replay.py) & 跨平台探针 (iron.py / verify.py)
   -> 产物包 + source-map.json + SHA-256 manifest.json
        │
        ▼
⑤ 调试运行与双向溯源 (Read-Only Runtime Debug)
   下载需人工显式确认 -> 只读 OPC UA 实时监控 (当前仅 Siemens 闭环)
   -> 蓝图步骤 ↔ 目标代码行 ↔ 物理端子双向溯源
```

### 跨平台闭环覆盖现状与现场调试约束

- **Siemens TIA V19（`siemens`）**：已打通 **① ~ ⑤** 全流程闭环（L2 `.zap19` 原生编译归档 + PLCSIM Advanced / 真机下载 + 只读 OPC UA 实时监控）。
- **标准 CODESYS V3.5（`codesys`）**：当前仅覆盖 **① ~ ④**（L1 `PLCopen TC6 XML` + `.st` 导出）；**第 ⑤ 步运行时监控尚未打通**（[opcua_monitor.py](../plc_project/gateway/app/services/plc/opcua_monitor.py) 硬编码西门子 `to_s7_node_id` 与 `ns=3`），规划于 **P2** 补齐。
- **现场调试漂移防护（To-Be）**：当前为“蓝图 → PLC”单向生成，尚无真机反比对机制；一旦现场工程师在 TIA Portal / CODESYS IDE 中在线热修程序，后续下载存在覆盖现场逻辑的风险。**P2** 须在第 ⑤ 步下载前引入基于 `DIAG_DB.sBuildIdentity` 与块哈希的**真机漂移检测（Drift Check）**，检测到不一致时阻断盲目覆盖并提示差异。

---

## 3. 核心编译架构演进（As-Is 现状 vs To-Be 真 `1 × N` 架构）

### 3.1 As-Is：当前代码的真实编译链路

当前工程仍以西门子 SCL 编译器为主干，CODESYS 后端实际为“先编西门子 SCL、再正则转译”的二级管道，且存在多套并行模型与进程级全局目标开关：

```text
cell.yaml (混有 profile.tia_version/cpu_type_id 与物理 IO address) + stations/*.yaml
   │
   ▼
Workspace (spec.py) ──► AfProjectIR (ir/model.py，仅摘要指纹，丢失表达式/动作/Guards)
   │                └──► Execution (targets/projection.py，并行只读投影)
   ▼
emit.py (Siemens AF V3.0 SCL 编译器，唯一逻辑代码生成器)
   ├──► [PLC_AF_TARGET=siemens] ──► .scl / OB XML / L2 tia_openness_cli (.zap19)
   └──► [PLC_AF_TARGET=codesys] ──► codesys/transpile.py (746行正则转译) ──► tc6_xml.py (L1)
```

- **主要技术债**：
  1. **目标切换依赖进程级环境变量 `PLC_AF_TARGET`**（见 [plc_engine/targets/__init__.py](../plc_project/plc_engine/targets/__init__.py)），在多项目并发的 FastAPI 网关中属于全局可变状态反模式。
  2. **`AfProjectIR` 并非编译器 IR**：[plc_engine/ir/model.py](../plc_project/plc_engine/ir/model.py) 中的 `IrStep` 仅保存 `has_wait: bool`、`has_do: bool` 等布尔摘要，丢弃了表达式树、跳转、Guards 与报警详情，当前仅用于计算 `ir_hash` 与点位容量检查。
  3. **驱动库绑定西门子源码**：[af-driver-registry.yaml](../af-workspace/af-driver-registry.yaml) 直接指向 `.scl` 文件，使 CODESYS 必须寄生于西门子 SCL 发射结果。

### 3.2 To-Be（P1 目标）：真正的 `1 份逻辑蓝图 × N 份硬件绑定`

1. **逻辑蓝图纯净化**：从 `cell.yaml` 剥离 `profile.tia_version`、`cpu_type_id` 以及所有物理地址 `address` / `tag_name`，保证逻辑蓝图与 `spec_hash` 对硬件选型完全正交。
2. **独立硬件绑定文件 `bindings/<binding_id>.yaml`**：每个项目可挂接多份绑定（如 `siemens-s7-1515f.yaml`、`codesys-ethercat.yaml`），统一承载：`controller_model_id`、目标后端（`siemens` / `codesys`）、物理 IO 地址映射、安全通道清单、多任务周期配置（如 `Task_Fast 2ms` + `Task_Main 10ms`）与 OPC UA 寻址参数。彻底废弃 `PLC_AF_TARGET`，按 `binding_id` 显式调用编译，支持单项目并行导出双平台产物。
3. **真 IR + 原生 AST Emitter**：将 `Execution`（`projection.py`）与 `AfProjectIR`（`ir/model.py`）收敛为包含完整类型化表达式树（复用 `expr.py`）、步序状态机、Guards、报警与设备调用的**唯一编译器 IR**；CODESYS 后端从正则转译升级为 `AfProjectIR → ST AST → IEC 61131-3 ST / TC6 XML`；驱动库按平台独立提供原生实现（`drivers/siemens/*.scl` 与 `drivers/codesys/*.st`），共享同一份 `af-driver-registry.yaml` 引脚契约。

---

## 4. Automation Framework 语义映射与扫描周期运行时契约

openControl 遵守的是 **AF 的分层语义与单向数据流契约**，而不是把西门子 OB 编号硬套到不支持 OB 的平台：

| AF 语义层 / 职责 | Siemens TIA Portal V19（`siemens`） | 标准 CODESYS V3.5（`codesys` L1） |
|---|---|---|
| **Global 数据与 IO 映像** | `00_Global`：`IoMapping` (FC)、`IoImage`、`Units`、`DB_Host`、`HmiControlInterface`、`Relations`、`Allocation` (DB) | `00_Global`：`GVL_IO`（唯一含 `AT %IX/%QX`）、`PRG_IoMapping`、`GVL_AF_Instances`、`IoImage` / `Units` / `DB_Host` / `HmiControlInterface` / `Relations` / `Allocation`（`qualified_only` GVL） |
| **Central Functions** | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (FC) + `OB1`/`OB100` | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (PRG) + `PRG_AF_Startup` + `PRG_AF_Main`（`Task_Main` `T#10ms`） |
| **Unit 单元层** | `02_Units/<Unit>`：`CallUnit` / `Alarms` / `Config` / `Ems` / `Init` + OB `[uu]00[t]` | `02_Units/<Unit>`：同名 FB / PRG / GVL，统一由 `PRG_AF_Main` 按 AF 顺序调度 |
| **EM 控制模块层** | `02_Units/<Unit>/<EM>`：`Sequence` / `CallEquipment` / `ControlNodes` / `Alarms` / `Init` + OB `[uu][ee][t]` | `02_Units/<Unit>/<EM>`：同名 FB / PRG / GVL（Sequence 禁碰 `%I/%Q` 与驱动实例） |
| **CM 驱动与类型库** | `99_Library`：`UDT_AF`、`AF_UnitModeStateManager`、`FB_AF_*`（`.scl`） | `99_Library`：`UDT_AF` DUTs、`AF_UnitModeStateManager`、`FB_AF_*`（标准 IEC ST）+ `AF_ReadSysTime` / `AF_DiffTime` |
| **定时器 / 位访问 / 时间** | `TON_TIME` / `TOF_TIME`、`DTL`、`B#16#`、`.%Xn`、`RD_SYS_T` / `T_DIFF` | `TON` / `TOF`、`DT`、`BYTE#16#`、位访问/掩码、标准 `DT` 辅助函数 |
| **交付格式与等级** | `.scl` + OB XML + `PLC_IO.xml` + `source-map.json` + **L2 `.zap19`** | **`project.xml`（PLCopen TC6 2.01）** + 分层 `.st` + `codesys-tasks.json` + `source-map.json` + `lint-report.json`（**L1**） |

### 必须修复与守住的 4 项运行时语义契约

1. **IO 读写与扫描周期契约（P0 修复项）**
   - 标准扫描顺序必须严格保持：**周期首读物理输入（`PRG_IoRead`） → `CentralFunctions` → `CallUnit` → `CallEquipment` → 周期尾写物理输出（`PRG_IoWrite`）**。
   - **现状缺陷（As-Is）**：当前 CODESYS 后端将读入与写出合并在 `IoMapping`（[transpile.py](../plc_project/plc_engine/targets/codesys/transpile.py)），且仅在 [frame.py](../plc_project/plc_engine/af/station/frame.py) 的 `CentralFunctions` 开头调用一次，导致本周期 `CallEquipment` 计算出的 `IoImage.Out.*` **延迟 1 个扫描周期**才刷新到 `GVL_IO`。P0 必须拆分为读/写两段并分别置于 `PRG_AF_Main` 首尾。
2. **确定性调度顺序契约（P0 修复项）**
   - `PRG_AF_Main` 调度 Unit 与 EM 必须按 `units` 的 **`(unit_index, em_index)` 显式拓扑顺序**生成。
   - **现状缺陷（As-Is）**：[transpile.py](../plc_project/plc_engine/targets/codesys/transpile.py) 当前使用实例名 `sorted(...)` 字母序拼接调用，遇到 `Unit10` 与 `Unit2` 或跨站顺序依赖时会破坏扫描序。
3. **位访问与系统时间原语契约（P0 修复项）**
   - 位访问转换必须区分右值读取与左值赋值，并覆盖 `BYTE` / `WORD` / `DWORD`（`.%X0` ~ `.%X31`）位宽。当前 `_BIT_ACCESS_RE` 仅匹配 `.%X[0-7]` 且统一替换为布尔比较表达式，遇到左值写位会破坏 ST 合法性、遇到高位会漏转触发 `CDS-01`。
   - `AF_ReadSysTime` 在 L1 中明确为占位函数（返回 `DT#1970-01-01-00:00:00`）；对依赖系统时间差的工程必须在导出报告与 UI 中发出强警告，并在 L2 绑定 `SysTimeRtc.SysTimeRtcHighResGet` 或 `CAA DTUtil`。
4. **跨生态范式与工艺覆盖边界**
   - **当前适用边界**：当前步序 DSL 面向离散装配、气缸/夹爪与多工站握手工艺（`STD-REST` / `STD-P&P` / `STD-WORK`）。连续闭环控制（PID）、多轴同步电子凸轮/插补、以及 `< 2ms` 高速中断任务分层属于 **P3** 扩展边界。
   - **生态习惯演进**：CODESYS 长期需兼容原生 IEC 61131-3 / OOP（`INTERFACE` / `METHOD`）与 PLCopen Motion 习惯，避免长期停留在西门子全局 DB 风格的手工复刻。

---

## 5. 双层质量门禁与真实校验边界（杜绝“验证剧场”）

### 5.1 静态结构门禁

1. **Siemens 侧（`AF-01 ~ AF-18`）**：见 [plc_engine/af/station/lint.py](../plc_project/plc_engine/af/station/lint.py)，每次编译强制运行，任一违例阻断产出。
2. **CODESYS V3.5 侧（`CDS-01 ~ CDS-10`）**：见 [plc_engine/targets/codesys/lint.py](../plc_project/plc_engine/targets/codesys/lint.py)，强制检查：
   - 零西门子方言残留（`S7_Optimized_Access`、`TON_TIME`、`B#16#`、`RD_SYS_T`、`T_DIFF`、`DTL`、`.%X`、`DATA_BLOCK`）；
   - 零 `#` 局部变量前缀与双引号块名泄漏；
   - ST 块结构配对平衡（`IF/END_IF`、`CASE/END_CASE`、`FUNCTION_BLOCK/END_FUNCTION_BLOCK` 等）；
   - 物理地址 `%I/%Q` 严格隔离于 `GVL_IO` / `IoMapping`；
   - AF 分层目录、`Task_Main` / `PRG_AF_Startup` 初始化链、Sequence 纯净性与 `DataFromSafety` 只读隔离；
   - `PLCopen TC6 XML 2.01` 合法性（命名空间、`coordinateInfo`、`dataTypes`、`pous`、`configurations`、`projectstructure`）。

### 5.2 离线验证器覆盖度诚实清单

| 验证组件 | 当前真实覆盖范围（As-Is） | 已知盲区（Known Gaps） | 演进要求 |
|---|---|---|---|
| `verify_tc6_cross_refs`<br>([codesys/verify.py](../plc_project/plc_engine/targets/codesys/verify.py)) | 校验 `project.xml` 全量 `dataType` / `pou` / `globalVars` 重名、`<derived>` 类型悬空引用、Task 引用的 `PROGRAM` 类型及 `ProjectStructure` 对象完整性。 | 仅校验结构与引用关系，不验证 ST 语句类型系统与语义。 | 保留为 L1 必过结构门禁。 |
| `verify_core_st_with_ironplc`<br>([codesys/verify.py](../plc_project/plc_engine/targets/codesys/verify.py)) | **仅抽取并编译 `AF_ReadSysTime.st` 与 `AF_DiffTime.st` 两个辅助函数**（`helpers_only`）。 | **未编译任何业务 `Sequence`、`CallEquipment`、`CallUnit`、`UDT`、`GVL` 或驱动块**；当前前端 [CodesysExportPanel.tsx](../plc_project/frontend/src/shell/CodesysExportPanel.tsx) 直接标绿展示易误导用户。 | **P0**：在 `manifest.json` 与前端 UI 中显式标出 `scope: "helpers_only"`，并推进全量纯 IEC ST 接入 IEC 61131-3 静态编译器（如 `RuSTy` / 扩展 `ironplcc`）。 |
| `targets/iron.py`<br>([iron.py](../plc_project/plc_engine/targets/iron.py)) | `predicate` 仅支持“恰好 2 个 `digital_sensor` `.Active` 的 `AND` 合取”；`handshake` 仅支持“无 IO、无设备、无 `guards`、无 `vars` 的纯布尔双站”。 | 执行的是临时拼装的独立探针 ST，**未执行实际交付代码**。 | 明确标注为受限子集语义探针，避免当作全工程仿真等价替代。 |
| `af/station/replay.py`<br>([replay.py](../plc_project/plc_engine/af/station/replay.py)) | 确定性推演 EM `Sequence` 步序、定时等待、端口握手与轨迹对比。 | **不推演 `AF_UnitModeStateManager`（PackML 模式与状态机）**，遇到 `reaction: stop / hold` 报警直接报不支持。 | **P2**：补齐 Unit 模式/状态机联合推演，覆盖 `Manual ↔ Production` 与 `Stopping/Holding/Aborting` 链路。 |

---

## 6. 仓库分层结构与模块治理

```text
openControl/ (仓库根目录)
├── af-workspace/                        # 参考工站工作区样例（KUKA 工具单元 YAML）
├── docs/
│   └── openControl-architecture.md      # 本文档（唯一架构基准：As-Is / Gaps / To-Be）
└── plc_project/
    ├── plc_engine/
    │   ├── ir/                          # 厂商无关 IR（model.py，当前为摘要模型，P1 升级为真编译器 IR）
    │   ├── hardware/                    # 控制器目录与硬件匹配检查（catalog.py / fit_check.py）
    │   ├── af/
    │   │   ├── flow_templates/          # 可扩展工位标准模板（STD-REST / STD-P&P / STD-WORK）
    │   │   ├── station/                 # AF 编译内核（spec / graph / emit / frame / sequence / lint / replay / source_map）
    │   │   └── methods/                 # 工程方法库（双路反馈、实例身份、任务恢复、共享资源）
    │   └── targets/
    │       ├── __init__.py              # 目标路由（当前读 PLC_AF_TARGET，P1 改为 binding_id 显式路由）
    │       ├── projection.py            # 厂商无关只读投影（Execution）
    │       ├── siemens.py               # Siemens AF V3.0 后端适配器
    │       ├── codesys/                 # 标准 CODESYS V3.5 L1 后端（transpile / tc6_xml / lint / verify）
    │       ├── iron.py                  # IronPLC 离线子集 ST 探针
    │       └── traces.py                # 扫描轨迹比对与 4 步握手审计
    ├── gateway/app/
    │   ├── routers/                     # station_workspace.py / opencontrol_extensions.py
    │   └── services/plc/                # FastAPI 业务层（blueprint_* / runtime_debug / opcua_monitor）
    ├── frontend/                        # React 19 + Vite + TypeScript 工作台（端口 5173）
    ├── industrial/tia_openness_cli/     # .NET TIA Portal V19 Openness 桥接（L2）
    ├── tools/                           # devctl.py / build_station_v19.py
    └── tests/                           # 单元、契约与跨平台目标测试
```

### 渐进演进下的模块治理规则

1. **领域模型收敛（4 → 2）**：当前仓库存在 `Workspace`（`spec.py`）、`Execution`（`projection.py`）、`AfProjectIR`（`ir/model.py`）与 `craft_draft`（网关会话草案）四套并行模型。P1 须将 `Execution` 与 `AfProjectIR` 合并为唯一的**只读编译器 IR**，网关层仅保留“草稿态（`craft_draft`）→ 校验编译态（`Workspace` + `AfProjectIR`）”两级边界。
2. **拆解超千行上帝文件**：按职责渐进拆分以下高耦合大文件，禁止继续向单文件堆叠新特性：
   - `gateway/app/services/plc/blueprint_projects.py`（> 2700 行）→ `project_store` / `proposal_engine` / `semantic_diff` / `export_orchestrator`
   - `gateway/app/services/plc/blueprint_synthesizer.py`（> 2500 行）& `blueprint_nl.py`（> 1400 行）
   - `plc_engine/af/station/spec.py`（> 1900 行）→ `schema_models` / `workspace_loader` / `ref_validator`
   - `plc_engine/af/station/frame.py`（> 1200 行）& `industrial/tia_openness_cli/.../BlockService.cs`（> 2400 行）

---

## 7. 目标切换与 CLI / API 用法

### As-Is（当前有效用法）

```powershell
cd plc_project

# 1. 默认 Siemens TIA V19 目标 (AF V3.0)
$env:PLC_AF_TARGET = "siemens"
uv run python -m plc_engine.af.station ../af-workspace

# 2. 标准 CODESYS V3.5 L1 目标 (PLCopen TC6 XML + IEC 61131-3 ST)
uv run python -c "from pathlib import Path; from plc_engine.af.station.spec import Workspace; from plc_engine.targets.codesys import build_to_workspace; build_to_workspace(Workspace(Path('../af-workspace')))"
```

在当前网关预览中也可通过环境变量 `PLC_AF_TARGET=codesys`（兼容别名 `codesys_v3` / `codesys_v35`）切换后端；前端交付面板已提供 `CODESYS V3.5 (L1)` 独立导出入口（见 [CodesysExportPanel.tsx](../plc_project/frontend/src/shell/CodesysExportPanel.tsx)）。

### To-Be（P1 目标用法）

- 废弃进程级环境变量 `PLC_AF_TARGET`，改为按绑定标识显式编译与导出：
  - CLI：`uv run python -m plc_engine.af.station ../af-workspace --binding codesys-ethercat`
  - API：`/api/v1/plc/af-workspace/projects/{project_id}/export?binding_id=<binding_id>`，支持同一项目在不修改环境变量的情况下并行导出 Siemens L2 与 CODESYS L1。

---

## 8. 分阶段演进路线（P0 → P3 可验收里程碑）

| 阶段 | 核心目标 | 关键交付物与验收标准 |
|---|---|---|
| **P0：止血与诚实门禁** | 消除语义 Bug、停止“验证剧场”、落地已声明红线 | 1. CODESYS `IoMapping` 拆分为 `PRG_IoRead`（周期首）与 `PRG_IoWrite`（周期尾），消除 1-scan 输出延迟；<br>2. `PRG_AF_Main` 改为按 `(unit_index, em_index)` 调度，修复 `.%X` 读写位访问；<br>3. `manifest.json` 与 `CodesysExportPanel` 诚实标注 `ironplc.scope = "helpers_only"`，并接入全量纯 ST 静态编译检查；<br>4. 落地 `SAFETY_CRITICAL` / `PROCESS_LOGIC` / `TIMING_ONLY` 语义风险分级器与二次确认；<br>5. 移除默认 `%I0.0` 伪安全地址，将 `check_hardware_fit` error 级问题接入交付硬阻断。 |
| **P1：真 `1 × N` 厂商无关架构** | 逻辑蓝图与硬件绑定解耦，淘汰正则转译 | 1. `cell.yaml` 移除控制器型号与物理地址，引入 `bindings/<binding_id>.yaml`；<br>2. 废弃 `PLC_AF_TARGET`，支持多绑定并发导出；<br>3. 合并 `Execution` 与 `AfProjectIR` 为完整编译器 IR，CODESYS 改为 `IR → ST AST` 原生生成；<br>4. 驱动库拆分为 `drivers/siemens/*.scl` 与 `drivers/codesys/*.st`。 |
| **P2：现场闭环与工程治理** | 打通 CODESYS 调试闭环，防现场漂移，拆解上帝文件 | 1. No-Codegen 升级为协议层白名单领域 Patch DSL；<br>2. `replay.py` 补齐 `AF_UnitModeStateManager`（PackML）联合推演；<br>3. `opcua_monitor.py` 抽象 `OpcUaAddressMapper` 支持 CODESYS 实时监控；<br>4. 基于 `DIAG_DB.sBuildIdentity` 与块哈希落地下载前真机漂移检测；<br>5. 完成 `blueprint_projects.py` / `spec.py` / `frame.py` 等大文件模块化拆分。 |
| **P3：L2 原生生态与复杂工艺** | 从 L1 跨向原生编译归档，扩展复杂控制域 | 1. 落地 `codesys_script_cli`（调用本机 CODESYS Scripting Engine）实现 `.projectarchive` **L2** 原生编译回执；<br>2. 扩展汇川 InoProShop / 倍福 TwinCAT 3 后端适配；<br>3. 探索 PID 连续控制、多轴 PLCopen Motion 与多周期任务（`Task_Fast` / `Task_Main`）一等公民建模。 |
