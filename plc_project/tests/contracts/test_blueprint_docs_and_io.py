"""P2 contracts: Excel IO table, TIA PDF, host communication table parsing, and entity IO binding."""
from __future__ import annotations

import io
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_docs, blueprint_projects as bp
from plc_engine.af.station.spec import Workspace

KUKA_WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _make_xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for title, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=title)
        ws.title = title
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_tia_tag_pdf(rows: list[tuple[str, str, str, str]], *, table_name: str = "PLC_IO") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((75, 45), f"PLC tags > {table_name} [{len(rows)}]")
    page.insert_text((75, 65), "Name")
    page.insert_text((235, 65), "Data type")
    page.insert_text((320, 65), "Address")
    page.insert_text((650, 65), "Comment")
    for idx, (name, dtype, addr, comment) in enumerate(rows):
        y = 95 + idx * 20
        page.insert_text((85, y), name)
        page.insert_text((235, y), dtype)
        page.insert_text((320, y), addr)
        if comment:
            page.insert_text((650, y), comment)
    data = doc.tobytes()
    doc.close()
    return data


def _make_tia_db_pdf(db_name: str, db_num: int, rows: list[tuple[int, str, str, str, str, str]]) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    page.insert_text((75, 45), f"{db_name} [DB{db_num}]")
    page.insert_text((85, 65), "Static")
    page.insert_text((265, 65), "Offset")
    for idx, (level, name, dtype, offset, start_val, comment) in enumerate(rows):
        y = 95 + idx * 18
        x_name = 89.2 + level * 11.4
        page.insert_text((x_name, y), name)
        page.insert_text((210, y), dtype)
        page.insert_text((265, y), offset)
        if start_val:
            page.insert_text((318, y), start_val)
        page.insert_text((425, y), "False")
        if comment:
            page.insert_text((660, y), comment)
    data = doc.tobytes()
    doc.close()
    return data


def test_excel_io_table_upload_multi_sheet_and_rejects_bad_rows() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "IO表测试", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    xlsx = _make_xlsx({
        "输入表": [
            ["标签名", "物理地址", "数据类型", "工位", "说明"],
            ["DI_Clamp_AtA", "I0.0", "Bool", "ST60", "夹具A位"],
            ["AI_Batt_Volt", "%ID100", "Real", "ST60", "电池电压"],
        ],
        "输出表": [
            ["Name", "Logical Address", "Data Type", "Comment"],
            ["DQ_Clamp_CmdA", "Q0.0", "Bool", "夹具A命令"],
        ],
    })
    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("IO_List.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_kind": "auto"},
    )
    assert res.status_code == 200, res.text
    payload = res.json()["data"]
    assert payload["document"]["doc_kind"] == "io_excel"
    assert payload["document"]["stats"]["io_count"] == 3
    addrs = {e["name"]: e["logical_address"] for e in payload["facts"]["io_entries"]}
    assert addrs == {"DI_Clamp_AtA": "%I0.0", "AI_Batt_Volt": "%ID100", "DQ_Clamp_CmdA": "%Q0.0"}

    # Duplicate address inside one file fails closed with exact row diagnostics
    bad_xlsx = _make_xlsx({
        "Sheet1": [
            ["变量名", "地址"],
            ["SigA", "%I0.0"],
            ["SigB", "I0.0"],
        ]
    })
    bad_res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("Bad_Dup.xlsx", bad_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert bad_res.status_code == 422
    assert "duplicate_io_address" in bad_res.text

    listed = client.get(f"/api/v1/plc/af-workspace/projects/{pid}/documents").json()["data"]
    assert listed["facts_summary"]["doc_count"] == 1
    doc_id = listed["documents"][0]["doc_id"]
    deleted = client.delete(f"/api/v1/plc/af-workspace/projects/{pid}/documents/{doc_id}")
    assert deleted.status_code == 200
    assert deleted.json()["data"]["facts"]["io_entries"] == []


def test_tia_pdf_tag_table_and_std_db_layout_verification() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "PDF解析", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    tag_pdf = _make_tia_tag_pdf([
        ("DI_ToolPin1", "Bool", "%I2.0", "Tool pin 1"),
        ("DQ_EE_Trig", "Bool", "%Q2.0", "Trigger"),
    ])
    res_tag = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("PLC_Tags.pdf", tag_pdf, "application/pdf")},
    )
    assert res_tag.status_code == 200, res_tag.text
    assert res_tag.json()["data"]["document"]["doc_kind"] == "tia_pdf"
    assert len(res_tag.json()["data"]["facts"]["io_entries"]) == 2

    # Valid Standard-Access DB PDF (Bool at 0.0 -> Real aligned at 2.0)
    db_pdf = _make_tia_db_pdf("DB_Host_Ext", 1900, [
        (0, "Par", "Struct", "0.0", "", "Params"),
        (1, "SpeedLimit", "Real", "0.0", "120.0", "Max speed"),
        (0, "Sts", "Struct", "4.0", "", "Status"),
        (1, "ReadyFlag", "Bool", "4.0", "FALSE", "Station ready"),
    ])
    res_db = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("DB_Host_Ext.pdf", db_pdf, "application/pdf")},
    )
    assert res_db.status_code == 200, res_db.text
    facts = res_db.json()["data"]["facts"]
    assert len(facts["db_blocks"]) == 1
    assert any(item["field_name"] == "SpeedLimit" and item["direction"] == "param" for item in facts["host_comm"])

    # Tampered offset DB PDF must be rejected with GF_UPLOAD_PDF_LAYOUT_MISMATCH
    bad_db_pdf = _make_tia_db_pdf("DB_Bad", 1901, [
        (0, "FlagA", "Bool", "0.0", "FALSE", ""),
        (0, "SpeedBad", "Real", "0.1", "0.0", ""),
    ])
    res_bad = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("DB_Bad.pdf", bad_db_pdf, "application/pdf")},
    )
    assert res_bad.status_code == 422
    assert "GF_UPLOAD_PDF_LAYOUT_MISMATCH" in res_bad.text


