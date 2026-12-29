"""P2 contracts: Excel IO table, TIA PDF, host communication table parsing, and entity IO binding."""
from __future__ import annotations

import io
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_docs, blueprint_io_binder, blueprint_projects as bp
from plc_engine.af.station.spec import Workspace

KUKA_WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    # 上传 IO 表会自动绑定，规则对不上的会去问 AI；测试里默认不问，要验证 AI 推荐的用例自己打桩
    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", lambda unmatched, available: {})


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


def _make_tia_tag_pdf(
    rows: list[tuple[str, str, str, str]],
    *,
    table_name: str = "PLC_IO",
    declared_count: int | None = None,
) -> bytes:
    """TIA 打印版变量表。``declared_count`` 改写表头方括号里的条数（缺省等于行数），用来模拟丢行。"""
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    count = len(rows) if declared_count is None else declared_count
    page.insert_text((75, 45), f"PLC tags > {table_name} [{count}]")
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


def test_excel_io_table_adopts_only_physical_io_and_never_blocks_on_non_io_variables() -> None:
    """IO 表只采用物理 IO（%I/%Q）。中间变量、DB 变量、没写地址的符号只计数，不阻断上传。"""
    client = TestClient(app)
    pid = client.post("/api/v1/plc/af-workspace/projects", json={"name": "混合点表", "source": "kuka"}).json()["data"]["project_id"]
    upload = f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload"
    xlsx_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    mixed = _make_xlsx({
        "PLC Tags": [
            ["Name", "Path", "Logical Address", "Data Type", "Comment"],
            ["DI_Clamp_AtA", "PLC tags", "%I0.0", "Bool", "夹具A位"],
            ["AuxFlag1", "PLC tags", "%M26.0", "Bool", "中间变量"],
            ["Batt_Volt", "PLC tags", "%MW120", "Int", "中间变量"],
            ["Step_Word", "PLC tags", "%MD30", "DInt", "中间变量"],
            ["Recipe_No", "PLC tags", "%DB10.DBW2", "Int", "DB 变量"],
            ["DQ_Clamp_CmdA", "PLC tags", "%Q0.0", "Bool", "夹具A命令"],
            ["SymbolOnly", "PLC tags", "", "Bool", "没写地址的符号"],
        ]
    })
    res = client.post(upload, files={"file": ("PLCTags.xlsx", mixed, xlsx_type)}, data={"doc_kind": "auto"})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["document"]["stats"] == {"io_count": 2, "non_io_count": 5, "host_comm_count": 0, "db_count": 0}
    assert data["document"]["warnings"] == []
    assert [(e["name"], e["logical_address"]) for e in data["facts"]["io_entries"]] == [
        ("DI_Clamp_AtA", "%I0.0"),
        ("DQ_Clamp_CmdA", "%Q0.0"),
    ]
    listed = client.get(f"/api/v1/plc/af-workspace/projects/{pid}/documents").json()["data"]
    assert listed["facts_summary"]["io_count"] == 2
    assert listed["documents"][0]["stats"]["non_io_count"] == 5

    # 像物理 IO 但写法不合法的地址：同样按非 IO 处理，不阻断，但要有提醒
    odd = _make_xlsx({"Sheet1": [["变量名", "地址"], ["SigA", "%I0.0"], ["SigBad", "%I10"]]})
    res = client.post(upload, files={"file": ("Odd.xlsx", odd, xlsx_type)})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert (data["document"]["stats"]["io_count"], data["document"]["stats"]["non_io_count"]) == (1, 1)
    assert len(data["document"]["warnings"]) == 1
    assert "第 3 行 SigBad 地址 '%I10'" in data["document"]["warnings"][0]

    # 整张表只有中间变量：上传照样成功（0 个 IO 变量），后面的步骤可以继续
    only_aux = _make_xlsx({"Sheet1": [["变量名", "地址"], ["Aux1", "%M0.0"], ["Aux2", "%MW2"]]})
    res = client.post(upload, files={"file": ("OnlyAux.xlsx", only_aux, xlsx_type)})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert (data["document"]["stats"]["io_count"], data["document"]["stats"]["non_io_count"]) == (0, 2)
    assert "没有解析到物理 IO 变量" in data["document"]["warnings"][0]

    # 物理 IO 行自身的问题仍然拦住：没有变量名的 IO 点、空表
    nameless = _make_xlsx({"Sheet1": [["变量名", "地址"], ["", "%I0.1"]]})
    res = client.post(upload, files={"file": ("Nameless.xlsx", nameless, xlsx_type)})
    assert res.status_code == 422
    assert "io_missing_name" in res.text
    empty = _make_xlsx({"Sheet1": [["变量名", "地址"]]})
    res = client.post(upload, files={"file": ("Empty.xlsx", empty, xlsx_type)})
    assert res.status_code == 422
    assert "io_empty" in res.text


