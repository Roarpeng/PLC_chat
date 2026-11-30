"""Deterministic symbolic dispatcher source for offline TIA review.

I_Event is a one-scan pulse produced by the future verified protocol adapter.
No physical addresses or robot trajectory are inferred by this emitter.
"""
from dataclasses import asdict
import hashlib
import json

import yaml

from plc_engine.af.tool_cell import ToolCell, FIELD_QUESTIONS


EVENTS = {"job": 1, "tool_verified": 2, "work_ready": 3, "request": 4, "pause_ack": 5,
          "service_start": 6, "service_verified": 7, "pc_resume_point": 8,
          "returned": 9, "resumed": 10, "done": 11, "host_ack": 12,
          "fault": 13, "disconnect": 14, "cancel": 15}
PHASES = {0: "idle", 10: "taking", 20: "to_work", 30: "working", 40: "pausing",
          50: "service", 60: "await_resume", 70: "returning", 80: "await_robot_resume",
          90: "completed", 999: "fault"}


def emit(cell: ToolCell) -> dict:
    if cell.execution_questions():
        raise ValueError("调度决定尚未满足执行契约")
    choose = """IF #PendingBattery THEN #ExpectedService := 1;
    ELSIF #PendingAttachment THEN #ExpectedService := 2; END_IF;"""
    if cell.decisions["service_order"][0] == "attachment":
        choose = """IF #PendingAttachment THEN #ExpectedService := 2;
    ELSIF #PendingBattery THEN #ExpectedService := 1; END_IF;"""
    source = '''FUNCTION_BLOCK "FB_ToolCell_Dispatch"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 1.0
VAR_INPUT
    I_Event : Int;
    I_Task : DInt;
    I_Tool : Int;
    I_Program : DInt;
    I_Service : Int;
    I_RequestSeq : DInt;
    I_Point : DInt;
    I_PointValid : Bool;
END_VAR
VAR_OUTPUT
    Phase : Int := 0;
    Task : DInt;
    Tool : Int;
    Program : DInt;
    PendingBattery : Bool;
    PendingAttachment : Bool;
    ActiveService : Int;
    ResumePoint : DInt;
    Rejected : Bool;
    BlockCode : Word;
END_VAR
VAR
    LastTask : DInt;
    BatterySeq : DInt;
    AttachmentSeq : DInt;
END_VAR
VAR_TEMP
    ExpectedService : Int;
    Fresh : Bool;
END_VAR
BEGIN
    #Rejected := FALSE;
    #ExpectedService := 0;
    #Fresh := FALSE;
    __CHOOSE__
    IF #I_Event <> 0 THEN
        IF #I_Event = 1 THEN
            IF #Phase = 0 AND #I_Task > #LastTask AND #I_Tool >= 1 AND #I_Tool <= 3 AND #I_Program > 0 THEN
                #Task := #I_Task; #Tool := #I_Tool; #Program := #I_Program;
                #BatterySeq := 0; #AttachmentSeq := 0; #Phase := 10;
            ELSIF #Phase <> 0 AND #I_Task = #Task AND #I_Tool = #Tool AND #I_Program = #Program THEN
                #Task := #Task;
            ELSE #Rejected := TRUE;
            END_IF;
        ELSIF #I_Task <> #Task OR #I_Tool <> #Tool OR #Phase = 0 THEN
            #Rejected := TRUE;
        ELSE
            CASE #I_Event OF
                2: IF #Phase = 10 THEN #Phase := 20; ELSE #Rejected := TRUE; END_IF;
                3: IF #Phase = 20 THEN #Phase := 30; ELSE #Rejected := TRUE; END_IF;
                4:
                    IF #Phase = 30 OR #Phase = 40 OR #Phase = 50 OR #Phase = 60 OR #Phase = 70 OR #Phase = 80 THEN
                        IF #I_Service = 1 AND #I_RequestSeq > #BatterySeq THEN
                            #BatterySeq := #I_RequestSeq; #PendingBattery := TRUE; #Fresh := TRUE;
                        ELSIF #I_Service = 2 AND #I_RequestSeq > #AttachmentSeq THEN
                            #AttachmentSeq := #I_RequestSeq; #PendingAttachment := TRUE; #Fresh := TRUE;
                        ELSIF (#I_Service <> 1 AND #I_Service <> 2) OR #I_RequestSeq <= 0 THEN
                            #Rejected := TRUE;
                        END_IF;
                        IF #Fresh AND (#Phase = 30 OR #Phase = 60 OR #Phase = 70 OR #Phase = 80) THEN
                            #Phase := 40; #ResumePoint := 0;
                        END_IF;
                    ELSE #Rejected := TRUE;
                    END_IF;
                5: IF #Phase = 40 THEN #Phase := 50; ELSE #Rejected := TRUE; END_IF;
                6:
                    IF #Phase = 50 AND #ActiveService = 0 AND #ExpectedService <> 0 AND #I_Service = #ExpectedService THEN
                        #ActiveService := #I_Service;
                    ELSE #Rejected := TRUE;
                    END_IF;
                7:
                    IF #Phase = 50 AND #ActiveService <> 0 AND #I_Service = #ActiveService THEN
                        IF #I_Service = 1 THEN #PendingBattery := FALSE; ELSE #PendingAttachment := FALSE; END_IF;
                        #ActiveService := 0;
                        IF NOT #PendingBattery AND NOT #PendingAttachment THEN #Phase := 60; END_IF;
                    ELSE #Rejected := TRUE;
                    END_IF;
                8:
                    IF #Phase = 60 AND #I_PointValid AND #I_Point > 0 THEN
                        #ResumePoint := #I_Point; #Phase := 70;
                    ELSE #Rejected := TRUE;
                    END_IF;
                9:
                    IF #Phase = 70 AND #I_Point = #ResumePoint THEN #Phase := 80; ELSE #Rejected := TRUE; END_IF;
                10:
                    IF #Phase = 80 AND #I_Point = #ResumePoint THEN #Phase := 30; ELSE #Rejected := TRUE; END_IF;
                11:
                    IF #Phase = 30 AND NOT #PendingBattery AND NOT #PendingAttachment THEN #Phase := 90; ELSE #Rejected := TRUE; END_IF;
                12:
                    IF #Phase = 90 THEN
                        #LastTask := #Task; #Phase := 0; #ResumePoint := 0;
                    ELSE #Rejected := TRUE;
                    END_IF;
                13, 14, 15: #Phase := 999;
                ELSE #Rejected := TRUE;
            END_CASE;
        END_IF;
    END_IF;
    CASE #Phase OF
        40: #BlockCode := W#16#0101;
        50: #BlockCode := W#16#0102;
        60: #BlockCode := W#16#0103;
        70, 80: #BlockCode := W#16#0104;
        999: #BlockCode := W#16#01FF;
        ELSE #BlockCode := W#16#0000;
    END_CASE;
END_FUNCTION_BLOCK
'''.replace("__CHOOSE__", choose)
    mapping = {
        "schema": "tool-cell-diag-1", "spec_hash": cell.digest(),
        "phases": PHASES, "events": EVENTS,
        "codes": {"0101": "等待机器人允许暂停并停妥", "0102": "等待服务及完成确认",
                  "0103": "等待上位机指定本任务恢复点", "0104": "等待机器人返回及恢复确认",
                  "01FF": "故障、断线或取消，等待现场对账"},
        "protocol": "task and request sequence are positive, monotonically increasing integers",
    }
    artifacts = {
        "stations/KukaToolCell.yaml": yaml.safe_dump(asdict(cell), allow_unicode=True, sort_keys=True),
        "generated/scl/FB_ToolCell_Dispatch.scl": source,
        "generated/opc_diag_map.json": json.dumps(mapping, ensure_ascii=False, sort_keys=True, indent=2),
    }
    manifest = {
        "spec_hash": cell.digest(), "status": "SYMBOLIC_PREVIEW",
        "native_compile": "unverified", "field_bindings": "pending",
        "blocking_questions": FIELD_QUESTIONS,
        "blocks": [{"name": name, "sha256": hashlib.sha256(value.encode()).hexdigest()}
                   for name, value in artifacts.items()],
    }
    return {"manifest": manifest, "artifacts": artifacts}
