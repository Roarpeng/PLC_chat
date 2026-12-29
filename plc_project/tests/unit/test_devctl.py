"""devctl 的进程识别：PID 被别的程序复用时不能当成“在运行”，更不能去杀。"""

from __future__ import annotations

from tools import devctl


def _tasklist_row(image: str, pid: int) -> str:
    return f'"{image}","{pid}","Console","1","12,000 K"\r\n'


def test_image_is_read_from_the_csv_row_of_that_pid():
    out = '"node.exe","42","Console","1","1 K"\n"cmd.exe","420","Console","1","1 K"\n'
    assert devctl._image_from_tasklist(out, 42) == "node.exe"
    # tasklist 查不到时的提示行里没有这个 PID
    assert devctl._image_from_tasklist("信息: 没有运行的任务匹配指定标准。", 42) == ""


def test_a_pid_reused_by_a_system_process_is_not_our_service(monkeypatch):
    monkeypatch.setattr(devctl.sys, "platform", "win32")
    monkeypatch.setattr(devctl, "_tasklist", lambda pid: _tasklist_row("svchost.exe", pid))
    # 旧记录没存映像名：只认开发工具的映像
    assert devctl.alive(9428) is False
    # 存了映像名：必须对得上
    assert devctl.alive(9428, "cmd.exe") is False
    monkeypatch.setattr(devctl, "_tasklist", lambda pid: _tasklist_row("Cmd.exe", pid))
    assert devctl.alive(5676, "cmd.exe") is True
    assert devctl.alive(5676) is True
    assert devctl.alive(None) is False


def test_stopping_a_stale_record_drops_it_without_killing(monkeypatch, tmp_path):
    monkeypatch.setattr(devctl.sys, "platform", "win32")
    monkeypatch.setattr(devctl, "STATE_DIR", tmp_path)
    monkeypatch.setattr(devctl, "STATE_FILE", tmp_path / "state.json")
    killed: list[int] = []
    monkeypatch.setattr(devctl, "kill_tree", killed.append)

    devctl.STATE_FILE.write_text('{"web": {"pid": 9428, "started_at": 1.0}}', encoding="utf-8")
    monkeypatch.setattr(devctl, "_tasklist", lambda pid: _tasklist_row("svchost.exe", pid))
    assert devctl.cmd_down("web") == 0
    assert killed == []
    assert "web" not in devctl.load_state()

    devctl.STATE_FILE.write_text('{"web": {"pid": 5676, "started_at": 1.0, "image": "cmd.exe"}}', encoding="utf-8")
    monkeypatch.setattr(devctl, "_tasklist", lambda pid: _tasklist_row("cmd.exe", pid))
    assert devctl.cmd_down("web") == 0
    assert killed == [5676]
    assert "web" not in devctl.load_state()


def test_tcp_health_probe_enforces_loopback_and_allows_local_socket():
    import socket

    ok, detail = devctl.probe_health("tcp:192.168.1.50:80")
    assert ok is False
    assert "loopback" in detail

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        ok_local, detail_local = devctl.probe_health(f"tcp:{port}")
        assert ok_local is True
        assert "TCP" in detail_local


def test_down_all_exit_code_and_posix_start_new_session(monkeypatch, tmp_path):
    monkeypatch.setattr(devctl, "STATE_DIR", tmp_path)
    monkeypatch.setattr(devctl, "STATE_FILE", tmp_path / "state.json")
    devctl.save_state({"a": {"pid": 1}, "b": {"pid": 2}})

    stopped = []

    def fake_down(name: str) -> int:
        stopped.append(name)
        return 1 if name == "a" else 0

    monkeypatch.setattr(devctl, "cmd_down", fake_down)
    assert devctl.main(["devctl.py", "down", "--all"]) == 1
    assert stopped == ["a", "b"]

    # When all succeed, exit code is 0
    monkeypatch.setattr(devctl, "cmd_down", lambda _n: 0)
    assert devctl.main(["devctl.py", "down", "--all"]) == 0

    # On POSIX, cmd_up passes start_new_session=True
    popen_calls = []

    class _FakeProc:
        pid = 12345

    monkeypatch.setattr(devctl.sys, "platform", "linux")
    monkeypatch.setattr(devctl, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(devctl, "load_services", lambda: {"svc": {"start": "python -V", "cwd": "."}})
    monkeypatch.setattr(devctl, "alive", lambda *_a, **_kw: False)
    monkeypatch.setattr(devctl.subprocess, "Popen", lambda argv, **kw: popen_calls.append(kw) or _FakeProc())
    assert devctl.cmd_up("svc") == 0
    assert popen_calls[0]["start_new_session"] is True