def test_blank_project_pdf_upload_reload_bad_file_and_remove() -> None:
    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    project = client.post(base, json={"name": "新建时上传", "source": "blank"}).json()["data"]
    assert not project["spec_hash"] and project["af_manifest"] is None and not project["scl"]
    root = f"{base}/{project['project_id']}"
    url = root + "/documents"
    pdf = _make_tia_tag_pdf([("Sensor", "Bool", "%I2.0", "Presence")])
    def upload(data):
        return client.post(url + "/upload", files={"file": ("PLC_IO.pdf", data, "application/pdf")})

    receipt = upload(pdf).json()["data"]
    assert receipt["auto_binding"]["skipped"] == "no_spec"
    meta = receipt["document"]
    assert meta["doc_id"] and meta["size_bytes"] == len(pdf)
    assert meta["stats"]["io_count"] == 1
    assert upload(b"bad file").status_code == 422
    assert client.get(url).json()["data"]["documents"] == [meta]
    assert client.get(root).json()["data"]["spec_hash"] == ""
    deleted = client.delete(f"{url}/{meta['doc_id']}").json()["data"]
    assert deleted["documents"] == [] and deleted["facts"]["io_entries"] == []


def test_tia_pdf_tag_table_and_std_db_layout_verification() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "PDF解析", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]
    saved = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    assert saved["af_manifest"]["violations"] == []
    assert saved["scl"] == proj["scl"] and len(saved["scl"]) > 12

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
    assert {row["field_name"]: row["offset"] for row in facts["host_comm"]} == {"SpeedLimit": "0", "ReadyFlag": "4"}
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


