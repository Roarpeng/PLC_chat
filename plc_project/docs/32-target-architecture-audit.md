# 目标架构收敛审计与闭环验证（2026-12-08）

本文保留 12 月 8–9 日的实现与验证证据。按[设备蓝图需求](../../docs/af_plc_blueprint_requirements.html)复核时，需区分以下范围。

- 编号检查覆盖已声明的非空编号。旧项目可能缺编号、位置或组合设备内的传感器明细。
- 合成器中的 `_placeholder_service` 可在未识别出服务时生成 500 ms 的占位节拍。评审时需明确区分占位和已确认的完成条件。
- 本地监控环回能验证变量解析与状态显示。运行程序与蓝图版本一致性、真实动作和机械干涉另需证据。

---

## 1. 两层节点模型与物理驱动唯一 ID

| 目标要求 | 当前架构与实现位置 | 硬门禁 / 验收方式 |
| :--- | :--- | :--- |
| **逻辑节点（`role: "process"`）只串联/调度物理工位，不直接操作底层现场设备/IO** | `plc_engine/af/station/spec.py` `_check_process_stations` 拦截 `digital_sensor` / `actuator_*` / `tool` 等物理设备及 `%I`/`%Q` 信号（仅允许 `@DB_*` 通讯类作业，如 `robot_job`）；前端 `BlueprintWorkspace.tsx` `resolveQuickAddState` 默认把快捷添加定位到非 `process` 的物理工位 | `SpecError("process_owns_device")`；`plc_engine/af/station/lint.py` 规则 `AF-17` 拦截调度工站写 `"IoImage".Out` 或实例化底层现场驱动块 |
| **物理工位内逻辑封装本工位设备与步序** | 每台物理工位拥有独立步序、端口及 `ST` 实例展开（`ST01`/`ST02` 共用步序模板与端口，各自拥有独立 `ControlNodes` 与信号接线） | `tests/unit/test_af_station_types.py` |
| **相同元器件共用只读标准驱动 FB，每个实例带全局唯一 `device_id` 与 `location` 以便故障物理定位** | `plc_engine/af/station/drivers/FB_AF_*.scl` 与 `UDT_AF.scl` 保持只读共用；`spec.py` 支持设备与工位实例级 `device_id`、`location`、`component`；`blueprint_synthesizer.py` 自动分配并校验唯一 ID；信息贯通至 `cells.json`、`alarms.json`、`source-map.json`、`CallEquipment` 注释与 `monitor_map.json` 的 `deviceIndex` | 全局格式与大小写无关查重 `invalid_device_id` / `duplicate_device_id`；`lint.py` 规则 `AF-18` |

---

## 2. 严禁 AI 直接生成 PLC 代码的硬边界

- **AI 职责隔离**：`gateway/app/services/plc/blueprint_nl.py` 与 `blueprint_synthesizer.py` 只协助工程师将自然语言澄清/编辑为结构化蓝图 YAML/JSON（`Workspace` 模型），并主动拒绝包含裸 `FUNCTION_BLOCK` / `VAR_INPUT` / XML 块源码的输出。
- **确定性编译链路**：所有 SCL / OB / DB / TagTable / 博途工程产物均由后端确定性编译器 `plc_engine/af/station/`（`spec` → `sequence` → `frame` → `emit` → `lint` → `build`）和 `TiaOpenness.Server` 生成，不依赖大模型直出代码。
- **网关写码门禁**：
  - `gateway/app/config.py` 新增配置 `RESEARCHOS_ALLOW_LEGACY_AI_CODEGEN`（默认 `false`）。
  - `gateway/app/main.py` 挂载中间件 `block_legacy_ai_codegen`：在不修改 38 个存量冻结文件（含旧版路由文件）的前提下，默认对 `POST /api/v1/plc/canvas/chat-ops` 与 `POST /api/v1/plc/canvas/fix-loop` 返回 `HTTP 403`（`{"error": "ai_codegen_forbidden", ...}`）。
- **前端存量回退清理**：`frontend/src/shell/BlueprintWorkspace.tsx` 移除对 `createCanvasProject` 及 `/api/v1/plc/canvas/projects` 的旧链路回退调用。

---

## 3. 在线下载与只读 OPC UA 调试闭环（状态 / 阻塞 / 故障物理定位）

- **人工确认下载**：`POST /api/v1/plc/af-runtime/projects/{project_id}/download` 强制校验 `confirm=true`（否则返回 `HTTP 409 confirm_required`），经 `TiaOpenness.Server` 打开→软件编译→硬件编译检查→下载→开启不安全/匿名只读开发配置→关闭工程，不残留 `.ap19` 文件锁。
- **只读 OPC UA 实时监控（无变量写/强置入口）**：
  - `opcua_monitor.py` 修复 `asyncua 2.1` 节点属性读写与自取消重连缺陷；优先匹配 `simatic-s7-opcua` 命名空间（`ns=3`），支持 S7 规范引号路径 `to_s7_node_id(path)` 与裸路径回退、订阅断线保活恢复（`_keep_alive`）。
  - **实时状态**：按工站聚合当前步、步状态、Unit 模式与 PackML 状态。
  - **阻塞诊断**：`runtime_expressions.py` 与 `runtime_debug.py` 区分 `blocked`（条件明确为假，`blockedBy` 返回变量值、`expected`、`deviceId`、`location` 与提供者反查引用）与 `waitUnknown`（`missingVariables` 明确缺失点位）。
  - **故障物理定位**：`monitor_map.py` 与 `runtime_debug.station_state` 将首出报警 `(stationNo, componentNo, problemNo)` 翻译为 `resolvedAlarm`，直接给出 `[deviceId @ physicalLocation] 工站名 · 步号 · 元件 / 问题`，前端画布与运行面板同步高亮定位。