def test_host_comm_table_upload_overlap_rejection_and_sync_to_db_host() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "上位机通信", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    comm_xlsx = _make_xlsx({
        "上位机点表": [
            ["数据块", "方向", "字段名", "数据类型", "偏移", "默认值", "说明"],
            ["DB_Host", "param", "TargetTorque", "Real", "0.0", "25.5", "目标扭矩"],
            ["DB_Host", "status", "CycleCount", "DInt", "4.0", "0", "循环计数"],
        ]
    })
    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("HostComm.xlsx", comm_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["document"]["doc_kind"] == "host_comm"
    host_comm = res.json()["data"]["facts"]["host_comm"]
    assert len(host_comm) == 2

    # Overlapping offset must fail closed
    overlap_xlsx = _make_xlsx({
        "Sheet1": [
            ["DB", "方向", "字段名", "类型", "偏移"],
            ["DB_Host", "param", "ValA", "Real", "0.0"],
            ["DB_Host", "param", "ValB", "Int", "2.0"],
        ]
    })
    bad = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("Overlap.xlsx", overlap_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert bad.status_code == 422
    assert "host_comm_offset_overlap" in bad.text

    # Apply parsed host_comm to project and verify 10_Global_DB_Host.scl compiles cleanly
    applied = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/host-comm/apply",
        json={
            "items": [
                {"field_name": "TargetTorque", "direction": "param", "data_type": "Real", "default": "25.5", "label": "目标扭矩"},
                {"field_name": "CycleCount", "direction": "status", "data_type": "DInt", "value": "Batt.SwapCount", "label": "循环计数"},
            ]
        },
    )
    assert applied.status_code == 200, applied.text
    host_scl = applied.json()["data"]["scl"]["generated/scl/10_Global_DB_Host.scl"]
    assert "TargetTorque : Real := 25.5;" in host_scl
    assert "CycleCount : DInt;" in host_scl
    assert applied.json()["data"]["manifest"]["af"]["violations"] == []


def test_kuka_end_to_end_excel_io_binding_generates_iomapping_and_tag_table() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "KUKA全绑定", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    ws = Workspace(KUKA_WORKSPACE)
    rows: list[list[object]] = [["Name", "Logical Address", "Data Type", "Dir", "Comment"]]
    in_byte, in_bit = 0, 0
    out_byte, out_bit = 0, 0
    id_byte = 100
    for sig_name, sig in ws.cell.signals.items():
        if sig.dir == "I":
            if sig.type == "Real":
                addr = f"%ID{id_byte}"
                id_byte += 4
            else:
                addr = f"%I{in_byte}.{in_bit}"
                in_bit += 1
                if in_bit == 8:
                    in_byte += 1
                    in_bit = 0
        else:
            addr = f"%Q{out_byte}.{out_bit}"
            out_bit += 1
            if out_bit == 8:
                out_byte += 1
                out_bit = 0
        rows.append([sig_name, addr, sig.type, sig.dir, sig.label])

    xlsx = _make_xlsx({"KUKA_IO": rows})
    up = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("KUKA_IO.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["data"]["document"]["stats"]["io_count"] == len(ws.cell.signals)

    view_res = client.get(f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings")
    assert view_res.status_code == 200, view_res.text
    view = view_res.json()["data"]
    assert view["summary"]["total"] == len(ws.cell.signals)
    assert view["summary"]["suggested_high"] == len(ws.cell.signals)

    # Reject invented physical address not present in uploaded docs
    first_in = next(name for name, sig in ws.cell.signals.items() if sig.dir == "I" and sig.type == "Bool")
    invented = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": first_in, "address": "%I99.7"}], "allow_manual": False},
    )
    assert invented.status_code == 422
    assert "unsourced_io_address" in invented.text

    # Reject direction mismatch
    wrong_dir = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": first_in, "address": "%Q0.0"}], "allow_manual": False},
    )
    assert wrong_dir.status_code == 422
    assert "io_direction_mismatch" in wrong_dir.text

    # Apply all high-confidence suggestions
    bindings = [
        {
            "signal": row["signal"],
            "address": row["suggestion"]["address"],
            "tag_name": row["suggestion"]["tag_name"],
        }
        for row in view["rows"]
    ]
    applied = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings/apply",
        json={"bindings": bindings, "allow_manual": False},
    )
    assert applied.status_code == 200, applied.text
    data = applied.json()["data"]
    assert data["io_binding"] == "bound"
    assert data["manifest"]["af"]["violations"] == []
    io_mapping = data["scl"]["generated/scl/10_Global_IoMapping.scl"]
    assert f'"IoImage".In.{first_in} := "{first_in}";' in io_mapping
    assert '"EE_Trigger" := "IoImage".Out.EE_Trigger;' in io_mapping

    # Re-compile workspace directly and verify PLC_IO.xml tag table is produced
    ws_bound = Workspace.from_files(bp.read_project(pid)["files"])
    assert len(blueprint_docs.list_documents(pid)["facts"]["io_entries"]) == len(ws.cell.signals)
    from plc_engine.af.station import build as af_build

    compiled = af_build.compile_workspace(ws_bound)
    tag_xml = compiled["files"]["generated/tags/PLC_IO.xml"]
    assert tag_xml.count("<SW.Tags.PlcTag ") == len(ws.cell.signals)
    assert "<LogicalAddress>%I0.0</LogicalAddress>" in tag_xml


