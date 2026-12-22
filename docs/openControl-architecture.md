# openControl 架构设计定稿（基于 `plc_project` 渐进演进）

> **核心定位**：**openControl** 是面向工业自动化的**厂商无关控制工程平台**。它遵守 **Automation Framework（AF）分层语义与安全隔离架构**，以 **`1 份逻辑蓝图 × N 份目标平台/硬件绑定 → N 个目标工程`** 为核心模型，支持从同一份已验证蓝图确定性导出 **西门子 TIA Portal V19（L2 原生 `.zap19`）** 与 **标准 CODESYS V3.5（L1 `PLCopen TC6 XML` + IEC 61131-3 ST）**。

---

## 1. 设计原则与工程红线

1. **受控 AI，严禁直接写代码（No-Codegen Guard）**
   - LLM 仅负责自然语言工艺理解、点表/资料对齐、逐题 Gap 访谈，以及提出结构化 **AF 蓝图草案 / 增量 Patch 提案**。
   - 任何包含 `FUNCTION_BLOCK` / `VAR_INPUT` / `<SW.Blocks.` / `<?xml` 等代码片段的 AI 输出在网关与服务层硬拦截。
2. **签核与门禁不可跳过**
   - 工艺缺口未确认、静态拓扑校验失败、AF 结构检查未通过时禁止交付。
   - 变更按语义分级（`SAFETY_CRITICAL` / `PROCESS_LOGIC` / `TIMING_ONLY`），安全关键变更需人工显式确认；下载到控制器始终需人工显式确认。
3. **安全边界绝对隔离（`AF-05` / `AF-16`）**
   - openControl **绝不生成或修改安全程序（F-PLC / Safety Task）**。
   - 标准程序仅允许只读访问安全交互接口（如 `DataFromSafety`），禁止反向写入。
4. **交付等级诚实声明（L1 vs L2）**
   - **L1（零依赖离线可导）**：生成完整多文件标准工程包（`PLCopen TC6 XML` + IEC 61131-3 `.st` + `GVL_IO.st` + 报警表 + `source-map.json` + SHA-256 清单 + 结构门禁报告），明确标注“待目标 IDE 导入编译”。
   - **L2（原生 IDE 编译归档）**：经独立 IDE 桥接器（如 `industrial/tia_openness_cli/`）原生导入、编译零错误并导出归档（`.zap19` / 未来 `.projectarchive`），附带哈希回执。
5. **渐进演进，禁止推倒重来**
   - 以现有 `plc_project/plc_engine/af/station/`、`plc_project/plc_engine/targets/` 与 `plc_project/gateway/` 为唯一主干演进，不另起炉灶重写 `backend/plc_core`。

---

## 2. 端到端生命周期（五步工作台）

```text
① 需求与资料 (Intake & Gap Gate)
   自然语言工艺 / Excel·CSV·TIA PDF 点表 / DB 契约
   -> 逐题或并行澄清访谈 -> 受控 AF 蓝图草稿 (No-Codegen Guard)
        │
        ▼
② 逻辑蓝图与审查 (Blueprint & Review)
   统一工程总图 + 站内垂直 SFC + 常驻安全监视 Guards + 语义 Diff 审查
   -> 静态校验 (spec/graph) + 工位标准模板 (STD-REST / STD-P&P / STD-WORK)
        │
        ▼
③ 实体 IO 与通信绑定 (IO & Hardware Binding)
   逻辑信号 ↔ 物理地址 (%I/%Q) / 上位机 DB_Host / 博途 DB 契约
   -> 冲突检测与绑定进度校验 (硬件绑定与逻辑蓝图解耦)
        │
        ▼
④ 验证与多平台确定性生成 (Verify & Deterministic Targets)
   目标选择: siemens (AF V3.0 -> TIA V19 L2) | codesys (AF -> CODESYS V3.5 L1)
   -> AF 结构门禁 (AF-01~AF-18 / CDS-01~CDS-10)
   -> 离线扫描回放 (replay.py) & 跨平台语义探针 (iron.py)
   -> 产物包 + source-map.json + SHA-256 manifest.json
        │
        ▼
⑤ 调试运行与双向溯源 (Read-Only Runtime Debug)
   下载需人工显式确认 -> 只读 OPC UA 实时监控
   -> 蓝图步骤 ↔ 目标代码行 ↔ 物理端子双向溯源
```