---

## 4. 验证矩阵与宿主环境说明

| 验证维度 | 覆盖范围与结果 | 说明 |
| :--- | :--- | :--- |
| **冻结基线、架构治理与 AI 禁生成代码守卫** | `test_greenfield_legacy_guard.py`、`test_arch_governance.py`、`test_ai_no_codegen_guard.py` 全部通过 | 38 个冻结文件零改动，旧 AI 写码端点默认返回 403 |
| **AF 编译、类型展开、ID 查重、契约与回放** | `test_af_station_*`、`tests/contracts` 全部通过 | `af-workspace/generated/` 除 `manifest.json`（新增 `AF-17`/`AF-18` 元数据）外逐字节兼容 |
| **OPC UA 闭环与表达式/状态诊断** | `test_runtime_debug.py` + `test_opcua_loopback_e2e.py` 全部通过 | 通过本地真实 `asyncua.Server`（`ns=2` decoy + `ns=3 simatic-s7-opcua`、S7 引号 NodeId）完成订阅、2.3s 保活、阻塞追踪与 `ST02-YV01` 故障物理定位实测 |
| **C# `TiaOpenness.Server`** | `dotnet test` + Release 编译 0 错误 | 已编译最新 Release 二进制 |
| **前端构建与单元测试** | `npm run build` (`tsc -b && vite build`) + `vitest run` 全部通过 | 覆盖调度节点防错、重复设备 ID 拦截、数值型错误兼容、`resolvedAlarm` 渲染 |

> **宿主仿真环境记录**　此前使用 TIA Portal V19 与 PLCSIM Advanced 8.0 下载时，S7/SZL 通信协商期间连接被复位。具体原因尚未证实，见[工作台验收记录 §1.6](30-blueprint-workbench.md)。本地 `asyncua.Server` 环回与 PLC 实机下载分开验收。

---

## 5. 多轮 LLM 工艺引导与蓝图修改理解门禁（2026-12-09）

为解决「新建项目首句不完整、直接猜着生成」与「蓝图内 NL 修改被正则抢跑吞掉语义」的问题，全栈补齐以下三项能力（仍严格遵守 **AI 严禁直出 SCL/LAD/XML 代码**）：

1. **LLM 配置透明化与未配置阻断指引**：
   - `llm_explain.py` `llm_settings()` 同步探测进程与 Windows 注册表持久环境变量（`DEEPSEEK_API_KEY` 与 `PLC_LLM_*`）；`station_workspace.py` 新增 `GET /api/v1/plc/af-workspace/llm/status`。
   - 前端顶栏展示模型徽章（或「LLM 未配置 · 查看指引」）；未配置时，Step 1 引导与 Step 2 自由自然语言修改返回 `llm_required` 明确提示配置 LLM，同时保留图形步骤表单与快捷「+ 添加元件」（`kind: "add_device"`）离线可用。
2. **Step 1 槽位驱动多轮 LLM 工艺访谈（[blueprint_intake.py](file:///c:/Users/vboxuser/Desktop/Project/Code/PLC_chat/plc_project/gateway/app/services/plc/blueprint_intake.py)）**：
   - 提供 `GET/POST/DELETE /projects/{id}/blueprint/intake*` 与 `POST /projects/{id}/assumptions/ack`，持久化 `intake_session.json`。
   - 将工艺完备度拆解为 **架构与调度 / 物理工位 / 共享驱动与 ID / 安全与异常 / 外部接口** 5 个域，叠加后端确定性 L1 校验（如多站结构、`fault_reaction`、合法标准驱动），阻塞缺口未消前禁用生成；L2 非阻塞假设（`assumptions`）持久化进 `meta.json` 并在第 ② 步顶部展示供确认。
3. **Step 2 LLM 优先理解门禁 + 高影响两步确认（[blueprint_nl.py](file:///c:/Users/vboxuser/Desktop/Project/Code/PLC_chat/plc_project/gateway/app/services/plc/blueprint_nl.py)、[blueprint_projects.py](file:///c:/Users/vboxuser/Desktop/Project/Code/PLC_chat/plc_project/gateway/app/services/plc/blueprint_projects.py)）**：
   - UI 自由 NL 修改携带 `require_llm: true, use_llm: true`，先走 `_llm_understand_intent` 获取 `IntentEnvelope`（传入完整工位 `role`、`shared_instances`、设备与步序）；遇到 `ambiguities`、`missing_slots`、`unmapped_clauses` 或幻觉校验未通过时整条拦截为 `clarify` 并保存 `pending_intent` 支持多轮续接，禁止静默丢句。
   - `_validate_and_classify_operations` 识别高影响修改（共享工位类型多实例、`role: "process"` 调度节点、跨站/多步 `batch`、删步、守卫/报警/连线修改）时先返回 `confirm_plan` 计划卡，待人工确认后再生成草案并进入右侧 Diff 审查抽屉。
4. **验证结果（2026-12-09）**：
   - 守卫 / 多轮引导 / NL 理解门禁测试：`20 passed`；AF 核心 / 环回 / 契约：`229 passed`；前端构建 `0 错误` + Vitest `88 passed`。
   - 本地 Microsoft Edge（`edge-devtools` MCP）实测 `1440×900` 与窄视口：Console 0 报错、73/73 网络请求全 200（真实 `deepseek-flash` 引导返回完备度 35% + 3 项 L1 追问 + L2 假设），零横向溢出。
