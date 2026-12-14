"""Device history must be tied to the same saved project and version as the displayed logic."""

import pytest

from gateway.app.services.plc import blueprint_projects as bp
from plc_engine.af.station.spec import SpecError
from tests.contracts.test_platform_delivery import pair
from tests.unit.test_af_station_types import _files


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "storage"))


def test_analysis_reads_input_before_other_station_writes():
    p = bp.create_project("交接", source="yaml", files=pair())
    pid, h = p["project_id"], p["spec_hash"]
    run = bp.replay_compare(
        pid,
        [{"dt_ms": 20, "host": {"Start": True}}] * 12,
        base_hash=h,
        candidate_hash=h,
        scenario_name="保持启动",
    )
    meta = bp.analysis_history(pid, h)
    assert len(meta) == 1 and meta[0]["name"] == "保持启动" and meta[0]["sampled"]
    saved = bp.analysis_trace(pid, h, run["replay_id"])
    assert saved["trace"] == run["base"]["trace"]
    scan = saved["trace"][2]
    assert scan["dt_ms"] == 20
    assert scan["stations"]["ST01"]["observations"]["Port.AckIn"] is False
    assert scan["stations"]["ST02"]["ports"]["Ack"] is True
    assert scan["stations"]["ST01"]["observations"]["Host.Start"] is False
    assert saved["trace"][3]["stations"]["ST01"]["observations"]["Port.AckIn"] is True
    other = bp.copy_project(pid, h)
    assert bp.analysis_history(other["project_id"], h) == []
    with pytest.raises(SpecError):
        bp.analysis_trace(other["project_id"], h, run["replay_id"])
    with pytest.raises(SpecError):
        bp.analysis_trace(pid, h, "../head")
    updated, _ = bp._commit_project_files(pid, bp._root(pid), pair(True), "反向")
    assert not bp.analysis_history(pid, updated)
    with pytest.raises(SpecError):
        bp.analysis_trace(pid, updated, run["replay_id"])


def test_missing_is_not_off_and_instances_are_independent():
    p = bp.create_project("双夹具", source="yaml", files=_files())
    pid, h = p["project_id"], p["spec_hash"]
    row = bp.replay(pid, [{"status": {"ST01": {"Cyl.AtA": False}, "ST02": {"Cyl.AtA": True}}}, {}])
    a, b = bp.analysis_trace(pid, h, row["replay_id"])["trace"]
    assert a["stations"]["ST01"]["observations"]["Cyl.AtA"] is False
    assert a["stations"]["ST02"]["observations"]["Cyl.AtA"] is True
    assert "Cyl.AtA" not in b["stations"]["ST01"]["observations"]
    s = next(s for s in p["project"]["stations"] if s["station"] == "ST01")
    assert s["condition_trees"]["Port.Extend_Req"] == ("ref", "Port", None, "Extend_Req")
    assert s["devices"]["Cyl"]["io"]["i_bAtA"] == "ST01_Cyl_AtA"


def test_legacy_trace_without_index_or_values_is_preserved():
    p = bp.create_project("旧项目", source="yaml", files=pair())
    pid, h = p["project_id"], p["spec_hash"]
    r = bp.replay(pid, [{}])
    for state in r["trace"][0]["stations"].values():
        del state["observations"]
    old = "f" * 32
    path = bp._root(pid) / "replays" / (old + ".json")
    bp._write(path, {**r, "replay_id": old})
    before = path.read_bytes()
    assert any(not row["sampled"] for row in bp.analysis_history(pid, h))
    record = bp.analysis_trace(pid, h, old)
    assert not record["summary"]["sampled"] and path.read_bytes() == before
    assert not bp._replay_summary({**r, "proposal_id": "draft"})
    assert not bp._replay_summary({**r, "station": "single"})
