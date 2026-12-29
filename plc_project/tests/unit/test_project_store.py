"""Project / Conversation 两层存储(P 线,契约 docs/25 §1):CRUD 往返、级联删除、迁移幂等。"""

from __future__ import annotations

from pathlib import Path

from gateway.app.services.plc import project_store, session_store


def _proj(pid: str = "prj-aaa111bbb222", name: str = "HR001") -> dict:
    return {
        "id": pid,
        "project_name": name,
        "canvas": {
            "project_name": name,
            "blocks": {"B1": {"name": "B1"}},
            "hmi_widgets": {},
            "tags": {},
        },
        "created_at": 1000.0,
        "updated_at": 2000.0,
    }


def _conv(cid: str, pid: str, title: str = "对话一") -> dict:
    return {
        "id": cid,
        "project_id": pid,
        "title": title,
        "messages": [{"id": "m1", "role": "user", "text": "分析项目", "ts": 1500}],
        "created_at": 1200.0,
        "updated_at": 1800.0,
    }


# ---------------- 存储层 ----------------


def test_project_crud_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    meta = project_store.put_project(_proj())
    # meta 轻量:canvas 不进 meta
    assert meta == {"id": "prj-aaa111bbb222", "name": "HR001", "updated_at": 2000.0, "conversation_count": 0}
    assert "canvas" not in meta
    lst = project_store.list_projects()
    assert len(lst) == 1 and lst[0]["name"] == "HR001"
    # 完整对象含 canvas + 实时 count
    full = project_store.get_project("prj-aaa111bbb222")
    assert full is not None and full["canvas"]["blocks"]["B1"]["name"] == "B1"
    assert full["conversation_count"] == 0
    # 覆盖更新
    p2 = _proj()
    p2["canvas"]["blocks"]["B2"] = {"name": "B2"}
    p2["updated_at"] = 3000.0
    project_store.put_project(p2)
    assert project_store.get_project("prj-aaa111bbb222")["canvas"]["blocks"]["B2"]["name"] == "B2"
    assert project_store.list_projects()[0]["updated_at"] == 3000.0
    # 删除幂等
    assert project_store.delete_project("prj-aaa111bbb222") == 0
    assert project_store.delete_project("prj-aaa111bbb222") == 0
    assert project_store.get_project("prj-aaa111bbb222") is None


