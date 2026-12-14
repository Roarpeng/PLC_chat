# 22 · 存量工艺需求卡接口

保留旧版需求卡数据结构、确认语义和事务接口供维护。正式工作台从[需求访谈](34-workflow-generation.md)进入，变更须经提案审查。确认工艺意图不触发写回或 PLC 下载。

## 1. ProcessRequirement 对象

```json
{
  "requirement_id": "req-<hex12>",
  "project_name": "HR001_PLC_20260509",
  "created_at": 1790000000.0, "updated_at": 1790000000.0,
  "confirmation_status": "proposed|confirmed|rejected",
  "intent_summary": "一句话工艺意图",
  "items": [
    {"id":"it-1","kind":"precondition|sequence|exception|constraint|acceptance",
     "text":"工件到位、自动模式有效","source":"engineering|user|inferred","source_ref":"FB5002 NW1"}
  ],
  "open_questions": ["夹紧超时时间取多少?(必须工程师确认)"],
  "linked_blocks": ["FB5002_SafetyDoorV1"], "linked_signals": [],
  "task_kind": "understand|diagnose|improve|refactor",
  "origin_prompt": "用户原始输入"
}
```

- `items` 统一七字段拆解(kind 五类 + open_questions);`source` 三态:engineering(带 source_ref)/user/inferred。
- **铁律**:confirmation_status=confirmed 仅表示工艺意图确认,**绝不触发任何 ops/写回**(前后端都不允许)。

## 2. 后端 API

- `GET  /api/v1/plc/canvas/requirements` → meta 列表(id/summary/status/updated_at/task_kind)
- `GET  /api/v1/plc/canvas/requirements/{id}` → 完整对象(404 code=PLC_REQUIREMENT_NOT_FOUND)
- `PUT  /api/v1/plc/canvas/requirements/{id}` → 整对象 upsert(校验 id 正则、items 结构)
- `DELETE /api/v1/plc/canvas/requirements/{id}` → 删除
- `POST /api/v1/plc/canvas/requirements/draft` → **LLM 生成需求卡**:body `{prompt, canvas, task_kind?}`;返回按 §1 结构的**草稿**(confirmation_status=proposed,来源尽量标 engineering+块内证据,不确定一律 inferred/open_questions;超时参数等未知值**不得填数值**,进 open_questions)。LLM 未配置→400 code=LLM_NOT_CONFIGURED。
- 存储:`PLC_WORK_DIR/requirements/<id>/requirement.json`+`meta.json`(temp+rename,同 session_store 模式;10MB 上限)。

### PCEC 弱关联

- `plc_engine/pcec.py` 的 intent 增可选字段 `requirement_id`(new_change 增可选参 requirement_id="",写入 intent;缺省行为零变化);
- confirm-writeback 请求体可选 `requirement_id`,透传进事务 intent;响应不变(不强制)。
