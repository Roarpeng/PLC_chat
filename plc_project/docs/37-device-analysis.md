# 设备内部蓝图与跨站排障

在第 ② 步打开设备，按功能选择分支。三种视图读取同一份工站规格。分析页只改变查看位置，点击“编辑步骤”或进入“连线编辑”后仍走草案、影响范围审查和确认应用。

| 视图 | 操作 |
| --- | --- |
| 工艺 | 按功能名或步号检索，查看进入动作、转换条件、满足后动作及返回位置。点击命名出口、分支或子程序跳转。停机与故障出口单列 |
| 逻辑 | 查看 AND、OR、取反、比较、优先分支和常驻监视。点选反馈回查实例位置、器件编号、接线、符号及点表记录。多点驱动显示实例接线清单 |
| 时序 | 选择同版记录或导入扫描 JSON，点选波形或使用左右键，查看步骤、调用、请求、回执、反馈和故障。可切换跟随步骤、跳转至步骤变化或首个可比差异 |

## 复查等待

1. 选择同一工程同一规格下的整机回放。导入时最多 2000 条、8 MB。按扫描顺序使用 `host`、`status` 和可选的 `dt_ms`，后者默认为 100 毫秒。状态键必须来自本项目的工站和驱动接口。选择“设计规格”清除当前回放显示。
2. 在项目总图打开等待链，或者点击工站内的请求、回执卡片。用“返回上一步”回到原图。跨站定位根据实际端口及握手配对。复杂表达式展开子项核对，避免把所有未满足的组合条件归给某一个提供方。
3. 时序对照按扫描序号及间隔对齐，记录长度不同时只比较重叠部分。差异包括本设备的步骤、报警以及已知的观测量。不同输入不代表程序错误。旧记录只有整体判定时，单点显示未知。重放原始输入可补齐采样。
4. 本步输入与扫描结束的输出分别记录。执行顺序靠后的工站可能在读取之后改变输出。刚进入的步骤在下一次扫描执行。驱动反馈只能说明实例的逻辑状态，不能单凭地址和模拟数据判定现场元件损坏。

## 离线验收 · 2026-12-14

台架原版 45012df45821 的六组记录覆盖 A、B 两条正常路径、在位和取走反馈不一致，共 610 次扫描。B 位取走异常的调度第 106 步等待该位第 26 步，第二路检测对应 ST02-BG02、%I2.3、点表记录 #7。与正常取走相比，第一次观测差异是第 54 次扫描。正常回放第 56 次扫描中，调度读到 0，提供方稍后写出 1。该次更新不能判为死锁。机器人交接在第 44 和 45 次扫描显示四个独立判定项。

独立双站工程验证了不同设备和端口名称下的跳转。副本测试只预览并关闭共享步序修改，未应用草案。第 ⑤ 步只显示通过当前项目、版本与运行身份核验的采样，最多保留最近 200 帧，断线或失配后清空。采样间隙内的真实变化未知。未执行 PLC 或模拟器下载，现场仍待核验。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/contracts/test_device_analysis.py tests/unit/test_af_station_replay.py tests/unit/test_opcua_loopback_e2e.py
npm --prefix frontend test
npm --prefix frontend run build
```


## 回归清单

本轮测试使用原项目的已保存规格和离线输入。下表给出回放结束时的步骤。两个正常场景各 131 次扫描，四个异常场景各 87 次扫描。未选中的工具位始终空闲，未发现握手违规。

| 场景 | 调度步骤 | 所选工具位步骤 | 第二路反馈 |
| --- | --- | --- | --- |
| A、B 正常作业 | 890 | 0 | 已返回待命 |
| A 位在位不一致 | 34 | 10 | 预期 1，观测 0 |
| B 位在位不一致 | 94 | 10 | 预期 1，观测 0 |
| A 位取走不一致 | 46 | 26 | 预期 0，观测 1 |
| B 位取走不一致 | 106 | 26 | 预期 0，观测 1 |

在 `plc_project` 下复跑以下命令。2026-12-14 通过 122 项后端定向测试、106 项前端测试及生产构建。未执行 PLC 或仿真器下载。共享资源的实际占用与释放仍需独立采样。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/contracts/test_device_analysis.py tests/unit/test_af_station_replay.py tests/contracts/test_blueprint_projects.py tests/unit/test_workflow.py tests/unit/test_runtime_debug.py tests/unit/test_opcua_loopback_e2e.py tests/contracts/test_platform_delivery.py tests/unit/test_af_station_types.py tests/unit/test_af_station_monitor_map.py tests/contracts/test_engineering_methods.py --tb=short
npm --prefix frontend test
npm --prefix frontend run build
```
