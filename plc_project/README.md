# openControl · 从自然语言到 AF 多平台工程与在线调试

以设备为主线，工程师通过自然语言描述工艺，AI 提出可编辑的项目总图与设备内部步序；人机共同确认设备协作、触发条件、IO 映射与异常处理后，由确定性编译器生成遵守 **Automation Framework (AF)** 架构的工程：支持 **Siemens TIA Portal V19（L2 原生 `.zap19`）** 与 **标准 CODESYS V3.5（L1 `PLCopen TC6 XML` + IEC 61131-3 ST）**。下载需人工单独确认，在线调试通过只读 OPC UA 实时映射蓝图步骤与监控状态（前端视觉与交互规范见 [DESIGN.md](DESIGN.md)，架构总纲见 [../docs/openControl-architecture.md](../docs/openControl-architecture.md)）。

## 核心特性

- **纯工位互斥工具休息模板与逐题 IO 深度访谈（2026-12-17）**
  - **纯工位工具休息 / 取放仲裁模板（`std.tool_rest_station` / `STD-REST v1`）**：由 [tool_rest.py](plc_engine/af/flow_templates/tool_rest.py) 实现，**不包含任何外部运动控制**，只管理本工位状态判定与接口仲裁（`Req_Pick` / `Req_Place` / `ToolID`、`Allow_Pick` / `Allow_Place` / `Op_Done` 及 `ErrorID`）；强制取/放严格互斥，支持按名称关键词自动匹配升级休息工位，可选「待机常闭防尘盖 / 锁紧缸（合法请求才开盖，完成后关盖）」与「硬件 ToolID 核验」。
  - **标准化 `DInt SS_CC_PP ErrorID` 编码**：按十进制 `Station * 10000 + Component * 100 + Problem` 统一生成故障码（元器件类别：`01` 工位逻辑、`02` 在位传感、`03` ToolID 识别、`10` 锁紧/保护盖机构；覆盖请求互斥冲突 `21`、空位禁取 `22`、满位禁放 `23`、专属工位禁放 `24`、交接超时 `25`、交接异常中断 `26` 等）。
  - **逐题 / 多题实时 IO 深度访谈**：[blueprint_intake.py](gateway/app/services/plc/blueprint_intake.py) 强化了 IO 控制信号、互锁时序与保护盖/锁紧逻辑澄清；前端 [IntakeGapList.tsx](frontend/src/shell/IntakeGapList.tsx) 支持单题点击即提交并实时刷新下一题，以及多题并行作答/部分提前提交。
- **统一总览与工位级标准模板**
  - **全铺工程总览与统一可拖拽总图**：首页「工程总览」全视口 6 列自适应铺开；第 ② / ⑤ 步回归统一全铺可拖拽 `<BlueprintCanvas />`（支持拖拽持久化、`IO x/y` 绑定进度胶囊直达第 ③ 步、默认隐藏 Host 虚线并保留开关）。
  - **工位级标准模板库与自定义模板 CRUD**：默认提供双流程「标准取放工位（`std.pick_place_station` / `STD-P&P v1`，同步植入 00–70 取料 + 放料）」与「通用作业工位（`std.general_work_station` / `STD-WORK v1`，00–40 + 999）」，以及 `std.tool_rest_station`（`STD-REST v1`），支持 `1–8` 同类多实例生成与自定义模板增改删。
  - **工作台交互与可读垂直 SFC**：左侧可折叠工程目录树、右侧可隐藏多对话协作与内联草案审查栏；站内默认垂直分层 SFC 以中文人话展示条件并附带可折叠「常驻安全监视（Guards）」栏；AI 严禁直接产出 SCL/LAD/XML 代码。

## 架构