---

## 3. Automation Framework 语义映射（TIA Portal vs 标准 CODESYS V3.5）

openControl 遵守的是 **AF 的分层语义与单向数据流契约**，而不是把西门子 OB 编号硬套到不支持 OB 的平台：

| AF 语义层 / 职责 | Siemens TIA Portal V19（`siemens`） | 标准 CODESYS V3.5（`codesys` L1） |
|---|---|---|
| **Global 数据与 IO 映像** | `00_Global`：`IoMapping` (FC)、`IoImage`、`Units`、`DB_Host`、`HmiControlInterface`、`Relations`、`Allocation` (DB) | `00_Global`：`GVL_IO`（唯一含 `AT %IX/%QX`）、`PRG_IoMapping`、`IoImage` / `Units` / `DB_Host` / `HmiControlInterface` / `Relations` / `Allocation`（`qualified_only` GVL） |
| **Central Functions** | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (FC) + `OB1`/`OB100` | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (PRG) + `PRG_AF_Startup` + `PRG_AF_Main`（`Task_Main` `T#10ms`） |
| **Unit 单元层** | `02_Units/<Unit>`：`CallUnit` / `Alarms` / `Config` / `Ems` / `Init` + OB `[uu]00[t]` | `02_Units/<Unit>`：同名 FB / PRG / GVL，统一由 `PRG_AF_Main` 按 AF 顺序调度 |
| **EM 控制模块层** | `02_Units/<Unit>/<EM>`：`Sequence` / `CallEquipment` / `ControlNodes` / `Alarms` / `Init` + OB `[uu][ee][t]` | `02_Units/<Unit>/<EM>`：同名 FB / PRG / GVL（Sequence 禁碰 `%I/%Q` 与驱动实例） |
| **CM 驱动与类型库** | `99_Library`：`UDT_AF`、`AF_UnitModeStateManager`、`FB_AF_*`（`.scl`） | `99_Library`：`UDT_AF` DUTs、`AF_UnitModeStateManager`、`FB_AF_*`（标准 IEC ST）+ `AF_ReadSysTime` / `AF_DiffTime` |
| **定时器 / 位访问 / 时间** | `TON_TIME` / `TOF_TIME`、`DTL`、`B#16#`、`.%Xn`、`RD_SYS_T` / `T_DIFF` | `TON` / `TOF`、`DT`、`BYTE#16#`、位掩码 `(x AND BYTE#16#..) <> 0`、标准 `DT` 辅助函数 |
| **交付格式与等级** | `.scl` + OB XML + `PLC_IO.xml` + `source-map.json` + **L2 `.zap19`** | **`project.xml`（PLCopen TC6 2.01）** + 分层 `.st` + `codesys-tasks.json` + `source-map.json` + `lint-report.json`（**L1**） |

---

## 4. 仓库分层结构

