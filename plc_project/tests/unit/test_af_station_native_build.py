"""Native build receipt helpers that can be checked without TIA Portal."""
from __future__ import annotations

import pytest

from tools import build_station_v19


def test_build_refuses_a_project_path_tia_would_reject_before_touching_anything(tmp_path) -> None:
    """TIA 限制“工程目录 + 工程名”不超过 143 个字符；在碰工作区和博途之前就报出来。"""
    deep = tmp_path / ("x" * 120) / ("y" * 40)
    with pytest.raises(ValueError, match="143"):
        build_station_v19.build(tmp_path / "no-such-workspace", deep, "AF_33b5bcce2c76")
    assert not deep.exists()


def test_stage_failure_keeps_the_stage_error() -> None:
    result = {"stages": [
        {"stage": "ob", "ok": True, "result": {}},
        {"stage": "ob", "ok": False, "result": {"error": {"message": "The block name 'Main' is invalid."}}},
    ]}
    assert build_station_v19._stage_failure(result) == "ob阶段失败：The block name 'Main' is invalid."


def test_stage_failure_names_the_blocks_that_failed_to_move() -> None:
    result = {"stages": [
        {"stage": "organize", "ok": False, "result": {"ok": False, "moved": [
            {"block": "IoImage", "group": "00_Global", "ok": True},
            {
                "block": "IoMapping",
                "group": "00_Global",
                "ok": False,
                "error": "Block 'IoMapping' IsConsistent=false. Compile the PLC software in TIA Portal, then retry.",
            },
        ]}},
    ]}
    assert build_station_v19._stage_failure(result) == (
        "organize阶段失败：IoMapping → 00_Global: "
        "Block 'IoMapping' IsConsistent=false. Compile the PLC software in TIA Portal, then retry."
    )


def test_stage_failure_without_any_stage() -> None:
    assert build_station_v19._stage_failure({"error": "bridge down"}) == "原生构建阶段失败：bridge down"
