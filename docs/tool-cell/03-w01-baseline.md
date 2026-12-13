# W01 · 工具位扩展与交接基线

2026-12-13 　[开发计划 T01、T02](../industrial_platform_development_plan.html#w1)　·　[项目工作台](http://127.0.0.1:5173/)

## 工程师演练

导入 KUKA 示例副本，进入逻辑蓝图，输入“帮我把三个工具存放工位增加到四个”。选“预览修改”。本轮只做约束核对，可切换范围、查看步骤并结束核对。不会增加第四台设备、写入工程版本或下载到 PLC。

| 需求 | 应显示的证据 | 未决项 |
|---|---|---|
| 只增加存放位置 | 站号 4 已归作业位。ST60 第 11 步拒绝大于 3 的工具号。现有设备按工具号选位 | 新位置用途、选位策略、独立站号与报警归属 |
| 同时增加第四把工具 | 在上项基础上，现用 FB_AF_ToolId 只有两个识别输入，0 保留 | 新识别方案、编码表、主机任务范围与物理接口 |
| 给工具位增加一个传感器 | 走正常的修改理解流程 | 不能误触扩展核对 |

当前规则适用于采用样例 Dock、ToolId 和双针识别驱动的工程，按项目读取实例数量、站号占用和任务上限。只覆盖常见中文扩展表达。一次请求含其他改动时，本轮仅核对扩展，其他改动需要另提。范围选择保存在当前对话，刷新后按版本恢复。工程版本变化后重新核对。

## 自动化复验

在 `plc_project` 下使用项目虚拟环境，测试在临时目录和内存中生成副本。下面为本次测量的 SHA-256 前 12 位，未将机器生成的输出写入参考工程。

| 夹具 | 规格 | SCL | 对照 |
|---|---|---|---|
| KUKA_ToolCell | b0ed9b494c4e | e5203078bb55 | 同样任务分别给出工具号 3 和 4，后者在第 11 步被拒绝并进入 999 |
| TypeCell | 0849db1cecd7 | 453d36f813ed | 调度 ST00 请求第一台后，ST01 进入 10，ST02 保持 0 |
| TwoStationReplay | 0e09186d9003 | a490314d5e2a | 初次启动前四次扫描的步号对为 (10,0)、(10,10)、(20,10)、(20,20) |

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/contracts/test_tool_expansion.py tests/unit/test_af_station_types.py tests/unit/test_af_station_replay.py tests/contracts/test_blueprint_projects.py
npm --prefix frontend test -- src/shell/BlueprintAssistant.test.tsx src/shell/BlueprintWorkspace.test.tsx src/shell/BlueprintSteps.test.tsx
```

对应 [KUKA 验收输入](../../plc_project/tests/contracts/test_tool_expansion.py)、[同型设备夹具](../../plc_project/tests/unit/test_af_station_types.py)和[双站回放](../../plc_project/tests/unit/test_af_station_replay.py)。两组多站短轨迹使用首拍 Start、其余拍无请求、每拍 100 ms。回放用于检查步骤决策，未验证现场动作。

## 待独立交接

由未参与设计的人使用另一份隔离项目。计时从收到需求到准确指出第 11 步及对应约束。区分工艺授权与操作求助。作者或 AI 代为完成的操作不计独立通过。

| 项目与版本 | 接手人 | 定位耗时 | 操作求助 | 工艺确认 | 关键遗漏 | 结论 |
|---|---|---|---|---|---|---|
| 待安排 | — | — | — | — | — | 未测 |
