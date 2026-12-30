# openControl 技术架构与实现约束

[产品基线](v1/PRD.md) 决定范围，[ADR-0001](adr/0001-machine-model.md) 记录架构取舍，[验收清单](v1/ACCEPTANCE.md) 规定证据。本文保留实现边界和查找入口。下列约束是设计与评审要求，是否已经满足要以对应版本验证为准。

## 1. 从工程事实到运行观测

| 环节 | 现有实现入口 | 必须核对 |
|---|---|---|
| 理解与编辑 | [访谈](../plc_project/gateway/app/services/plc/blueprint_intake.py)、[草稿](../plc_project/gateway/app/services/plc/craft/model.py)、[工程版本](../plc_project/gateway/app/services/plc/blueprint_projects.py) | 保持稳定身份、来源、确认状态与版本。区分假设性推演和已确认要求。 |
| 结构化编译 | [工艺编译](../plc_project/gateway/app/services/plc/craft/compiler.py)、[AF 模型](../plc_project/plc_engine/af/station/schema_models.py)、[驱动定义](../plc_project/plc_engine/af/station/drivers/af-driver-registry.yaml) | 同一业务任务参数贯穿各层。按选定设备接口生成，模板不决定现场行为。AF 层级由实现处理。 |
| 生成和回放 | [生成器](../plc_project/plc_engine/af/station/emit.py)、[回放](../plc_project/plc_engine/af/station/replay.py)、[目标适配](../plc_project/plc_engine/targets/) | 共用已确认的控制语义。外部设备反馈独立输入。跨任务状态和持续功能不随步序结束消失。 |
| 绑定和构建 | [绑定](../plc_project/gateway/app/services/plc/blueprint_bindings.py)、[V19 离线构建](../plc_project/tools/build_station_v19.py) | 核对地址、类型、重叠、目标硬件与能力限制。缺失绑定可继续设计，交付必须明确列出缺口。 |
| 调试 | [监控映射](../plc_project/plc_engine/af/station/monitor_map.py)、[运行核验](../plc_project/gateway/app/services/plc/runtime_evidence.py)、[诊断](../plc_project/gateway/app/services/plc/runtime_debug.py) | 核对项目、构建、端点、运行标识与心跳。缺测、过期、断连或版本不符时禁止可信高亮。 |

## 2. 工程边界

- AI 通过结构化变更表达意图。网关和服务层不得将模型直接提供的 SCL、LAD、XML 当作可执行工程提交，目标代码交给确定性生成器。
- 保留语义变更分级和签核。安全关键变更需显式二次确认。实际动作、时序、联锁、异常和对外行为必须由负责人确认。未确认的行为或未通过的结构校验不能标为已验收。
- 保留 AF-05、AF-16、CDS-08 等隔离约束。不生成或修改 F-PLC / Safety Task。标准程序只读安全交互接口，禁止反向写入。
- V1 联机只读。既有下载预检或二次确认不能视为 V1 的写入许可。对外部修改的检测能力以实际证据为准，标识匹配不能证明每个程序块都没有变化。
- 保持现有目标适配和测试。涉及大文件时按本次功能拆出最小可测边界，不为整理层级另建整套内核。

## 3. AF 后端技术参考

以下是目标映射参考，不能据此判定某个项目已通过原生编译或已联机。