def test_tia_pdf_tag_table_counts_non_io_variables_instead_of_rejecting() -> None:
    """变量表 PDF 与 Excel 同一口径：只采用物理 IO，中间变量只计数；表头条数用“IO + 非 IO”对上即可。"""
    client = TestClient(app)
    pid = client.post("/api/v1/plc/af-workspace/projects", json={"name": "混合PDF", "source": "kuka"}).json()["data"]["project_id"]
    upload = f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload"
    rows = [
        ("DI_Start", "Bool", "%I0.0", "Start button"),
        ("AuxFlag", "Bool", "%M26.0", "Intermediate"),
        ("AI_Volt", "Real", "%ID100", "Battery voltage"),
        ("Setpoint", "Int", "%MW120", "Intermediate"),
        ("DQ_Lamp", "Bool", "%Q0.0", "Lamp"),
    ]

    res = client.post(upload, files={"file": ("PLCTags.pdf", _make_tia_tag_pdf(rows, table_name="PLCTags"), "application/pdf")})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["document"]["stats"] == {"io_count": 3, "non_io_count": 2, "host_comm_count": 0, "db_count": 0}
    assert data["document"]["warnings"] == []
    assert [(e["name"], e["logical_address"]) for e in data["facts"]["io_entries"]] == [
        ("DI_Start", "%I0.0"),
        ("AI_Volt", "%ID100"),
        ("DQ_Lamp", "%Q0.0"),
    ]
    # 中间变量那一行的符号名、数据类型、注释不能并进上面的物理 IO
    first = data["facts"]["io_entries"][0]
    assert (first["name"], first["data_type"], first["comment"]) == ("DI_Start", "Bool", "Start button")

    # 物理 IO 行真的丢了（表头比“IO + 非 IO”多）仍然拦住：拒绝静默丢行
    res = client.post(upload, files={"file": ("Lost.pdf", _make_tia_tag_pdf(rows, declared_count=7), "application/pdf")})
    assert res.status_code == 422
    assert "GF_UPLOAD_IO_SILENT_DROP" in res.text
    assert "物理 IO 3 条、非 IO 2 条" in res.text
    assert "其余 2 条未能识别" in res.text

    # 存量通道用的旧入口口径不变：条数对不上照样报错
    from gateway.app.services.plc import pdf_import

    _, _, errors = pdf_import.parse_pdf_bytes(_make_tia_tag_pdf(rows), "PLCTags.pdf")
    assert [e.code for e in errors] == ["GF_UPLOAD_IO_SILENT_DROP"]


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
    data = up.json()["data"]
    assert data["document"]["stats"]["io_count"] == len(ws.cell.signals)
    # 上传即自动绑定：符号名完全对上的点位不用人再点「推荐」和「采纳」
    auto = data["auto_binding"]
    assert {item["signal"] for item in auto["applied"]} == set(ws.cell.signals)
    assert {item["method"] for item in auto["applied"]} == {"rule"}
    assert {item["reason"] for item in auto["applied"]} == {"符号名完全匹配"}

    view_res = client.get(f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings")
    assert view_res.status_code == 200, view_res.text
    view = view_res.json()["data"]
    assert view["summary"]["total"] == len(ws.cell.signals)
    assert view["summary"]["bound"] == len(ws.cell.signals)
    assert view["summary"]["pending"] == 0
    assert all(row["auto_binding"] and row["auto_binding"]["method"] == "rule" for row in view["rows"])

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

    # Saving the same bindings by hand is allowed and changes nothing
    bindings = [
        {
            "signal": row["signal"],
            "address": row["address"],
            "tag_name": row["tag_name"],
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
    assert {row["signal"]: row["address"] for row in data["binding_view"]["rows"]} == {
        row["signal"]: row["address"] for row in view["rows"]
    }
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


def test_upload_auto_binds_confident_matches_only_and_never_overwrites(monkeypatch) -> None:
    """上传 IO 表后自动绑定：符号名对得上的和 AI 语义推荐的直接写入，其余留给人；人工绑过的不动。"""
    from gateway.app.services.plc import blueprint_io_binder

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    pid = client.post("/api/v1/plc/af-workspace/projects", json={"name": "自动绑定", "source": "kuka"}).json()["data"]["project_id"]

    # 先人工把 Batt_Voltage 绑到 %IW2：后面的自动绑定不能改它
    manual = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": "Batt_Voltage", "address": "%IW2", "manual": True}], "allow_manual": True},
    )
    assert manual.status_code == 200, manual.text
    hash_before_manual = client.get(f"{base}/{pid}").json()["data"]["spec_hash"]

    rows: list[list[object]] = [
        ["Name", "Logical Address", "Data Type", "Dir", "Comment"],
        ["EE_Trigger", "%Q0.0", "Bool", "Q", ""],       # 符号名完全一致：规则高置信，自动绑
        ["Zyl1_Schutz_Aus", "%Q0.1", "Bool", "Q", ""],  # 名字对不上，只能靠 AI 语义
        ["Dock9_ToolPosA", "%I0.0", "Bool", "I", ""],   # 只是关键词沾边：留给人
        ["Batt_Voltage", "%IW4", "Real", "I", ""],      # 已有人工绑定，不能被覆盖
        ["HMI_Lamp", "%Q0.2", "Bool", "Q", ""],         # AI 想把它给一个输入信号：方向不符，必须拦下
    ]
    seen: dict[str, list[str]] = {}

    def fake_llm(unmatched: list[dict], available: list[dict]) -> dict[str, str]:
        seen["unmatched"] = [item["signal"] for item in unmatched]
        seen["candidates"] = sorted(entry["name"] for entry in available)
        by_name = {entry["name"]: entry["id"] for entry in available}
        return {"Dock1_ProtExt": by_name["Zyl1_Schutz_Aus"], "BattSt_SwapDone": by_name["HMI_Lamp"]}

    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", fake_llm)
    xlsx = _make_xlsx({"IO": rows})
    up = client.post(
        f"{base}/{pid}/documents/upload",
        files={"file": ("IO.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up.status_code == 200, up.text
    auto = up.json()["data"]["auto_binding"]
    applied = {item["signal"]: item for item in auto["applied"]}
    assert set(applied) == {"EE_Trigger", "Dock1_ProtExt"}
    assert (applied["EE_Trigger"]["method"], applied["EE_Trigger"]["reason"]) == ("rule", "符号名完全匹配")
    assert (applied["Dock1_ProtExt"]["method"], applied["Dock1_ProtExt"]["address"]) == ("ai", "%Q0.1")
    assert auto["spec_hash"] != hash_before_manual
    # AI 只看还没匹配上的信号，候选里也没有已被占用的地址
    assert "EE_Trigger" not in seen["unmatched"] and "Batt_Voltage" not in seen["unmatched"]
    assert "Zyl1_Schutz_Aus" in seen["candidates"] and "EE_Trigger" not in seen["candidates"]

    view = client.get(f"{base}/{pid}/io-bindings").json()["data"]
    by_signal = {row["signal"]: row for row in view["rows"]}
    assert by_signal["EE_Trigger"]["status"] == "bound" and by_signal["EE_Trigger"]["auto_binding"]["method"] == "rule"
    assert by_signal["Dock1_ProtExt"]["status"] == "bound"
    assert by_signal["Dock1_ProtExt"]["auto_binding"]["reason"] == "AI 语义推荐匹配"
    assert by_signal["Batt_Voltage"]["address"] == "%IW2" and by_signal["Batt_Voltage"]["auto_binding"] is None
    assert by_signal["BattSt_SwapDone"]["address"] == ""
    assert by_signal["Dock1_ToolPosA"]["status"] == "suggested" and by_signal["Dock1_ToolPosA"]["address"] == ""
    assert view["summary"]["bound"] == 3


def test_auto_binding_endpoint_binds_only_what_is_left_and_forgets_rebound_signals(monkeypatch) -> None:
    from gateway.app.services.plc import blueprint_io_binder

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    pid = client.post("/api/v1/plc/af-workspace/projects", json={"name": "按需自动绑定", "source": "kuka"}).json()["data"]["project_id"]
    rows: list[list[object]] = [
        ["Name", "Logical Address", "Data Type", "Dir", "Comment"],
        ["EE_Trigger", "%Q0.0", "Bool", "Q", ""],
        ["Zyl1_Schutz_Aus", "%Q0.1", "Bool", "Q", ""],
    ]
    hash0 = client.get(f"{base}/{pid}").json()["data"]["spec_hash"]
    xlsx = _make_xlsx({"IO": rows})
    up = client.post(
        f"{base}/{pid}/documents/upload",
        files={"file": ("IO.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up.status_code == 200, up.text
    # 没配 AI 时只绑规则高置信的那一个
    assert [item["signal"] for item in up.json()["data"]["auto_binding"]["applied"]] == ["EE_Trigger"]
    hash1 = client.get(f"{base}/{pid}").json()["data"]["spec_hash"]

    def fake_llm(unmatched: list[dict], available: list[dict]) -> dict[str, str]:
        by_name = {entry["name"]: entry["id"] for entry in available}
        return {"Dock1_ProtExt": by_name["Zyl1_Schutz_Aus"]}

    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", fake_llm)
    again = client.post(f"{base}/{pid}/io-bindings/auto", json={"use_llm": True})
    assert again.status_code == 200, again.text
    second = again.json()["data"]
    assert [item["signal"] for item in second["applied"]] == ["Dock1_ProtExt"]
    assert second["applied"][0]["method"] == "ai" and second["skipped"] == ""
    hash2 = client.get(f"{base}/{pid}").json()["data"]["spec_hash"]
    assert len({hash0, hash1, hash2}) == 3

    # 没有可绑的了：不再产生新版本
    idle = client.post(f"{base}/{pid}/io-bindings/auto", json={"use_llm": True}).json()["data"]
    assert idle["applied"] == [] and idle["skipped"] == "no_match"
    assert client.get(f"{base}/{pid}").json()["data"]["spec_hash"] == hash2

    # 人工改绑之后，这一行不再标成 AI 自动绑定
    rebound = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": "Dock1_ProtExt", "address": "%Q9.7", "manual": True}], "allow_manual": True},
    )
    assert rebound.status_code == 200, rebound.text
    rows_after = {row["signal"]: row for row in rebound.json()["data"]["binding_view"]["rows"]}
    assert rows_after["Dock1_ProtExt"]["address"] == "%Q9.7" and rows_after["Dock1_ProtExt"]["auto_binding"] is None
    assert rows_after["EE_Trigger"]["auto_binding"]["method"] == "rule"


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


def test_reviewed_tags_only_bind_exactly_and_manual_interfaces_stay_open(monkeypatch):
    from types import SimpleNamespace
    from plc_engine.af.station.spec import SignalSpec

    def output(n, **kwargs):
        return SignalSpec(dir="Q", station=n, component="Rotary", label="压紧缸", **kwargs)

    ws = SimpleNamespace(cell=SimpleNamespace(stations={1:"A", 2:"B"}, signals={
        "ST01_Ext": output(1, tag_name="QZ04ExtEvt"),
        "ST02_Ext": output(2), "ST01_ID": output(1, manual_only=True),
    }))
    facts = blueprint_docs.parse_tia_pdf_bytes(_make_tia_tag_pdf([
        ("QZ01ExtEvt", "Bool", "%Q4.0", "Push"),
        ("QZ04ExtEvt", "Bool", "%Q4.6", "A"),
    ]), "PLC_IO.pdf")
    def fake_llm(unmatched, available):
        return {name: available[0]["id"] for name in ws.cell.signals}
    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", fake_llm)
    a, b, manual = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=True)["rows"]
    assert a["suggestion"]["address"] == "%Q4.6" and a["suggestion"]["source"] == "rule"
    assert b["suggestion"]["requires_review"]
    assert manual["suggestion"] is None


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


def test_blueprint_docs_hardening_arrays_io_headers_filename_and_single_parse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from plc_engine.af.station.spec import SpecError

    # 1. Packed Array[a..b] of Bool bit size & negative bounds, plus non-overlapping host_comm
    assert blueprint_docs._bit_size("Array[0..7] of Bool") == 8
    assert blueprint_docs._bit_size("Array[-5..5] of Bool") == 11
    csv_bytes = (
        "DB,方向,字段名,类型,偏移\n"
        "DB_Host,status,Flags,Array[0..7] of Bool,0.0\n"
        "DB_Host,status,NextByte,Byte,1.0\n"
    ).encode("utf-8")
    parsed_hc = blueprint_docs.parse_host_comm_bytes(csv_bytes, "packed.csv")
    assert len(parsed_hc["host_comm"]) == 2

    # 2. _normalize_io_address accepts %IX/%QX and rejects bit > 7
    assert blueprint_docs._normalize_io_address("%IX0.0") == ("%I0.0", "I", "")
    assert blueprint_docs._normalize_io_address("%QX2.7") == ("%Q2.7", "Q", "")
    assert blueprint_docs._normalize_io_address("%I0.8") is None
    assert blueprint_docs._normalize_io_address("%IX0.8") is None

    # 3. _find_header scans up to 25 rows, and upload_document sanitizes filename & parses workbook once
    padded_rows = [["note"] for _ in range(18)] + [
        ["Name", "Logical Address", "Data Type", "Comment"],
        ["DI_LateHeader", "%IX1.0", "Bool", "Row 20"],
    ]
    xlsx = _make_xlsx({"Sheet1": padded_rows})
    client = TestClient(app)
    pid = client.post("/api/v1/plc/af-workspace/projects", json={"name": "上传加固", "source": "blank"}).json()["data"]["project_id"]

    orig_read = blueprint_docs._read_tabular_sheets
    read_calls = {"count": 0}

    def counted_read(data: bytes, filename: str):
        read_calls["count"] += 1
        return orig_read(data, filename)

    monkeypatch.setattr(blueprint_docs, "_read_tabular_sheets", counted_read)
    res = blueprint_docs.upload_document(pid, 'bad<name>:?*.xlsx', xlsx, doc_kind="auto")
    assert read_calls["count"] == 1
    assert res["document"]["stats"]["io_count"] == 1
    assert res["parsed"]["io_entries"][0]["logical_address"] == "%I1.0"
    assert all(ch not in res["document"]["filename"] for ch in '<>:"/\\|?*')

    # 4. Upload max MB enforcement
    from gateway.app import config

    monkeypatch.setattr(config, "get_settings", lambda: type("S", (), {"plc_upload_max_mb": 1})())
    with pytest.raises(SpecError) as exc_big:
        blueprint_docs.upload_document(pid, "huge.csv", b"a" * (1024 * 1024 + 10))
    assert exc_big.value.diagnostics[0]["code"] == "file_too_large"


def test_db_import_and_pdf_import_hardening() -> None:
    from gateway.app.services.plc import db_import, pdf_import

    scl = """
(* Multiline header comment
DATA_BLOCK "FakeIgnored"
END_DATA_BLOCK
*)
DATA_BLOCK "DB_Complex"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   STRUCT
      "Quoted Flag" { ExternalAccessible := 'False' } : Bool := FALSE; // 'http://example.com'
      Items : Array[0..2] of Struct
         Id : Int;
      END_STRUCT;
      Url : String := 'http://not-a-comment'; // real comment
      AfterArray : Int := 42;
   END_STRUCT;
BEGIN
   "Quoted Flag" := TRUE;
END_DATA_BLOCK
"""
    unit = db_import.parse_db_scl(scl)
    assert unit["name"] == "DB_Complex"
    assert unit["optimized_access"] == "FALSE"
    by_name = {m["name"]: m for m in unit["interface"]}
    assert "Quoted Flag" in by_name
    assert by_name["Quoted Flag"]["comment"] == "'http://example.com'"
    assert by_name["Url"]["initial_value"] == "'http://not-a-comment'"
    assert by_name["Url"]["comment"] == "real comment"
    assert "Items" in by_name
    assert by_name["AfterArray"]["initial_value"] == "42"

    # Page cap in pdf_import
    doc = pymupdf.open()
    for _ in range(301):
        doc.new_page(width=200, height=200)
    big_pdf = doc.tobytes()
    doc.close()
    _, _, errs, _ = pdf_import.parse_pdf_bytes_detailed(big_pdf, "too_many.pdf")
    assert errs and errs[0].code == "GF_UPLOAD_PDF_TOO_MANY_PAGES"
