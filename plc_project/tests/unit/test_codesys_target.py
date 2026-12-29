"""Standard CODESYS V3.5 L1 Automation Framework target tests & cross-target parity."""
from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import yaml

from gateway.app.services.plc import station_workspace as svc
from plc_engine.af.station import build as af_build
from plc_engine.af.station.spec import Workspace
from plc_engine.targets import codesys, compile_af
from plc_engine.targets.codesys import lint as cds_lint
from plc_engine.targets.codesys.tc6_xml import TC6_NS
from plc_engine.targets.codesys.transpile import to_codesys_io_address
from tests.unit.test_af_station_types import _files

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


@pytest.fixture(scope="module")
def kuka_bundle() -> tuple[dict, dict]:
    ws = Workspace(WORKSPACE)
    return af_build.compile_workspace(ws), codesys.compile_workspace(ws)


def test_codesys_compile_is_deterministic_and_honest_l1(kuka_bundle) -> None:
    _, first = kuka_bundle
    second = codesys.compile_workspace(Workspace(WORKSPACE))
    assert first["files"] == second["files"]
    manifest = first["manifest"]
    assert manifest["brand"] == "openControl"
    assert manifest["target"] == "codesys_v3.5"
    assert manifest["delivery_level"] == "L1"
    assert manifest["ide_compiled"] is False
    assert manifest["lint_passed"] is True
    assert first["lint_report"]["violations"] == []


def test_codesys_preserves_af_hierarchy_and_startup_order(kuka_bundle) -> None:
    _, bundle = kuka_bundle
    files = bundle["files"]
    groups = json.loads(files["generated/codesys/block-groups.json"])
    folders = set(groups.values())
    assert {"00_Global", "01_CentralFunctions", "99_Library"} <= folders
    assert any(f.startswith("02_Units/") for f in folders)

    startup = files["generated/codesys/pou/01_CentralFunctions/PRG_AF_Startup.st"]
    pos_c = startup.index("CentralFunctions_Init();")
    pos_u = startup.index("U1_ST60_Init();")
    pos_e = startup.index("U1Em1_ST60_Init();")
    assert pos_c < pos_u < pos_e

    main = files["generated/codesys/pou/01_CentralFunctions/PRG_AF_Main.st"]
    assert "PRG_AF_Startup();" in main
    assert "PRG_IoRead();" in main
    assert "CentralFunctions_DB();" in main
    assert "U1_ST60_CallUnit_DB();" in main
    assert "U1Em1_ST60_CallEquipment_DB();" in main
    assert "PRG_IoWrite();" in main
    assert (
        main.index("PRG_IoRead()")
        < main.index("CentralFunctions_DB()")
        < main.index("U1_ST60_CallUnit_DB()")
        < main.index("U1Em1_ST60_CallEquipment_DB()")
        < main.index("PRG_IoWrite()")
    )
    assert bundle["manifest"]["verification"]["ironplc"]["scope"] == "helpers_only"
    assert bundle["manifest"]["verification"]["full_st_static"]["passed"] is True


def test_codesys_strips_all_siemens_constructs(kuka_bundle) -> None:
    _, bundle = kuka_bundle
    files = bundle["files"]
    robot = files["generated/codesys/pou/99_Library/FB_AF_RobotJob.st"]
    assert "((i_Sts.StsBits AND BYTE#16#01) <> 0)" in robot
    assert "((i_Sts.StsBits AND BYTE#16#02) <> 0)" in robot
    assert "#((" not in robot
    assert "B#16#" not in robot
    assert ".%X" not in robot

    batt = files["generated/codesys/pou/99_Library/FB_AF_BatteryMon.st"]
    batt_code = "\n".join(line.split("//", 1)[0] for line in batt.splitlines())
    assert "AF_ReadSysTime()" in batt_code
    assert "AF_DiffTime(" in batt_code
    assert "RD_SYS_T" not in batt_code
    assert "T_DIFF" not in batt_code
    assert "DTL" not in batt_code

    hmi = files["generated/codesys/gvl/02_Units/U1_ST60/U1Em1_ST60/U1Em1_ST60_HmiInterface.st"]
    assert "ARRAY[1..3] OF ST_U1Em1_ST60_HmiInterface_Dock" in hmi
    assert "STRUCT" not in hmi


def test_codesys_tc6_xml_is_valid_with_af_structure(kuka_bundle) -> None:
    _, bundle = kuka_bundle
    xml_text = bundle["files"]["generated/codesys/project.xml"]
    root = ET.fromstring(xml_text)
    assert root.tag == f"{{{TC6_NS}}}project"
    ns = {"tc6": TC6_NS}
    assert root.find("tc6:fileHeader", ns).attrib["productName"] == "openControl"
    assert root.find("tc6:contentHeader/tc6:coordinateInfo", ns) is not None
    duts = {el.attrib["name"] for el in root.findall("tc6:types/tc6:dataTypes/tc6:dataType", ns)}
    pous = {el.attrib["name"] for el in root.findall("tc6:types/tc6:pous/tc6:pou", ns)}
    gvls = {
        el.attrib["name"]
        for el in root.findall(
            "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:globalVars",
            ns,
        )
    }
    assert "UDT_AF_Alarm" in duts
    assert "ST_U1Em1_ST60_HmiInterface_Dock" in duts
    assert {"PRG_AF_Main", "PRG_AF_Startup", "PRG_IoRead", "PRG_IoWrite", "U1Em1_ST60_Sequence"} <= pous
    assert {"GVL_IO", "GVL_AF_Instances", "IoImage", "Units", "DB_Host"} <= gvls
    assert "projectstructure" in xml_text
    assert "qualified_only" in xml_text