def test_deleted_project_is_kept_in_trash_and_can_be_restored(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project_store.put_project(_proj())
    project_store.put_conversation(_conv("cv-111111111111", "prj-aaa111bbb222"))
    assert project_store.delete_project("prj-aaa111bbb222") == 1
    # 列表和读取都看不到它了，但文件没有抹掉
    assert project_store.list_projects() == []
    assert project_store.get_project("prj-aaa111bbb222") is None
    assert list(project_store.trash_root().glob("projects/*-prj-aaa111bbb222"))

    # 误删可恢复：工程和它的对话都回到原处
    assert project_store.restore_project("prj-aaa111bbb222") is True
    restored = project_store.get_project("prj-aaa111bbb222")
    assert restored is not None and restored["canvas"]["blocks"]["B1"]["name"] == "B1"
    assert restored["conversation_count"] == 1
    assert project_store.list_projects()[0]["name"] == "HR001"
    assert project_store.get_conversation("cv-111111111111") is not None
    # 工程还在、或回收站里没有：没有东西可恢复
    assert project_store.restore_project("prj-aaa111bbb222") is False
    assert project_store.restore_project("prj-zzz000000000") is False


def test_deleting_a_project_whose_files_are_in_use_reports_it_without_touching_conversations(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project_store.put_project(_proj())
    project_store.put_conversation(_conv("cv-111111111111", "prj-aaa111bbb222"))
    monkeypatch.setattr(project_store.shutil, "move", lambda *_args, **_kw: (_ for _ in ()).throw(OSError("locked")))
    try:
        project_store.delete_project("prj-aaa111bbb222")
    except ValueError as exc:
        assert "被占用" in str(exc)
    else:
        raise AssertionError("文件被占用时应当报错")
    # 工程和对话都还在原处，没有删掉一半
    assert project_store.get_project("prj-aaa111bbb222") is not None
    assert project_store.get_conversation("cv-111111111111") is not None


def test_conversation_crud_and_count_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project_store.put_project(_proj())
    project_store.put_conversation(_conv("cv-111111111111", "prj-aaa111bbb222"))
    project_store.put_conversation(_conv("cv-222222222222", "prj-aaa111bbb222", "对话二"))
    # put_project 重算 conversation_count(遍历 conversations meta 过滤 project_id)
    meta = project_store.put_project(_proj())
    assert meta["conversation_count"] == 2
    # 对话增删也同步所属工程 count
    project_store.put_conversation(_conv("cv-333333333333", "prj-aaa111bbb222", "对话三"))
    assert project_store.list_projects()[0]["conversation_count"] == 3
    assert project_store.delete_conversation("cv-333333333333") is True
    assert project_store.list_projects()[0]["conversation_count"] == 2
    # 列表只含该工程的对话 meta,按 updated_at 降序
    metas = project_store.list_conversations("prj-aaa111bbb222")
    assert [m["id"] for m in metas] == ["cv-111111111111", "cv-222222222222"]
    assert all("messages" not in m and "canvas" not in m for m in metas)
    # 完整对话含 messages、不含 canvas
    full = project_store.get_conversation("cv-111111111111")
    assert full is not None
    assert full["messages"][0]["text"] == "分析项目"
    assert "canvas" not in full
    assert project_store.get_conversation("cv-none") is None


def test_delete_project_cascades_conversations(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project_store.put_project(_proj("prj-keep0000001", "保留工程"))
    project_store.put_project(_proj("prj-drop0000001", "删除工程"))
    project_store.put_conversation(_conv("cv-keep00000001", "prj-keep0000001"))
    project_store.put_conversation(_conv("cv-keep00000002", "prj-keep0000001"))
    project_store.put_conversation(_conv("cv-drop00000001", "prj-drop0000001"))
    cascaded = project_store.delete_project("prj-drop0000001")
    assert cascaded == 1
    assert project_store.get_conversation("cv-drop00000001") is None
    # 其他工程与其对话不受影响
    assert project_store.get_project("prj-keep0000001") is not None
    assert len(project_store.list_conversations("prj-keep0000001")) == 2
    assert project_store.list_projects()[0]["conversation_count"] == 2


def test_store_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    import pytest

    # 非法 id / 缺 project_name / 缺 canvas
    with pytest.raises(ValueError):
        project_store.put_project({"id": "../escape", "project_name": "x", "canvas": {}})
    with pytest.raises(ValueError):
        project_store.put_project({"id": "prj-ok0000000001", "project_name": "  ", "canvas": {}})
    with pytest.raises(ValueError):
        project_store.put_project({"id": "prj-ok0000000001", "project_name": "x"})
    # 对话:非法 id / 缺 project_id / 缺 messages
    with pytest.raises(ValueError):
        project_store.put_conversation({"id": "bad id!", "project_id": "p", "messages": []})
    with pytest.raises(ValueError):
        project_store.put_conversation({"id": "cv-ok0000000001", "messages": []})
    with pytest.raises(ValueError):
        project_store.put_conversation({"id": "cv-ok0000000001", "project_id": "prj-x00000000001"})
    assert project_store.get_project("../escape") is None
    assert project_store.delete_project("../escape") is None
    assert project_store.delete_conversation("bad id!") is None


def test_bad_meta_files_skipped_in_list(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    proot = project_store.projects_root()
    (proot / "prj-good00000001").mkdir(parents=True)
    (proot / "prj-good00000001" / "meta.json").write_text(
        '{"id":"prj-good00000001","name":"ok","updated_at":5,"conversation_count":0}',
        encoding="utf-8",
    )
    (proot / "prj-broken0000001").mkdir(parents=True)
    (proot / "prj-broken0000001" / "meta.json").write_text("{ not json", encoding="utf-8")
    assert [m["id"] for m in project_store.list_projects()] == ["prj-good00000001"]


def test_new_ids_shape():
    pid = project_store.new_project_id()
    cid = project_store.new_conversation_id()
    assert pid.startswith("prj-") and len(pid) == 16
    assert cid.startswith("cv-") and len(cid) == 15


# ---------------- 迁移 ----------------


def _old_session(sid: str, title: str, canvas_name: str, n_msgs: int) -> dict:
    return {
        "id": sid,
        "title": title,
        "createdAt": 100.0,
        "updatedAt": 200.0,
        "messages": [
            {"id": f"{sid}-m{i}", "role": "user", "text": "问", "ts": 150.0}
            for i in range(n_msgs)
        ],
        "canvas": {
            "project_name": canvas_name,
            "blocks": {"B0": {"name": "B0"}} if n_msgs else {},
            "hmi_widgets": {},
            "tags": {},
        },
    }


def test_migrate_from_sessions_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    # 两个 session 同属 HR001(canvas.project_name),第三个从标题「·」后段取工程名
    session_store.put_session(_old_session("s-hr1", "会话一", "HR001", 2))
    session_store.put_session(_old_session("s-hr2", "会话二", "HR001", 1))
    session_store.put_session(_old_session("s-imp", "导入 · 夹紧工站", "", 0))

    stats = project_store.migrate_from_sessions()
    assert stats == {"projects_migrated": 2, "conversations_migrated": 3}
    # 工程归并正确,画布取自首个 session
    metas = {m["name"]: m for m in project_store.list_projects()}
    assert set(metas) == {"HR001", "夹紧工站"}
    assert metas["HR001"]["conversation_count"] == 2
    hr = project_store.get_project(metas["HR001"]["id"])
    assert hr["canvas"]["project_name"] == "HR001" and "B0" in hr["canvas"]["blocks"]
    # 对话沿用原 session id,消息迁移,画布不进对话
    conv = project_store.get_conversation("s-hr1")
    assert conv is not None
    assert conv["project_id"] == metas["HR001"]["id"]
    assert len(conv["messages"]) == 2 and "canvas" not in conv
    # 幂等:二次运行按 project_name 匹配 + session id 识别,全部跳过
    assert project_store.migrate_from_sessions() == {
        "projects_migrated": 0,
        "conversations_migrated": 0,
    }
    assert len(project_store.list_projects()) == 2


def test_restore_project_requires_exact_id_and_safe_conversations(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project_store.put_project(_proj("bar-foo", "BarFoo"))
    project_store.put_conversation(_conv("cv-barfoo1", "bar-foo"))
    assert project_store.delete_project("bar-foo") == 1

    # Suffix match "foo" must NOT restore "bar-foo"
    assert project_store.restore_project("foo") is False
    assert project_store.get_project("foo") is None
    assert project_store.get_project("bar-foo") is None

    # Exact id restores cleanly; existing destination conversation is skipped safely
    assert project_store.restore_project("bar-foo") is True
    assert project_store.get_project("bar-foo") is not None
    assert project_store.get_conversation("cv-barfoo1") is not None


def test_base_dir_and_sessions_root_consult_settings_when_env_unset(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gateway.app import config

    monkeypatch.delenv("PLC_WORK_DIR", raising=False)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(plc_work_dir=str(tmp_path)))
    assert project_store.projects_root() == tmp_path / "projects"
    assert session_store.sessions_root() == tmp_path / "sessions"


def test_atomic_write_retries_on_windows_permission_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    target = tmp_path / "retry.json"
    real_replace = project_store.os.replace
    attempts = {"count": 0}

    def flaky_replace(src, dst):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise PermissionError("locked by antivirus")
        return real_replace(src, dst)

    monkeypatch.setattr(project_store.os, "replace", flaky_replace)
    monkeypatch.setattr(project_store.time, "sleep", lambda _s: None)
    project_store._atomic_write(target, '{"ok": true}')
    assert target.read_text(encoding="utf-8") == '{"ok": true}'
    assert attempts["count"] == 3
