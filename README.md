# openControl

**开发前先读 [V1 产品基线与范围](docs/v1/PRD.md)** · [领域词汇](CONTEXT.md) · [架构决策](docs/adr/0001-machine-model.md) · [38 项验收](docs/v1/ACCEPTANCE.md)

首版面向公司内部试用，先跑通“取工具 → 跨任务持续采集上传 → 放回工具 → 同一蓝图只读排查”。以下介绍仓库技术能力，完成度以对应版本的验收证据为准。

[技术约束](docs/openControl-architecture.md) · [开发与启动说明](plc_project/README.md)

## 现有技术能力

- 可编辑工艺草稿、蓝图、IO 绑定、工站步序及模板。模板只作为可选工程资产。
- AF 确定性生成、V19 原生离线构建路径及 CODESYS 代码导出。具体版本需按目标验证。
- 逻辑回放、源码映射及只读 OPC UA 监控。历史部署工具不属于 V1 只读调试流程。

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