def test_cross_target_parity_siemens_vs_codesys(kuka_bundle) -> None:
    siemens_bundle, codesys_bundle = kuka_bundle
    assert siemens_bundle["manifest"]["spec_hash"] == codesys_bundle["manifest"]["spec_hash"]
    assert siemens_bundle["alarms"] == codesys_bundle["alarms"]
    assert siemens_bundle["files"]["generated/signals.csv"] == codesys_bundle["files"]["generated/codesys/signals.csv"]
    assert siemens_bundle["files"]["generated/alarms.json"] == codesys_bundle["files"]["generated/codesys/alarms.json"]
    s_steps = {e.get("step") for e in json.loads(siemens_bundle["files"]["generated/source-map.json"])["entries"] if e.get("step") is not None}
    c_steps = {e.get("step") for e in codesys_bundle["source_map"]["entries"] if e.get("step") is not None}
    assert s_steps == c_steps
    assert len(c_steps) > 10


def test_io_address_normalization_and_isolation() -> None:
    assert to_codesys_io_address("%I0.2") == "%IX0.2"
    assert to_codesys_io_address("%Q1.0") == "%QX1.0"
    assert to_codesys_io_address("%IW64") == "%IW64"
    assert to_codesys_io_address("%QD10") == "%QD10"

    files = _files()
    cell = yaml.safe_load(files["cell.yaml"])
    bound = False
    for name, sig in cell["signals"].items():
        if sig.get("dir") == "I" and not bound:
            sig["address"] = "%I0.0"
            sig["type"] = "Bool"
            bound = True
        elif sig.get("dir") == "Q":
            sig["address"] = "%Q0.0"
            sig["type"] = "Bool"
            break
    files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True)
    ws = Workspace.from_files(files)
    bundle = codesys.compile_workspace(ws)
    gvl_io = bundle["files"]["generated/codesys/gvl/00_Global/GVL_IO.st"]
    io_read = bundle["files"]["generated/codesys/pou/00_Global/PRG_IoRead.st"]
    io_write = bundle["files"]["generated/codesys/pou/00_Global/PRG_IoWrite.st"]
    assert "AT %IX0.0 : BOOL;" in gvl_io
    assert "AT %QX0.0 : BOOL;" in gvl_io
    assert "IoImage.In." in io_read and "GVL_IO." in io_read
    assert "IoImage.Out." not in io_read
    assert "GVL_IO." in io_write and "IoImage.Out." in io_write
    assert "IoImage.In." not in io_write


@pytest.mark.parametrize("alias", ["codesys", "codesys_v3", "codesys_v35"])
def test_target_routing_and_gateway_preview(monkeypatch, alias: str) -> None:
    monkeypatch.setenv("PLC_AF_TARGET", alias)
    ws = Workspace(WORKSPACE)
    target, bundle = compile_af(ws)
    assert target == "codesys"
    assert bundle["manifest"]["delivery_level"] == "L1"

    files = {
        path: ws.read_bytes(path).decode("utf-8")
        for path in ["af-driver-registry.yaml", "cell.yaml", *ws.station_rel_paths()]
    }
    preview = svc.preview(files)
    assert preview["generator"] == "codesys"
    assert preview["delivery_level"] == "L1"
    assert preview["lint_report"]["passed"] is True
    assert "<project" in preview["tc6_xml"]
    assert any(k.endswith("PRG_AF_Main.st") for k in preview["st"])


def test_codesys_lint_catches_real_violations(kuka_bundle) -> None:
    _, bundle = kuka_bundle
    groups = json.loads(bundle["files"]["generated/codesys/block-groups.json"])
    source_map = bundle["source_map"]

    def run(mutator) -> set[str]:
        mutated = dict(bundle["files"])
        mutator(mutated)
        return {v["rule"] for v in cds_lint.lint_codesys(mutated, groups, source_map)}

    seq_key = "generated/codesys/pou/02_Units/U1_ST60/U1Em1_ST60/U1Em1_ST60_Sequence.st"
    assert "CDS-01" in run(lambda f: f.__setitem__(seq_key, f[seq_key].replace("END_FUNCTION_BLOCK", "x : TON_TIME;\nEND_FUNCTION_BLOCK")))
    assert "CDS-02" in run(lambda f: f.__setitem__(seq_key, f[seq_key].replace("END_FUNCTION_BLOCK", "a := #((1=1));\nEND_FUNCTION_BLOCK")))
    assert "CDS-04" in run(lambda f: f.__setitem__(seq_key, f[seq_key].replace("END_FUNCTION_BLOCK", "a := %IX0.0;\nEND_FUNCTION_BLOCK")))
    assert "CDS-07" in run(lambda f: f.__setitem__(seq_key, f[seq_key].replace("END_FUNCTION_BLOCK", "a := IoImage.In.X;\nEND_FUNCTION_BLOCK")))
    assert "CDS-08" in run(lambda f: f.__setitem__(seq_key, f[seq_key].replace("END_FUNCTION_BLOCK", "DataFromSafety.Ok := FALSE;\nEND_FUNCTION_BLOCK")))
    assert "CDS-09" in run(lambda f: f.__setitem__("generated/codesys/project.xml", "<broken"))