```text
plc_project/
├── plc_engine/
│   ├── af/
│   │   ├── flow_templates/       # 工位级模板库（STD-REST / STD-P&P / STD-WORK / 自定义模板）
│   │   ├── station/              # 工站确定性编译器（YAML → AF V3.0 SCL/OB/PLC_IO.xml/source-map/replay）
│   │   ├── methods/              # 工程方法库、双路反馈、共享资源约束与异常复核
│   │   ├── af_numbering.py       # AF V3.0 [uu][ee][t] 编号分配规则
│   │   └── std_layout.py         # 标准访问 DB 字节.位偏移校验器
│   └── targets/                  # 离线目标投影（siemens / iron / traces）
├── gateway/app/                  # 唯一 FastAPI 网关（端口 8000）
│   ├── main.py                   # 挂载 station_workspace 与 runtime_debug（含 AI 禁写代码门禁）
│   ├── routers/
│   │   ├── station_workspace.py  # 蓝图工作台、文档解析、IO 绑定、模板服务、NL 合成与原生交付
│   │   └── runtime_debug.py      # 调试运行：PLCSIM 仿真实例、下载、OPC UA 只读监控、蓝图实时状态
│   └── services/plc/             # blueprint_* / flow_template_service / station_* / runtime_* / opcua_monitor / openness_session
├── frontend/                     # React 19 + Vite + TS 工业工作台（端口 5173，规范见 DESIGN.md）
│   └── src/                      # 5 步蓝图工作台（BlueprintWorkspace / BlueprintCanvas / DeviceAnalysis / IntakeGapList 等）
├── agents/plc/tia/openness_cli.py # TIA Openness CLI 调用封装
├── industrial/tia_openness_cli/  # C# .NET 4.8.1 Openness CLI 与常驻会话服务
├── tools/
│   ├── devctl.py                 # 前后端进程生命周期管理
│   └── build_station_v19.py      # 从工作区编译并原生构建博途 V19 工程
├── tests/                        # 核心契约测试（tests/contracts）与单元测试（tests/unit）
├── DESIGN.md                     # 前端工业制图设计系统与 5 步工作台交互规范
├── pyproject.toml / uv.lock      # Python 依赖声明
├── services.toml                 # devctl 服务清单
└── 启动项目.vbs / 停止项目.vbs    # Windows 一键启停快捷方式
```

> 仓库根目录的 [../af-workspace/](../af-workspace) 提供默认参考工站工作区样例。

## 当前工作台

| 阶段 | 工程师能核对的内容 |
|---|---|
| 需求与资料 | 自然语言工艺、外部接口、逐题/多题实时澄清与假设，或「跳过访谈，直接搭建工位」。 |
| 逻辑蓝图 | 全铺总图查看协作与等待链；工位内以垂直 SFC / 逻辑 / 时序视图核对步序，手工与 AI 修改均需审查。 |
| IO 与通信 | 上传 Excel/CSV/TIA PDF 点表与 DB，核对信号来源、绑定地址、数据类型与上位机接口。 |
| 验证与生成 | 结构检查 AF-01 至 AF-18，确定性生成 SCL、OB、变量表与源码映射，支持博途 V19 原生编译与归档。 |
| 调试运行 | 下载需人工显式确认。只读 OPC UA 监控核对项目、版本、运行标识与心跳后实时映射到蓝图步骤。 |

## 快速启动

Windows 下双击 [启动项目.vbs](启动项目.vbs)，停止时使用 [停止项目.vbs](停止项目.vbs)；也可使用 `devctl.py`：

```powershell
cd plc_project
uv run python tools/devctl.py up gateway
uv run python tools/devctl.py up web
uv run python tools/devctl.py status
uv run python tools/devctl.py down --all
```

网关默认监听 `127.0.0.1:8000`，前端工作台默认监听 `127.0.0.1:5173`。

### 1. CLI 工具（`opencontrol-cli` / `plc-cli`）

`opencontrol-cli`（别名 `plc-cli`）提供与 Web 工作台同源的自动化命令行接口，通过 `AutoBridgeClient` 自动探测运行中的网关（`http://127.0.0.1:8000`），网关未启动时自动回退到进程内直接执行模式：

```powershell
cd plc_project
uv run opencontrol-cli --help
uv run opencontrol-cli --json project list
uv run opencontrol-cli --json spec craft --project <PROJECT_ID> --prompt "上料气缸伸出后缩回"
uv run opencontrol-cli --json verify preflight --project <PROJECT_ID>
uv run opencontrol-cli --json export bundle --project <PROJECT_ID>
uv run opencontrol-cli --json llm status
```

常用全局参数：
- `--json` / `-j`（或环境变量 `OPENCONTROL_OUTPUT=json`）：输出结构化 JSON（`{ok, command, data}` / `{ok: false, error}`）。
- `--mode auto|http|direct`（或 `OPENCONTROL_MODE`）：指定走 HTTP 网关或进程内直连。
- `--gateway-url`（或 `OPENCONTROL_GATEWAY_URL`）、`--api-key`（或 `OPENCONTROL_API_KEY`）。
- 支持 `@payload.json`（兼容 UTF-8 BOM）与 `-`（stdin）传入复杂 JSON 载荷；退出码遵循 `0` 成功、`2` 规格/门禁校验失败、`3` 需确认 `SAFETY_CRITICAL` 变更、`4` 传输或环境异常。