```text
openControl/ (本地工作目录)
├── af-workspace/                  # 参考工站工作区样例（KUKA 工具单元 YAML）
├── docs/
│   └── openControl-architecture.md # 本文档（唯一架构基准）
└── plc_project/
    ├── plc_engine/
    │   ├── af/
    │   │   ├── flow_templates/    # 可扩展工位标准模板（STD-REST / STD-P&P / STD-WORK）
    │   │   ├── station/           # AF 编译器内核（spec / graph / emit / frame / sequence / lint / replay / source_map）
    │   │   └── methods/           # 工程方法库（双路反馈、实例身份、任务恢复、共享资源）
    │   └── targets/
    │       ├── projection.py      # 厂商无关只读投影
    │       ├── siemens.py         # Siemens AF V3.0 后端适配器
    │       ├── codesys/           # 标准 CODESYS V3.5 L1 后端（transpile / tc6_xml / lint）
    │       ├── iron.py            # IronPLC 离线 ST 扫描探针
    │       └── traces.py          # 扫描轨迹比对与 4 步握手审计
    ├── gateway/app/               # FastAPI 薄网关（端口 8000，含 AI 禁写代码拦截）
    ├── frontend/                  # React 19 + Vite + TypeScript 工作台（端口 5173）
    ├── industrial/tia_openness_cli/ # .NET TIA Portal V19 Openness 桥接（L2）
    ├── tools/                     # devctl.py / build_station_v19.py
    └── tests/                     # 单元、契约与跨平台目标测试
```

---

## 5. 双层质量门禁

1. **Siemens 侧（`AF-01 ~ AF-18`）**：见 [lint.py](../plc_project/plc_engine/af/station/lint.py)，每次编译强制运行，任一违例阻断产出。
2. **CODESYS V3.5 侧（`CDS-01 ~ CDS-10`）**：见 [plc_project/plc_engine/targets/codesys/lint.py](../plc_project/plc_engine/targets/codesys/lint.py)，强制检查：
   - 零西门子方言残留（`S7_Optimized_Access`、`TON_TIME`、`B#16#`、`RD_SYS_T`、`T_DIFF`、`DTL`、`.%X`、`DATA_BLOCK`）；
   - 零 `#` 局部变量前缀与双引号块名泄漏；
   - ST 块结构配对平衡（`IF/END_IF`、`CASE/END_CASE`、`FUNCTION_BLOCK/END_FUNCTION_BLOCK` 等）；
   - 物理地址 `%I/%Q` 严格隔离于 `GVL_IO` / `IoMapping`；
   - AF 分层目录、`Task_Main` / `PRG_AF_Startup` 初始化链、Sequence 纯净性与 `DataFromSafety` 只读隔离；
   - `PLCopen TC6 XML 2.01` 合法性（命名空间、`coordinateInfo`、`dataTypes`、`pous`、`configurations`、`projectstructure`）。

---

## 6. 目标切换与 CLI 用法

```powershell
cd plc_project

# 1. 默认 Siemens TIA V19 目标 (AF V3.0)
$env:PLC_AF_TARGET = "siemens"
uv run python -m plc_engine.af.station ../af-workspace

# 2. 标准 CODESYS V3.5 L1 目标 (PLCopen TC6 XML + IEC 61131-3 ST)
uv run python -c "from pathlib import Path; from plc_engine.af.station.spec import Workspace; from plc_engine.targets.codesys import build_to_workspace; build_to_workspace(Workspace(Path('../af-workspace')))"
```

也可以在网关预览中设置环境变量 `PLC_AF_TARGET=codesys`（兼容别名 `codesys_v3` / `codesys_v35`）。

---

## 7. 后续演进路线

- **Phase 1（已完成）**：统一品牌 `openControl`；合并并清理误导性旧文档；落地标准 CODESYS V3.5 **L1** 后端与 `CDS-01 ~ CDS-10` 门禁。
- **Phase 2（建议）**：将 `plc_engine/af/station/` 中的硬件绑定与 `Hardware Profile` 目录（S7-1500/1515F、通用 CODESYS V3.5 PLC）显式产品化，提供前端一键切换与双平台并行导出 UI。
- **Phase 3（可选）**：对标 `tia_openness_cli`，增加独立 `codesys_script_cli`（调用本机 CODESYS Scripting Engine），升级为 **L2 `.projectarchive`** 原生编译回执。
- **Phase 4（可选）**：拓展衍生生态方言（如汇川 InoProShop、倍福 TwinCAT 3）及现场只读监控适配。
