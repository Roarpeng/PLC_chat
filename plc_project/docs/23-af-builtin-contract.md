# 23 · 旧版画布的 AF 导入与生成接口

> 本文只供追溯存量后端。当前新建流程见[设备蓝图需求](../../docs/af_plc_blueprint_requirements.html)。

## 导入约束

- **物理冻结铁律(导入线)**:存量工程的 DB 布局与偏移、绝对 IO 地址、符号表、OB 编号与调用顺序、F/安全块——**一字不动**;"AF 化"= 逻辑层(SCL 直译已有)+ AF 角色覆盖层(af_role 标注);
- **诚实边界**:无法证明等价的块保留原始形态,标 `af_pending_manual` + 原因,绝不静默近似;
- 所有自动转换经 PCEC 留痕(kind=`af_import`),四层审查可见。

## 导入自动 AF 标注

- 新 `gateway/app/services/plc/af_import.py`:
  - `analyze_import(canvas) -> AfImportReport`:`LegacyToAfMapper(canvas).analyze()` 复用 → {conformant: bool, roles: {block_name: "unit|em|cm|global|safety|unknown"}, pending: [{block, reason}], coverage};
  - `apply_af_overlay(canvas, report) -> CanvasState`:对已解析块挂 `af_role`(canvas block 新增可选字段,缺省无,兼容);SCL 直译已在导入链完成(勿重复);**F/safety 块与 DB 型块一律 role=global/safety 不动**;pending 块保持原 status + errors 附「AF 转换待人工确认:原因」;
  - 转换经 PCEC:new_change(kind="af_import", request="导入自动AF化", touched=已标注块, baseline=工程基线) → v0/v1 pass → approved(自动转换由导入动作承载,approval.reviewer="auto_import",events 注明) → applied;
- 接入:canvas/import/upload 成功路径(try/except 兜底,失败仅 warning 不阻塞导入);响应 data 增 `"af_analysis": {conformant, roles_count, pending_count}`;报告存 `PLC_WORK_DIR/af_reports/<project>-<ts>.json`;
- API:`GET /api/v1/plc/canvas/af/report/latest?project=<name>` → 最新报告;
- 测试:HR001 夹具(hr001 export 已有缓存)——roles 非空、DB 块不动、pending 诚实、PCEC 事务生成、导入失败兜底。

## 旧画布的需求卡生成接口

旧接口的输入为已确认的需求卡。
- 新端点 `POST /api/v1/plc/canvas/generate-from-requirement`:body {requirement(完整对象,须 confirmed), project_name, target_dir?} → 校验 confirmed(未确认 400 REQUIREMENT_NOT_CONFIRMED)→ `af.planner`/文本规划(复用 `_plan_em_from_text` 等)构建 AfProject → `generate_af_project_blocks` → 合成 CanvasState(块带软件单元命名 `U#_EM#_名`,status=draft)→ `lint_af_canvas` + 既有 `scl_precheck` 双门禁(IEC 61131:标识符合法/PLCLopen 五信号/命名前缀 i_/o_/stat_)→ 返回 {canvas, linter_findings, blocks_created};
- 该接口属于旧画布，当前项目蓝图从已确认的执行规格生成。
- 测试:confirmed 校验、从含设备与步骤的需求生成块、linter 发现注入、IEC 违规示例被拦截。

## 存量导入测试

HR001 导入结果需包含 AF 分析、块角色标注与物理对象未变更的证据。
