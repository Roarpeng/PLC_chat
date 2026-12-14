# 25 · 项目与会话存储

[项目存储服务](../gateway/app/services/plc/project_store.py)负责项目与会话的标识、目录和迁移。下列 `/canvas` 接口用于兼容旧数据。正式工作台使用 [AF 项目接口](../gateway/app/routers/station_workspace.py)，按项目分别保存规格、视图、提案、回放和构建记录。

## 1. 兼容数据模型

### 服务端

```
Project:
  project_id: "prj-<hex12>"
  project_name: str
  canvas: dict          # 存量画布数据 (CanvasState.to_dict())
  created_at / updated_at: float
  # 不存消息

Conversation:
  conversation_id: "cv-<hex12>"
  project_id: str        # FK → Project
  title: str
  messages: list[ChatMessage]  # 只存消息,不存画布
  created_at / updated_at: float
```

### API

- `GET/POST /api/v1/plc/canvas/projects` → 列表(meta)/新建(含 canvas)
- `GET/PUT/DELETE /api/v1/plc/canvas/projects/{id}` → 完整/更新/删除
- `GET/POST /api/v1/plc/canvas/projects/{pid}/conversations` → 对话列表/新建
- `GET/PUT/DELETE /api/v1/plc/canvas/conversations/{cid}` → 完整/更新/删除
- 兼容:旧 `/canvas/sessions` 保留(读旧数据用,新代码不走)

### 存储结构

```
PLC_WORK_DIR/
├── projects/
│   └── <project_id>/
│       ├── meta.json       # id/name/updated_at/conversation_count
│       └── project.json    # 完整(含 canvas)
├── conversations/
│   └── <conversation_id>/
│       ├── meta.json       # id/project_id/title/updated_at
│       └── conversation.json
└── sessions/               # 旧,迁移源
```

### 规格和回放的归属

蓝图规格、版本与视图位于项目内的 `af_blueprint/` 目录。会话可引用某个版本的提案。审批与回放按项目和规格指纹核对。详见[项目蓝图工作台](30-blueprint-workbench.md)和[设备执行分析](37-device-analysis.md)。
