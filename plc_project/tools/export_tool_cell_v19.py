"""Create a new V19 symbolic acceptance project using the existing Openness CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from agents.plc.tia.openness_cli import openness_cli
from gateway.app.services.plc.tia_delivery import _render_ob_xml
from plc_engine.af.tool_cell import ToolCell, Run, advance, interview, scenario
from plc_engine.af.tool_cell_emit import emit, EVENTS, PHASES
from tools.probe_kuka_job_cell import DECISIONS


def acceptance_source(cell: ToolCell) -> str:
    """Generate assertions from independent Python execution of each acknowledged event."""
    events = scenario(cell)
    for task, tool in (("J08", "A"), ("J09", "C")):
        events += [{"kind": kind, "task": task, "tool": tool, "program": "W1"}
                   for kind in ("job", "tool_verified", "work_ready", "done", "host_ack")]
    run = Run()
    cases = []
    phase_codes = {value: key for key, value in PHASES.items()}
    for index, event in enumerate(events):
        run = advance(cell, run, event, ["P30"])
        service = {"battery": 1, "attachment": 2}.get(event.get("value"), 0)
        point = 30 if event.get("value") == "P30" else 0
        cases.append(f'''        {index}:
            "DB_ST60_Data"(I_Event := {EVENTS[event["kind"]]}, I_Task := {int(event["task"][1:])},
                I_Tool := {ord(event["tool"])-64}, I_Program := 1, I_Service := {service},
                I_RequestSeq := 1, I_Point := {point}, I_PointValid := TRUE);
            #Failed := #Failed OR "DB_ST60_Data".Rejected
                OR ("DB_ST60_Data".Phase <> {phase_codes[run.phase]})
                OR ("DB_ST60_Data".PendingBattery <> {str("battery" in run.pending).upper()})
                OR ("DB_ST60_Data".PendingAttachment <> {str("attachment" in run.pending).upper()});
''')
    dispatch = emit(cell)["artifacts"]["generated/scl/FB_ToolCell_Dispatch.scl"].replace(
        '"FB_ToolCell_Dispatch"', '"FB_ST60_Auto"'
    )
    return dispatch + '''
DATA_BLOCK "DB_ST60_Data"
{ S7_Optimized_Access := 'TRUE' }
"FB_ST60_Auto"
BEGIN
END_DATA_BLOCK

FUNCTION_BLOCK "FB_AF_Main"
{ S7_Optimized_Access := 'TRUE' }
VAR_OUTPUT
    Passed : Bool;
    Failed : Bool;
    Step : Int;
END_VAR
BEGIN
    IF NOT #Failed AND NOT #Passed THEN
        CASE #Step OF
''' + "".join(cases) + f'''
        END_CASE;
        IF NOT #Failed THEN #Step := #Step + 1; END_IF;
        #Passed := (#Step = {len(events)}) AND NOT #Failed;
    END_IF;
END_FUNCTION_BLOCK

DATA_BLOCK "FB_AF_Main_DB"
{{ S7_Optimized_Access := 'TRUE' }}
"FB_AF_Main"
BEGIN
END_DATA_BLOCK
'''


def acceptance_ob() -> str:
    xml = _render_ob_xml(
        ob_name="Main", ob_number=1, secondary_type="ProgramCycle",
        call_db="FB_AF_Main_DB", title="Symbolic KUKA acceptance", tia_version="V19",
    )
    return re.sub(
        r"<MultilingualTextItem\b[^>]*>.*?</MultilingualTextItem>",
        lambda match: match.group() if "<Culture>en-US</Culture>" in match.group() else "",
        xml, flags=re.DOTALL,
    )


def export(output: Path) -> dict:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    project_dir = output / "KUKA_AI_Cell"
    if project_dir.exists():
        raise FileExistsError(f"目标工程已存在，请指定新的输出目录：{project_dir}")
    cell = interview(ToolCell(), DECISIONS)
    receipt = {
        "scope": "Symbolic offline dispatcher and assertion harness",
        "tia_version": "V19", "cpu": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5",
        "spec_hash": cell.digest(), "hardware_bindings": "pending",
        "runtime_assertions": "not_executed", "ok": False,
    }
    receipt_path = output / "tool-cell-native-receipt.json"
    for name, content in emit(cell)["artifacts"].items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    source = output / "KUKA_AI_Acceptance.scl"
    source.write_text(acceptance_source(cell), encoding="utf-8-sig")
    ob = output / "OB1.xml"
    ob.write_text(acceptance_ob(), encoding="utf-8")
    receipt["source_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    receipt["ob_sha256"] = hashlib.sha256(ob.read_bytes()).hexdigest()
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        result = openness_cli(
            "build-offline-project", "--dir", str(output), "--name", "KUKA_AI_Cell",
            "--type-id", receipt["cpu"], "--scl", str(source), "--ob", str(ob),
            "--archive-dir", str(output / "archive"), timeout_s=600,
        )
        receipt["native"] = result
        receipt["project"] = str(project_dir / "KUKA_AI_Cell.ap19")
        receipt["ok"] = bool(result.get("ok"))
        if receipt["ok"]:
            listing = next(stage["result"] for stage in result["stages"] if stage["stage"] == "blocks")
            actual = {block["name"] for block in listing["blocks"]}
            expected = {"Main", "FB_AF_Main", "FB_AF_Main_DB", "FB_ST60_Auto", "DB_ST60_Data"}
            missing = sorted(expected - actual)
            if missing:
                receipt["ok"] = False
                receipt["error"] = f"重开工程缺少预期块：{missing}"
        archive = output / "archive" / "KUKA_AI_Cell.zap19"
        if receipt["ok"]:
            receipt["archive"] = str(archive)
            receipt["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    except Exception as exc:
        receipt["error"] = str(exc)
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False), flush=True)
    return receipt



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    result = export(options.output)
    raise SystemExit(0 if result["ok"] else 1)