### 2. MCP Server（`opencontrol-mcp` stdio 与 Streamable HTTP）

openControl 原生暴露 **4 个只读 MCP Resource** 与 **13 个高内聚 MCP Tool**，供 AI 编程助手 / Agent 直接协同工程（严禁绕过确定性编译器直接生成 SCL/ST/XML 代码，且永不返回明文 LLM 密钥）：

- **stdio 模式**（本地客户端拉起子进程）：
  ```powershell
  cd plc_project
  uv run opencontrol-mcp
  ```
- **Streamable HTTP 模式**（随网关自动挂载于 `/mcp`）：
  启动网关后访问 `http://127.0.0.1:8000/mcp`。

MCP 客户端配置示例（stdio）：

```json
{
  "mcpServers": {
    "opencontrol": {
      "command": "uv",
      "args": ["run", "--project", "plc_project", "opencontrol-mcp"]
    }
  }
}
```

- **4 个只读 Resource**：`opencontrol://catalog`、`opencontrol://llm/status`、`opencontrol://projects/{project_id}/spec`、`opencontrol://projects/{project_id}/evidence`。
- **13 个 Tool**：`oc_project_manage`、`oc_project_import`、`oc_catalog_lookup`、`oc_craft_draft`、`oc_spec_read`、`oc_spec_patch`、`oc_template_manage`、`oc_io_and_db_bind`、`oc_hardware_binding`、`oc_simulate_replay`、`oc_engineering_audit`、`oc_export_artifact`、`oc_llm_status`。

### 3. 多提供商 LLM 配置（Web 弹窗与 `~/.opencontrol`）

支持 9 个预置模型提供商（`DeepSeek`、`OpenAI`、`Anthropic Claude`、`Google Gemini`、`Qwen`、`SiliconFlow`、`Ollama (keyless)`、`vLLM/LM Studio`、`Custom OpenAI Compatible`）与 4 种协议适配器（`openai_compatible`、`anthropic`、`gemini`、`ollama`）：

- **Web 工作台配置**：点击顶部状态栏的 **LLM 状态胶囊** 打开模型配置弹窗，支持预置模板一键填充、模型发现（Discover Models）、连通性与 JSON 模式测试、角色绑定（`default` / `fast` / `reasoning`）及可选的内网直连开关（`allow_lan`，默认关闭并内置 SSRF 防护）。
- **CLI 配置管理**：
  ```powershell
  uv run opencontrol-cli llm presets
  uv run opencontrol-cli llm list
  uv run opencontrol-cli llm status
  ```
- **凭据隔离存储**：提供商元数据保存在 `~/.opencontrol/llm_providers.json`（可通过 `OPENCONTROL_CONFIG_DIR` 覆盖）；API Key 优先写入系统凭据库（Windows Credential Manager，回退为 `0600` 权限的 `~/.opencontrol/secrets.json`）或通过 `env_var` 引用环境变量，绝不写入项目工作区或仓库目录，所有 HTTP / CLI / MCP 响应仅返回脱敏掩码（如 `sk-****xxxx`）。

## 测试

在 `plc_project` 目录运行全量后端与前端测试：

```powershell
# 后端核心单元测试与契约测试
uv run pytest -q

# 前端类型检查、Vitest 与生产构建
npm --prefix frontend exec -- tsc --noEmit
npm --prefix frontend test
npm --prefix frontend run build
```

修改 C# Openness CLI 后运行：

```powershell
dotnet test industrial/tia_openness_cli/TiaOpenness.sln --no-restore -v minimal
dotnet build industrial/tia_openness_cli/src/TiaOpenness.Server/TiaOpenness.Server.csproj -c Release
```

## 工站编译器 CLI

```bash
python -m plc_engine.af.station ../af-workspace                                   # 编译，输出到 af-workspace/generated
python -m plc_engine.af.station.replay ../af-workspace ST60 <场景.json>             # 按扫描序列离线回放
python -m tools.build_station_v19 --workspace ../af-workspace --output <目录> --name <工程名>   # 新建博途 V19 工程并原生编译
```