def test_binding_rejects_type_and_form_mismatch_and_keeps_the_table_data_type() -> None:
    import yaml

    from gateway.app.services.plc import blueprint_io_binder
    from plc_engine.af.station import build as af_build
    from plc_engine.af.station.spec import SpecError

    facts = blueprint_docs.parse_io_spreadsheet_bytes(_make_xlsx({"IO": [
        ["Name", "Logical Address", "Data Type", "Comment"],
        ["ThrustLength", "%IW12", "Int", "推力缸长度"],
        ["IZ07ExtPos", "%I3.5", "Bool", "机器人快换盘夹紧"],
    ]}), "HR001_IO.xlsx")
    files = {rel: (KUKA_WORKSPACE / rel).read_text(encoding="utf-8") for rel in
             ("cell.yaml", "af-driver-registry.yaml", "stations/ST60.yaml")}

    def rejected(items: list[dict], **options: object) -> str:
        with pytest.raises(SpecError) as caught:
            blueprint_io_binder.apply_io_bindings(files, items, facts, **options)  # type: ignore[arg-type]
        return caught.value.diagnostics[0]["code"]

    # Type decides, not only direction: a Bool signal cannot take an Int word, a Real signal cannot take a Bool bit.
    assert rejected([{"signal": "EE_ToolPin1", "address": "%IW12"}]) == "io_type_mismatch"
    assert rejected([{"signal": "Batt_Voltage", "address": "%I3.5"}]) == "io_type_mismatch"
    # A manual address still has to be a bit for Bool and a byte, word or dword for anything else.
    assert rejected([{"signal": "EE_ToolPin1", "address": "%IW40", "manual": True}], allow_manual=True) == "io_address_form_mismatch"
    assert rejected([{"signal": "Batt_Voltage", "address": "%I9.0", "manual": True}], allow_manual=True) == "io_address_form_mismatch"

    # A Real signal may read an Int word; the PLC tag keeps the data type of the IO table.
    updated = blueprint_io_binder.apply_io_bindings(files, [{"signal": "Batt_Voltage", "address": "%IW12"}], facts)
    assert yaml.safe_load(updated["cell.yaml"])["signals"]["Batt_Voltage"]["data_type"] == "Int"
    compiled = af_build.compile_workspace(Workspace.from_files(updated))
    tag_xml = compiled["files"]["generated/tags/PLC_IO.xml"]
    assert "<DataTypeName>Int</DataTypeName>" in tag_xml
    assert "<LogicalAddress>%IW12</LogicalAddress>" in tag_xml
    assert '"IoImage".In.Batt_Voltage := "ThrustLength";' in compiled["files"]["generated/scl/10_Global_IoMapping.scl"]


def test_signal_io_data_type_needs_an_address_and_a_known_type() -> None:
    import yaml

    from plc_engine.af.station.spec import SpecError

    cell = yaml.safe_load((KUKA_WORKSPACE / "cell.yaml").read_text(encoding="utf-8"))
    files = {rel: (KUKA_WORKSPACE / rel).read_text(encoding="utf-8") for rel in
             ("cell.yaml", "af-driver-registry.yaml", "stations/ST60.yaml")}

    def code(data_type: str, address: str) -> str:
        cell["signals"]["EE_Trigger"].update({"address": address, "data_type": data_type})
        files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        with pytest.raises(SpecError) as caught:
            Workspace.from_files(files)
        return caught.value.diagnostics[0]["code"]

    assert code("Struct", "%Q5.7") == "invalid_io_data_type"
    assert code("Int", "") == "invalid_io_data_type"
