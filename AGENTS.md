# openControl 工程约定

## 所有后续开发的起点

1. 设计、修改、调试或评审前先读 [V1 产品基线](docs/v1/PRD.md)、[领域词汇](CONTEXT.md) 和 [ADR-0001](docs/adr/0001-machine-model.md)。按任务查 [验收清单](docs/v1/ACCEPTANCE.md)。技术实现参照 [架构总纲](docs/openControl-architecture.md)，旧示例、模板和路线图不得改变已确认的产品职责。
2. 说明本次工作服务的 V1 需求及 AC 编号。维护工作可说明保护的既有行为。若与基线冲突，先指出影响，取得用户对范围或设备行为变化的明确确认，再更新相应记录。不得自行把假设、旧代码或 AI 建议升级为需求。
3. 通用层不得写死品牌、取放流程、快换机构、程序号或工具编号。业务 Task、跨任务状态和持续功能分别建模。V1 联机只读，不从本文件推导任何设备操作或部署授权。
4. 完成时给出对应证据、未验证项和影响范围。区分模型推演、原生编译、真实程序执行与现场观测。发现可重复的偏差时，优先补充能捕获它的通用测试。不得弱化验收条件来迁就实现。

## 前后端启动 / 停止 —— 直接用 GraphFlow 宏,禁止重新推导命令

启动、停止、查看状态是高频固定操作,**必须**一步调用本地宏(0 LLM 推导),不要重新查脚本、拼命令:

```
gf_macro action:"run"  id:"launch_plc_stack"  rootDir:"<本仓库>/plc_project"   # 启动前后端 (gateway:8000 + web:5173)
gf_macro action:"run"  id:"stop_plc_stack"    rootDir:"<本仓库>/plc_project"   # 全部停止归零
gf_macro action:"run"  id:"status_plc_stack"  rootDir:"<本仓库>/plc_project"   # 查看服务状态
```

- 宏封装的是 `python tools/devctl.py up gateway / up web / down --all / status`(uv 兜底依赖,服务独立存活,日志在 `plc_project/.devctl/logs/`)。
- 图形化静默启动(含打开浏览器)等价物:`plc_project/启动项目.vbs` / `停止项目.vbs`。
- 宏定义存于 `plc_project/.graphflow/macros.json`;其余重复命令无需手写——宿主 Bash 的每次执行都会被记录并自动编译成新宏(重复 ≥2 次)。

## GraphFlow

- 本项目知识图谱存储在 `plc_project/.graphflow/`(不是仓库根)。调用 `gf_*` 工具时 `rootDir` 传 `<仓库>/plc_project`。
