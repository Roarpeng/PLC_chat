# openControl

面向 **Automation Framework (AF)** 分层架构的厂商无关工业控制工程平台：将自然语言工艺需求转换为可审查、可绑定 IO、可确定性编译与只读在线调试的 PLC 工程，支持从同一份逻辑蓝图导出 **西门子 TIA Portal V19（L2 `.zap19`）** 与 **标准 CODESYS V3.5（L1 `PLCopen TC6 XML` + IEC 61131-3 ST）**。

> 架构总纲见 [docs/openControl-architecture.md](docs/openControl-architecture.md)；完整开发日志、工站编译器说明与技术文档索引请见 [plc_project/README.md](plc_project/README.md)。

## 核心能力

- **5 步引导式工程工作台**（`需求与资料 → 逻辑蓝图 → IO 与通信 → 验证与生成 → 调试运行`）：
  - **深度工艺访谈**：AI 仅负责结构化逻辑澄清与逐题/多题实时追问（[IntakeGapList.tsx](plc_project/frontend/src/shell/IntakeGapList.tsx)、[blueprint_intake.py](plc_project/gateway/app/services/plc/blueprint_intake.py)），严禁直接输出无约束代码；支持「跳过访谈，直接搭建工位」。
  - **统一全铺工程总图 & 垂直 SFC**：全视口工程总览首页、可拖拽节点总图、站内垂直分层 SFC 流程图（中文化条件展示 + 常驻安全监视 Guards）与右侧可隐藏多对话协作栏。
  - **可扩展工位级标准模板库**（[flow_templates](plc_project/plc_engine/af/flow_templates)）：
    - `std.tool_rest_station`（`STD-REST v1`）：纯工位互斥工具休息/取放仲裁模板（零外部运动控制，严格取/放互斥、外设握手、可选常闭防尘盖/锁紧机构及十进制 `DInt SS_CC_PP ErrorID` 诊断）。
    - `std.pick_place_station`（`STD-P&P v1`）：成套 00–70 取料 + 放料双流程及 `H2S/S2H` 安全互锁。
    - `std.general_work_station`（`STD-WORK v1`）：00–40 + 999 通用加工/检测/装配工位，支持自定义模板 CRUD 与已调优工站「存为模板」。
  - **确定性 AF 多后端编译与导出**：
    - **Siemens TIA Portal V19（L2）**：统一经确定性工站编译器生成 AF V3.0 SCL、OB 与变量表（`AF-01 ~ AF-18` 校验），通过独立 Openness C# 桥接原生生成与编译 `.zap19` 归档（带 SHA-256 与源码映射回执）。
    - **标准 CODESYS V3.5（L1）**：由 `plc_engine/targets/codesys/` 确定性导出遵守 AF 分层架构的 `PLCopen TC6 XML 2.01`、分层 IEC 61131-3 `.st`、`GVL_IO`、`source-map.json` 与任务配置（通过 `CDS-01 ~ CDS-10` 校验）。
  - **只读 OPC UA 闭环调试**：下载需人工显式确认；在线调试通过程序标识与心跳核验后实时映射蓝图步骤与监控状态。

## 仓库结构

```text
openControl/
├── af-workspace/                  # 默认参考工站工作区样例（KUKA 工具单元 YAML 与编译产物）
├── docs/                          # openControl 正式架构设计文档
└── plc_project/                   # 主工程目录
    ├── plc_engine/                # AF 内核、模板库、确定性编译器、Siemens 与 CODESYS V3.5 目标后端
    ├── gateway/app/               # FastAPI 后端网关（端口 8000：蓝图、IO 绑定、模板服务、编译交付、OPC UA 调试）
    ├── frontend/                  # React 19 + Vite + TypeScript 工业工作台（端口 5173，规范见 plc_project/DESIGN.md）
    ├── agents/plc/tia/            # TIA SimaticML 解析、IR、FlgNet 折叠与 SCL 转换核心
    ├── industrial/tia_openness_cli/ # .NET TIA Portal V19 Openness CLI 与常驻服务
    ├── tests/                     # 核心后端单元测试与接口契约测试（及前端 Vitest）
    ├── 启动项目.vbs / 停止项目.vbs # Windows 一键启停前后端快捷脚本
    └── README.md                  # 详细工程指南、模块架构与测试手册
```

## 快速启动

Windows 环境下双击运行：

- 启动：`plc_project/启动项目.vbs`（后台拉起 Gateway `:8000` 与 Web 工作台 `:5173`，并打开浏览器）
- 停止：`plc_project/停止项目.vbs`

也可在 `plc_project/` 目录通过命令行管理（依赖 Python `uv` 与 Node.js）：

```powershell
cd plc_project
uv run python tools/devctl.py up gateway
uv run python tools/devctl.py up web
uv run python tools/devctl.py status
uv run python tools/devctl.py down --all
```

## 测试与验证

在 `plc_project/` 目录运行常用校验：

```powershell
# 后端契约与核心单测
cd plc_project
uv run pytest -q tests/contracts tests/unit/test_tool_rest_template.py tests/unit/test_flow_templates.py

# 前端类型检查、单测与生产构建
npm --prefix frontend exec -- tsc --noEmit
npm --prefix frontend test
npm --prefix frontend run build
```

更多测试说明与 Openness CLI 构建命令见 [plc_project/README.md](plc_project/README.md)。