| AF 语义层 / 职责 | Siemens TIA Portal V19（`siemens`） | 标准 CODESYS V3.5（`codesys` L1） |
|---|---|---|
| **Global 数据与 IO 映像** | `00_Global`：`IoMapping` (FC)、`IoImage`、`Units`、`DB_Host`、`HmiControlInterface`、`Relations`、`Allocation` (DB) | `00_Global`：`GVL_IO`（唯一含 `AT %IX/%QX`）、`PRG_IoMapping`、`GVL_AF_Instances`、`IoImage` / `Units` / `DB_Host` / `HmiControlInterface` / `Relations` / `Allocation`（`qualified_only` GVL） |
| **Central Functions** | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (FC) + `OB1`/`OB100` | `01_CentralFunctions`：`CentralFunctions` (FB) + `CentralFunctions_Init` (PRG) + `PRG_AF_Startup` + `PRG_AF_Main`（`Task_Main` `T#10ms`） |
| **Unit 单元层** | `02_Units/<Unit>`：`CallUnit` / `Alarms` / `Config` / `Ems` / `Init` + OB `[uu]00[t]` | `02_Units/<Unit>`：同名 FB / PRG / GVL，统一由 `PRG_AF_Main` 按 AF 顺序调度 |
| **EM 控制模块层** | `02_Units/<Unit>/<EM>`：`Sequence` / `CallEquipment` / `ControlNodes` / `Alarms` / `Init` + OB `[uu][ee][t]` | `02_Units/<Unit>/<EM>`：同名 FB / PRG / GVL（Sequence 禁碰 `%I/%Q` 与驱动实例） |
| **CM 驱动与类型库** | `99_Library`：`UDT_AF`、`AF_UnitModeStateManager`、`FB_AF_*`（`.scl`） | `99_Library`：`UDT_AF` DUTs、`AF_UnitModeStateManager`、`FB_AF_*`（标准 IEC ST）+ `AF_ReadSysTime` / `AF_DiffTime` |
| **定时器 / 位访问 / 时间** | `TON_TIME` / `TOF_TIME`、`DTL`、`B#16#`、`.%Xn`、`RD_SYS_T` / `T_DIFF` | `TON` / `TOF`、`DT`、`BYTE#16#`、位访问/掩码、标准 `DT` 辅助函数 |
| **交付格式与等级** | `.scl` + OB XML + `PLC_IO.xml` + `source-map.json` + **L2 `.zap19`** | **`project.xml`（PLCopen TC6 2.01）** + 分层 `.st` + `codesys-tasks.json` + `source-map.json` + `lint-report.json`（**L1**） |

### 扫描与交付约束

- 复核周期首读、逻辑调用、周期尾写的先后顺序。按显式 Unit 和 EM 顺序调度，防止目标转换出现一扫描延迟。
- 位读与写、数据位宽、定时器、时钟来源和初始化要在对应目标核对。时间占位值不得作为真实时长证据。
- L1 仅表示离线导出。L2 需要原生 IDE 构建和归档证据。V19 首版还须恢复重开、复编并核对来源。两级都不等于现场验收。
- 静态检查、模型回放、原生编译、生成程序执行和现场采样分别记录。报告验证范围、已跳过项与不可观测区间。

## 4. 静态检查参考

1. **Siemens 侧（`AF-01 ~ AF-18`）**：见 [plc_engine/af/station/lint.py](../plc_project/plc_engine/af/station/lint.py)，每次编译强制运行，任一违例阻断产出。
2. **CODESYS V3.5 侧（`CDS-01 ~ CDS-10`）**：见 [plc_engine/targets/codesys/lint.py](../plc_project/plc_engine/targets/codesys/lint.py)，强制检查：
   - 零西门子方言残留（`S7_Optimized_Access`、`TON_TIME`、`B#16#`、`RD_SYS_T`、`T_DIFF`、`DTL`、`.%X`、`DATA_BLOCK`）；
   - 零 `#` 局部变量前缀与双引号块名泄漏；
   - ST 块结构配对平衡（`IF/END_IF`、`CASE/END_CASE`、`FUNCTION_BLOCK/END_FUNCTION_BLOCK` 等）；
   - 物理地址 `%I/%Q` 严格隔离于 `GVL_IO` / `IoMapping`；
   - AF 分层目录、`Task_Main` / `PRG_AF_Startup` 初始化链、Sequence 纯净性与 `DataFromSafety` 只读隔离；
   - `PLCopen TC6 XML 2.01` 合法性（命名空间、`coordinateInfo`、`dataTypes`、`pous`、`configurations`、`projectstructure`）。

## 5. 现有工作区离线命令


```powershell
cd plc_project

# 1. 默认 Siemens TIA V19 目标 (AF V3.0)
$env:PLC_AF_TARGET = "siemens"
uv run python -m plc_engine.af.station ../af-workspace

# 2. 标准 CODESYS V3.5 L1 目标 (PLCopen TC6 XML + IEC 61131-3 ST)
uv run python -c "from pathlib import Path; from plc_engine.af.station.spec import Workspace; from plc_engine.targets.codesys import build_to_workspace; build_to_workspace(Workspace(Path('../af-workspace')))"
```

在当前网关预览中也可通过环境变量 `PLC_AF_TARGET=codesys`（兼容别名 `codesys_v3` / `codesys_v35`）切换后端；前端交付面板已提供 `CODESYS V3.5 (L1)` 独立导出入口（见 [CodesysExportPanel.tsx](../plc_project/frontend/src/shell/CodesysExportPanel.tsx)）。
