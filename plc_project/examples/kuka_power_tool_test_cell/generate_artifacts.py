"""Generate all deterministic CLI payloads, engineering docs, DB SCL, IO maps, and 5 replay scenarios
for the KUKA电动工具自动化测试单元 (KUKA_PowerTool_TestCell) project.
"""
from __future__ import annotations

import copy
import csv
import json
import re
from pathlib import Path
from typing import Any

import yaml

OUT_DIR = Path(__file__).resolve().parent
STEP1_SPEC = OUT_DIR / "step1_spec.json"

_PLC_CODE_FORBIDDEN_CORE_RE = re.compile(
    r"(?:"
    r"\b(?:FUNCTION_BLOCK|END_FUNCTION_BLOCK|FUNCTION|END_FUNCTION|"
    r"ORGANIZATION_BLOCK|END_ORGANIZATION_BLOCK|PROGRAM|END_PROGRAM|"
    r"DATA_BLOCK|END_DATA_BLOCK|VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|"
    r"VAR_GLOBAL|VAR_TEMP|END_VAR|END_STRUCT|END_IF|END_CASE|END_FOR|"
    r"END_WHILE|REGION|END_REGION)\b|"
    r":=|"
    r"\bAT\s+%[IQM]|"
    r"<SW\.Blocks\.|"
    r"<\?xml\b|"
    r"<project\b|"
    r"<pou\b|"
    r"<ST\b[^>]*>|"
    r"\bTYPE\s+[A-Za-z_]\w*\s*:\s*STRUCT\b"
    r")",
    re.IGNORECASE,
)
_PLC_CODE_STATION_FORBIDDEN_RE = re.compile(
    rf"(?:{_PLC_CODE_FORBIDDEN_CORE_RE.pattern}|%[IQM](?:[XBWD]?\d))",
    re.IGNORECASE,
)


def build_cell_yaml(step1_cell: dict[str, Any]) -> dict[str, Any]:
    cell = copy.deepcopy(step1_cell)
    cell["name"] = "KUKA_PowerTool_TestCell"
    cell["title"] = "KUKA电动工具自动化测试单元"
    cell["profile"] = {
        "tia_version": "V19",
        "cpu_type_id": "OrderNumber:6ES7 515-2FM01-0AB0/V2.9",
    }
    cell["stations"] = {
        0: "单元工单总控站",
        1: "1号专属工具休息工位",
        2: "2号专属工具休息工位",
        3: "KUKA机器臂与测试执行站",
        9: "上位机接口",
    }
    components = dict(cell.get("components") or {})
    components.update({
        "工单调度逻辑": {"station": 0, "number": 1},
        "KUKA机器人本体": {"station": 3, "number": 1},
        "快换盘机构": {"station": 3, "number": 2},
        "末端工具识别针": {"station": 3, "number": 3},
        "气动扳机气缸": {"station": 3, "number": 4},
        "工具电参数监测": {"station": 3, "number": 5},
        "过程控制接口": {"station": 3, "number": 6},
    })
    cell["components"] = components

    cell["params"] = {
        "JobVmin": {"type": "Real", "default": "16.0", "label": "有效测试最低电压V"},
        "JobImin": {"type": "Real", "default": "4.0", "label": "有效带载最低电流A"},
        "JobImax": {"type": "Real", "default": "35.0", "label": "堵转过流上限电流A"},
        "LowVoltage": {"type": "Real", "default": "14.5", "label": "电池欠压保护门限V"},
        "PlanJobTime": {"type": "Time", "default": "T#30m", "label": "电池计划续航时长"},
        "LowCurrent": {"type": "Real", "default": "2.0", "label": "低负载电流门限A"},
        "LowDelay": {"type": "Time", "default": "T#2s", "label": "低电持续判定时间"},
        "TargetDurationMs": {"type": "DInt", "default": "300", "label": "工单目标作业有效时长ms"},
        "TargetCycles": {"type": "Int", "default": "1", "label": "工单目标测试循环次数"},
    }

    signals = dict(cell.get("signals") or {})
    for sig_key, sig_val in signals.items():
        if isinstance(sig_val, dict) and sig_val.get("dir") == "Q" and not sig_val.get("owner_station"):
            if sig_key.startswith("ST01_"):
                sig_val["owner_station"] = "ST01"
            elif sig_key.startswith("ST02_"):
                sig_val["owner_station"] = "ST02"

    signals.update({
        "EE_Clamp": {"dir": "Q", "type": "Bool", "station": 3, "owner_station": "ST03", "component": "快换盘机构", "label": "KUKA末端快换盘夹紧电磁阀"},
        "EE_Unclamp": {"dir": "Q", "type": "Bool", "station": 3, "owner_station": "ST03", "component": "快换盘机构", "label": "KUKA末端快换盘松开电磁阀"},
        "EE_Locked": {"dir": "I", "type": "Bool", "station": 3, "component": "快换盘机构", "label": "快换盘夹紧到位传感"},
        "EE_Unlocked": {"dir": "I", "type": "Bool", "station": 3, "component": "快换盘机构", "label": "快换盘松开到位传感"},
        "EE_ToolPin1": {"dir": "I", "type": "Bool", "station": 3, "component": "末端工具识别针", "label": "末端工具编码识别针Bit0"},
        "EE_ToolPin2": {"dir": "I", "type": "Bool", "station": 3, "component": "末端工具识别针", "label": "末端工具编码识别针Bit1"},
        "EE_TriggerWork": {"dir": "Q", "type": "Bool", "station": 3, "owner_station": "ST03", "component": "气动扳机气缸", "label": "气动扳机按压电磁阀"},
        "EE_TriggerAtWork": {"dir": "I", "type": "Bool", "station": 3, "component": "气动扳机气缸", "label": "气动扳机按压到位传感"},
        "EE_TriggerAtHome": {"dir": "I", "type": "Bool", "station": 3, "component": "气动扳机气缸", "label": "气动扳机松开原位传感"},
        "Tool_Voltage": {"dir": "I", "type": "Real", "station": 3, "component": "工具电参数监测", "label": "电动工具工作输出电压V"},
        "Tool_Current": {"dir": "I", "type": "Real", "station": 3, "component": "工具电参数监测", "label": "电动工具工作输出电流A"},
        "Cell_HoldReq": {"dir": "I", "type": "Bool", "station": 3, "component": "过程控制接口", "label": "过程暂停保持输入信号"},
        "Cell_ResumeReq": {"dir": "I", "type": "Bool", "station": 3, "component": "过程控制接口", "label": "过程恢复继续输入信号"},
        "Cell_AbortReq": {"dir": "I", "type": "Bool", "station": 3, "component": "过程控制接口", "label": "过程中止退刀还回信号"},
    })
    cell["signals"] = signals

    cell["host"] = {
        "owner_station": "ST00",
        "step_station": "ST00",
        "fault_rule": "any",
        "cmds": {
            "HoldReq": {"type": "Bool", "comment": "上位机暂停当前测试指令", "offset": "20.0"},
            "ResumeReq": {"type": "Bool", "comment": "上位机恢复继续测试指令", "offset": "20.1"},
            "AbortReq": {"type": "Bool", "comment": "上位机中止工单并自动归还工具", "offset": "20.2"},
        },
        "status": {
            "UnitState": {"type": "Int", "value": "StepState", "label": "总控单元状态(0空闲/1运行/2故障)", "owner_station": "ST00"},
            "MasterStep": {"type": "Int", "value": "Step", "label": "总控调度当前步号", "owner_station": "ST00"},
            "ActiveTaskNo": {"type": "DInt", "value": "ActiveTaskNo", "label": "当前执行工单号", "owner_station": "ST00"},
            "ActiveToolNo": {"type": "Int", "value": "ActiveToolNo", "label": "当前工单工具ID", "owner_station": "ST00"},
            "ActiveJobNo": {"type": "Int", "value": "ActiveJobNo", "label": "当前测试配方JobNo", "owner_station": "ST00"},
            "OrderBusy": {"type": "Bool", "value": "OrderBusy", "label": "工单执行忙标志", "owner_station": "ST00"},
            "OrderResultCode": {"type": "Int", "value": "OrderResultCode", "label": "结单结论(0无/1OK/2过流NG/3欠压NG/4中止)", "owner_station": "ST00"},
            "LastFinishedTask": {"type": "DInt", "value": "LastFinishedTask", "label": "最近一次已结单TaskNo", "owner_station": "ST00"},
            "LastActualMs": {"type": "DInt", "value": "LastActualMs", "label": "最近一次累计有效作业时长ms", "owner_station": "ST00"},
            "LastPeakCurrent": {"type": "Real", "value": "LastPeakCurrent", "label": "最近一次峰值电流A", "owner_station": "ST00"},
            "LastVoltage": {"type": "Real", "value": "LastVoltage", "label": "最近一次末态电压V", "owner_station": "ST00"},
            "ToolInHand": {"type": "Int", "value": "Port.Exec_HandTool", "label": "机器人末端当前持有工具ID", "owner_station": "ST00"},
            "ExecPaused": {"type": "Bool", "value": "Port.Exec_Paused", "label": "作业暂停保持中标志", "owner_station": "ST00"},
            "Rest1Ready": {"type": "Bool", "value": "Port.Rest1_Ready", "label": "1号工具休息位就绪", "owner_station": "ST00"},
            "Rest1Present": {"type": "Bool", "value": "Port.Rest1_Present", "label": "1号工具休息位有工具", "owner_station": "ST00"},
            "Rest1ToolId": {"type": "Int", "value": "Port.Rest1_ToolID", "label": "1号工具休息位在位ID", "owner_station": "ST00"},
            "Rest2Ready": {"type": "Bool", "value": "Port.Rest2_Ready", "label": "2号工具休息位就绪", "owner_station": "ST00"},
            "Rest2Present": {"type": "Bool", "value": "Port.Rest2_Present", "label": "2号工具休息位有工具", "owner_station": "ST00"},
            "Rest2ToolId": {"type": "Int", "value": "Port.Rest2_ToolID", "label": "2号工具休息位在位ID", "owner_station": "ST00"},
            "ExecStep": {"type": "Int", "value": "Step", "label": "KUKA执行站当前步号", "owner_station": "ST03"},
            "FaultActive": {"type": "Bool", "value": "Alarm.Active", "label": "执行站存在故障报警", "owner_station": "ST03"},
            "FaultStation": {"type": "Int", "value": "Alarm.Station", "label": "首出故障工位号", "owner_station": "ST03"},
            "FaultComponent": {"type": "Int", "value": "Alarm.Component", "label": "首出故障元件号", "owner_station": "ST03"},
            "FaultProblem": {"type": "Int", "value": "Alarm.Problem", "label": "首出故障问题码", "owner_station": "ST03"},
        },
    }

    links: dict[str, dict[str, str]] = {
        "L_Ord_Start": {"source": "ST00.Ord_Start", "target": "ST03.Ord_Start", "relation": "工单派发与过程控制", "role": "request"},
        "L_Ord_Done": {"source": "ST03.Ord_Done", "target": "ST00.Ord_Done", "relation": "工单派发与过程控制", "role": "ack"},
        "L_Ord_TaskNo": {"source": "ST00.Ord_TaskNo", "target": "ST03.Ord_TaskNo", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ord_ToolID": {"source": "ST00.Ord_ToolID", "target": "ST03.Ord_ToolID", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ord_JobNo": {"source": "ST00.Ord_JobNo", "target": "ST03.Ord_JobNo", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ord_TargetMs": {"source": "ST00.Ord_TargetMs", "target": "ST03.Ord_TargetMs", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ord_TargetCycles": {"source": "ST00.Ord_TargetCycles", "target": "ST03.Ord_TargetCycles", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ctrl_Hold": {"source": "ST00.Ctrl_Hold", "target": "ST03.Ctrl_Hold", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ctrl_Resume": {"source": "ST00.Ctrl_Resume", "target": "ST03.Ctrl_Resume", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ctrl_Abort": {"source": "ST00.Ctrl_Abort", "target": "ST03.Ctrl_Abort", "relation": "工单派发与过程控制", "role": "data"},
        "L_Ctrl_Reset": {"source": "ST00.Ctrl_Reset", "target": "ST03.Ctrl_Reset", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_Ready": {"source": "ST03.Exec_Ready", "target": "ST00.Exec_Ready", "relation": "工单派发与过程控制", "role": "ack"},
        "L_Exec_Paused": {"source": "ST03.Exec_Paused", "target": "ST00.Exec_Paused", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_HandTool": {"source": "ST03.Exec_HandTool", "target": "ST00.Exec_HandTool", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_ResultCode": {"source": "ST03.Exec_ResultCode", "target": "ST00.Exec_ResultCode", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_ActualMs": {"source": "ST03.Exec_ActualMs", "target": "ST00.Exec_ActualMs", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_PeakCurrent": {"source": "ST03.Exec_PeakCurrent", "target": "ST00.Exec_PeakCurrent", "relation": "工单派发与过程控制", "role": "data"},
        "L_Exec_LastVoltage": {"source": "ST03.Exec_LastVoltage", "target": "ST00.Exec_LastVoltage", "relation": "工单派发与过程控制", "role": "data"},
        # Rest1/Rest2 状态广播到 ST00 用于接单前防呆核验与上位机状态汇总
        "L_ST00_Rest1_Ready": {"source": "ST01.Ready", "target": "ST00.Rest1_Ready", "relation": "工位状态总控监视", "role": "data"},
        "L_ST00_Rest1_Present": {"source": "ST01.Present", "target": "ST00.Rest1_Present", "relation": "工位状态总控监视", "role": "data"},
        "L_ST00_Rest1_ToolID": {"source": "ST01.Current_ToolID", "target": "ST00.Rest1_ToolID", "relation": "工位状态总控监视", "role": "data"},
        "L_ST00_Rest2_Ready": {"source": "ST02.Ready", "target": "ST00.Rest2_Ready", "relation": "工位状态总控监视", "role": "data"},
        "L_ST00_Rest2_Present": {"source": "ST02.Present", "target": "ST00.Rest2_Present", "relation": "工位状态总控监视", "role": "data"},
        "L_ST00_Rest2_ToolID": {"source": "ST02.Current_ToolID", "target": "ST00.Rest2_ToolID", "relation": "工位状态总控监视", "role": "data"},
    }

    rest_ports = [
        ("Req_Pick", "out", "request"),
        ("Req_Place", "out", "request"),
        ("Req_ToolID", "out", "data"),
        ("Op_Done", "out", "request"),
        ("Reset", "out", "request"),
        ("Allow_Pick", "in", "ack"),
        ("Allow_Place", "in", "ack"),
        ("Done", "in", "ack"),
        ("Ready", "in", "ack"),
        ("Present", "in", "data"),
        ("Current_ToolID", "in", "data"),
        ("ErrorID", "in", "data"),
    ]
    for st_idx, rest_id in ((1, "ST01"), (2, "ST02")):
        rel = f"{st_idx}号工位取放接口"
        for pname, st03_dir, role in rest_ports:
            st03_port = f"{rest_id}_{pname}"
            if st03_dir == "out":
                links[f"L_Rest_{rest_id}_{pname}"] = {
                    "source": f"ST03.{st03_port}",
                    "target": f"{rest_id}.{pname}",
                    "relation": rel,
                    "role": role,
                }
            else:
                links[f"L_Rest_{rest_id}_{pname}"] = {
                    "source": f"{rest_id}.{pname}",
                    "target": f"ST03.{st03_port}",
                    "relation": rel,
                    "role": role,
                }

    cell["links"] = links
    cell["handshakes"] = {
        "HS_Order_Exec": {
            "relation": "工单派发与过程控制",
            "request": "L_Ord_Start",
            "ack": "L_Ord_Done",
        },
        "HS_Rest_ST01_Op": {
            "relation": "1号工位取放接口",
            "request": "L_Rest_ST01_Op_Done",
            "ack": "L_Rest_ST01_Done",
        },
        "HS_Rest_ST02_Op": {
            "relation": "2号工位取放接口",
            "request": "L_Rest_ST02_Op_Done",
            "ack": "L_Rest_ST02_Done",
        },
    }
    return cell


def build_st00_yaml() -> dict[str, Any]:
    return {
        "schema": "station/1",
        "station": "ST00",
        "number": 0,
        "name": "单元工单总控站",
        "unit": "U0",
        "em_index": 0,
        "role": "process",
        "vars": {
            "ActiveTaskNo": "DInt",
            "ActiveToolNo": "Int",
            "ActiveJobNo": "Int",
            "OrderBusy": "Bool",
            "OrderResultCode": "Int",
            "LastFinishedTask": "DInt",
            "LastActualMs": "DInt",
            "LastPeakCurrent": "Real",
            "LastVoltage": "Real",
        },
        "ports": {
            "Ord_Start": {"direction": "out", "type": "Bool", "category": "command", "label": "下发工单启动请求"},
            "Ord_TaskNo": {"direction": "out", "type": "DInt", "category": "data", "label": "工单任务号"},
            "Ord_ToolID": {"direction": "out", "type": "Int", "category": "data", "label": "工单指定工具ID"},
            "Ord_JobNo": {"direction": "out", "type": "Int", "category": "data", "label": "工单测试作业配方号"},
            "Ord_TargetMs": {"direction": "out", "type": "DInt", "category": "data", "label": "工单目标有效作业时长ms"},
            "Ord_TargetCycles": {"direction": "out", "type": "Int", "category": "data", "label": "工单目标循环次数"},
            "Ctrl_Hold": {"direction": "out", "type": "Bool", "category": "command", "label": "过程暂停保持控制"},
            "Ctrl_Resume": {"direction": "out", "type": "Bool", "category": "command", "label": "过程恢复继续控制"},
            "Ctrl_Abort": {"direction": "out", "type": "Bool", "category": "command", "label": "过程中止控制"},
            "Ctrl_Reset": {"direction": "out", "type": "Bool", "category": "command", "label": "执行站故障复位脉冲"},
            "Ord_Done": {"direction": "in", "type": "Bool", "category": "feedback", "label": "执行站工单结束回执"},
            "Exec_Ready": {"direction": "in", "type": "Bool", "category": "feedback", "label": "执行站空闲就绪"},
            "Exec_Paused": {"direction": "in", "type": "Bool", "category": "feedback", "label": "执行站暂停中"},
            "Exec_HandTool": {"direction": "in", "type": "Int", "category": "data", "label": "机器人当前持有工具ID"},
            "Exec_ResultCode": {"direction": "in", "type": "Int", "category": "data", "label": "执行结论码"},
            "Exec_ActualMs": {"direction": "in", "type": "DInt", "category": "data", "label": "实际有效作业时长ms"},
            "Exec_PeakCurrent": {"direction": "in", "type": "Real", "category": "data", "label": "作业峰值电流A"},
            "Exec_LastVoltage": {"direction": "in", "type": "Real", "category": "data", "label": "作业末态电压V"},
            "Rest1_Ready": {"direction": "in", "type": "Bool", "category": "feedback", "label": "1号工具位就绪"},
            "Rest1_Present": {"direction": "in", "type": "Bool", "category": "data", "label": "1号工具位在位"},
            "Rest1_ToolID": {"direction": "in", "type": "Int", "category": "data", "label": "1号工具位ToolID"},
            "Rest2_Ready": {"direction": "in", "type": "Bool", "category": "feedback", "label": "2号工具位就绪"},
            "Rest2_Present": {"direction": "in", "type": "Bool", "category": "data", "label": "2号工具位在位"},
            "Rest2_ToolID": {"direction": "in", "type": "Int", "category": "data", "label": "2号工具位ToolID"},
        },
        "steps": [
            {
                "step": 0,
                "name": "总控待机与输出清零",
                "requirement": "撤销工单执行与过程控制输出，等待执行站完成回执复位",
                "do": [
                    {"set": "Port.Ord_Start", "value": False},
                    {"set": "Port.Ctrl_Hold", "value": False},
                    {"set": "Port.Ctrl_Resume", "value": False},
                    {"set": "Port.Ctrl_Abort", "value": False},
                    {"set": "Port.Ctrl_Reset", "value": False},
                    {"set": "OrderBusy", "value": False},
                ],
                "wait": "NOT Port.Ord_Done",
                "next": 5,
            },
            {
                "step": 5,
                "name": "监听上位机工单与前置防呆核验",
                "requirement": "校验 TaskNo/ToolNo(1..2)/JobNo 合法性、机器人空手状态及对应休息工位实物就绪",
                "when": [
                    {
                        "if": "Host.Start AND ((Host.TaskNo <= 0) OR ((Host.ToolNo <> 1) AND (Host.ToolNo <> 2)) OR (Host.JobNo <= 0))",
                        "alarm": {"component": "工单调度逻辑", "problem": "数据非法", "extra": "Host.ToolNo"},
                    },
                    {
                        "if": "Host.Start AND (Port.Exec_HandTool <> 0)",
                        "alarm": {"component": "工单调度逻辑", "problem": "状态不一致", "extra": "Port.Exec_HandTool"},
                    },
                    {
                        "if": "Host.Start AND (Host.ToolNo = 1) AND (NOT Port.Rest1_Ready OR NOT Port.Rest1_Present OR (Port.Rest1_ToolID <> 1))",
                        "alarm": {"component": "工单调度逻辑", "problem": "条件不满足", "station": 1},
                    },
                    {
                        "if": "Host.Start AND (Host.ToolNo = 2) AND (NOT Port.Rest2_Ready OR NOT Port.Rest2_Present OR (Port.Rest2_ToolID <> 2))",
                        "alarm": {"component": "工单调度逻辑", "problem": "条件不满足", "station": 2},
                    },
                    {
                        "if": "Host.Start AND Port.Exec_Ready AND NOT Port.Ord_Done AND (((Host.ToolNo = 1) AND Port.Rest1_Ready AND Port.Rest1_Present AND (Port.Rest1_ToolID = 1)) OR ((Host.ToolNo = 2) AND Port.Rest2_Ready AND Port.Rest2_Present AND (Port.Rest2_ToolID = 2)))",
                        "do": [
                            {"set": "ActiveTaskNo", "value": "Host.TaskNo"},
                            {"set": "ActiveToolNo", "value": "Host.ToolNo"},
                            {"set": "ActiveJobNo", "value": "Host.JobNo"},
                            {"set": "OrderBusy", "value": True},
                            {"set": "OrderResultCode", "value": 0},
                            {"set": "Port.Ord_TaskNo", "value": "Host.TaskNo"},
                            {"set": "Port.Ord_ToolID", "value": "Host.ToolNo"},
                            {"set": "Port.Ord_JobNo", "value": "Host.JobNo"},
                            {"set": "Port.Ord_TargetMs", "value": 1000},
                            {"if": "Param.TargetDurationMs > 0", "do": [{"set": "Port.Ord_TargetMs", "value": "Param.TargetDurationMs"}]},
                            {"set": "Port.Ord_TargetCycles", "value": 1},
                            {"if": "Param.TargetCycles > 0", "do": [{"set": "Port.Ord_TargetCycles", "value": "Param.TargetCycles"}]},
                        ],
                        "goto": 10,
                    },
                ],
            },
            {
                "step": 10,
                "name": "派发工单并实时透传过程控制",
                "requirement": "置位 Ord_Start 驱动执行站取工具->作业->归还，同时每周期监听上位机 Cancel 中止指令",
                "do": [
                    {"set": "Port.Ord_Start", "value": True},
                ],
                "when": [
                    {"if": "Host.Cancel", "do": [{"set": "Port.Ctrl_Abort", "value": True}]},
                ],
                "wait": "Port.Ord_Done",
                "then": [
                    {"set": "LastFinishedTask", "value": "ActiveTaskNo"},
                    {"set": "OrderResultCode", "value": "Port.Exec_ResultCode"},
                    {"set": "LastActualMs", "value": "Port.Exec_ActualMs"},
                    {"set": "LastPeakCurrent", "value": "Port.Exec_PeakCurrent"},
                    {"set": "LastVoltage", "value": "Port.Exec_LastVoltage"},
                    {"set": "OrderBusy", "value": False},
                    {"set": "Port.Ord_Start", "value": False},
                    {"set": "Port.Ctrl_Hold", "value": False},
                    {"set": "Port.Ctrl_Resume", "value": False},
                    {"set": "Port.Ctrl_Abort", "value": False},
                ],
                "next": 20,
            },
            {
                "step": 20,
                "name": "等待执行站结单收尾",
                "requirement": "确认 ST03 完成回执撤回且上位机 Start 已撤回后返回就绪",
                "wait": "NOT Port.Ord_Done AND NOT Host.Start",
                "next": 0,
            },
            {
                "step": 999,
                "name": "总控故障锁定与复位",
                "no_guard": True,
                "do": [
                    {"set": "OrderBusy", "value": False},
                    {"set": "Port.Ctrl_Hold", "value": False},
                    {"set": "Port.Ctrl_Resume", "value": False},
                    {"set": "Port.Ctrl_Abort", "value": False},
                    {"set": "Port.Ctrl_Reset", "value": "Host.Reset"},
                ],
                "when": [
                    {
                        "if": "Host.Reset AND NOT Alarm.Active AND NOT Port.Ord_Done",
                        "do": [
                            {"set": "Port.Ord_Start", "value": False},
                            {"set": "Port.Ctrl_Reset", "value": False},
                        ],
                        "goto": 0,
                    }
                ],
            },
        ],
        "initial_step": 0,
        "fault_step": 999,
    }


def _pick_steps(idx: int, rest: str, start: int, tool_id: int) -> list[dict[str, Any]]:
    # start=10 (ST01, tool_id=1) or start=20 (ST02, tool_id=2)
    req_pick = f"Port.{rest}_Req_Pick"
    req_place = f"Port.{rest}_Req_Place"
    req_tid = f"Port.{rest}_Req_ToolID"
    op_done = f"Port.{rest}_Op_Done"
    allow_pick = f"Port.{rest}_Allow_Pick"
    done = f"Port.{rest}_Done"
    return [
        {
            "step": start + 0,
            "name": f"向{idx}号工位请求取工具#{tool_id}",
            "requirement": f"松开快换盘并向 {rest} 申请取用 Tool#{tool_id}，等待开盖解锁与 Allow_Pick=1",
            "do": [
                {"call": "QuickChanger.B"},
                {"set": req_tid, "value": tool_id},
                {"set": req_place, "value": False},
                {"set": req_pick, "value": True},
            ],
            "wait": f"{allow_pick} AND QuickChanger.AtB",
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "交接超时", "station": idx}},
            "next": start + 2,
        },
        {
            "step": start + 2,
            "name": f"KUKA赴{idx}号位取工具耦合点",
            "requirement": f"调用 Robot.Pick({idx}) 移动至 {rest} 取工具耦合位置等待 WaitClamp",
            "do": [{"call": "Robot.Pick", "args": [idx]}],
            "wait": "Robot.WaitClamp",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "next": start + 4,
        },
        {
            "step": start + 4,
            "name": f"快换夹紧与ToolID#{tool_id}实物核验",
            "requirement": f"夹紧快换盘并读取 ToolId 识别针，确认确为 Tool#{tool_id} 后反馈 Robot.Clamped",
            "do": [{"call": "QuickChanger.A"}],
            "when": [
                {
                    "if": f"QuickChanger.AtA AND EEToolId.Valid AND (EEToolId.ToolNo <> {tool_id})",
                    "alarm": {"component": "末端工具识别针", "problem": "识别不符", "extra": "EEToolId.ToolNo"},
                }
            ],
            "wait": f"QuickChanger.AtA AND EEToolId.Valid AND (EEToolId.ToolNo = {tool_id})",
            "stable_ms": 100,
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "快换盘机构", "problem": "动作超时"}},
            "then": [
                {"call": "Robot.Clamped"},
                {"set": "CurToolID", "value": tool_id},
                {"set": "Port.Exec_HandTool", "value": tool_id},
            ],
            "next": start + 6,
        },
        {
            "step": start + 6,
            "name": f"KUKA带工具#{tool_id}拔出撤离{idx}号位",
            "requirement": "等待 KUKA 取工具程序完整撤出休息工位至安全过渡区",
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
            ],
            "wait": f"Robot.Done AND NOT {done}",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "next": start + 8,
        },
        {
            "step": start + 8,
            "name": f"通知{idx}号位取走完成并关盖",
            "requirement": f"置位 {op_done}=1，待 {done}=1 后同时清零请求与交接完成信号",
            "do": [{"set": op_done, "value": True}],
            "wait": done,
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "交接超时", "station": idx}},
            "then": [
                {"set": op_done, "value": False},
                {"set": req_pick, "value": False},
            ],
            "next": start + 9,
        },
        {
            "step": start + 9,
            "name": f"等待{idx}号位取握手复位进入测试",
            "requirement": f"等待 {rest} 收尾完成({done}=0)后进入电动工具作业阶段",
            "wait": f"NOT {done}",
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "状态不一致", "station": idx}},
            "next": 30,
        },
    ]


def _place_steps(idx: int, rest: str, start: int, tool_id: int) -> list[dict[str, Any]]:
    # start=60 (ST01, tool_id=1) or start=70 (ST02, tool_id=2)
    req_pick = f"Port.{rest}_Req_Pick"
    req_place = f"Port.{rest}_Req_Place"
    req_tid = f"Port.{rest}_Req_ToolID"
    op_done = f"Port.{rest}_Op_Done"
    allow_place = f"Port.{rest}_Allow_Place"
    done = f"Port.{rest}_Done"
    return [
        {
            "step": start + 0,
            "name": f"向{idx}号工位请求放回工具#{tool_id}",
            "requirement": f"确保扳机已松开并向 {rest} 申请放回 Tool#{tool_id}，等待开盖解锁与 Allow_Place=1",
            "do": [
                {"call": "TriggerCyl.Home"},
                {"set": req_tid, "value": tool_id},
                {"set": req_pick, "value": False},
                {"set": req_place, "value": True},
            ],
            "wait": f"{allow_place} AND TriggerCyl.AtHome",
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "交接超时", "station": idx}},
            "next": start + 2,
        },
        {
            "step": start + 2,
            "name": f"KUKA将工具#{tool_id}放入{idx}号位",
            "requirement": f"调用 Robot.Place({idx}) 将工具落入定位销并等待 WaitRelease",
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
            ],
            "do": [{"call": "Robot.Place", "args": [idx]}],
            "wait": "Robot.WaitRelease",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "next": start + 4,
        },
        {
            "step": start + 4,
            "name": f"快换盘松开释放工具#{tool_id}",
            "requirement": "快换盘打开并确认松开到位后反馈 Robot.Released 与空手登记",
            "do": [{"call": "QuickChanger.B"}],
            "wait": "QuickChanger.AtB",
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "快换盘机构", "problem": "动作超时"}},
            "then": [
                {"call": "Robot.Released"},
                {"set": "CurToolID", "value": 0},
                {"set": "Port.Exec_HandTool", "value": 0},
            ],
            "next": start + 6,
        },
        {
            "step": start + 6,
            "name": f"KUKA空手撤离{idx}号休息工位",
            "requirement": "等待 KUKA 放回路径撤离至安全位置",
            "wait": f"Robot.Done AND NOT {done}",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "next": start + 8,
        },
        {
            "step": start + 8,
            "name": f"通知{idx}号位放回完成并锁盖核验",
            "requirement": f"置位 {op_done}=1 等待 {rest} 关盖锁紧与 ToolID 核验({done}=1)",
            "do": [{"set": op_done, "value": True}],
            "wait": done,
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "交接超时", "station": idx}},
            "then": [
                {"set": op_done, "value": False},
                {"set": req_place, "value": False},
            ],
            "next": start + 9,
        },
        {
            "step": start + 9,
            "name": f"等待{idx}号位放握手复位",
            "requirement": f"等待 {rest} 收尾清零({done}=0)后进入结单回报",
            "wait": f"NOT {done}",
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": f"{rest}_逻辑仲裁", "problem": "状态不一致", "station": idx}},
            "next": 90,
        },
    ]


def build_st03_yaml() -> dict[str, Any]:
    rest_in_out_ports = {}
    for idx, rest in ((1, "ST01"), (2, "ST02")):
        rest_in_out_ports.update({
            f"{rest}_Req_Pick": {"direction": "out", "type": "Bool", "category": "command", "label": f"向{idx}号位发取请求"},
            f"{rest}_Req_Place": {"direction": "out", "type": "Bool", "category": "command", "label": f"向{idx}号位发放请求"},
            f"{rest}_Req_ToolID": {"direction": "out", "type": "Int", "category": "data", "label": f"向{idx}号位发目标ToolID"},
            f"{rest}_Op_Done": {"direction": "out", "type": "Bool", "category": "command", "label": f"{idx}号位取放撤离完成"},
            f"{rest}_Reset": {"direction": "out", "type": "Bool", "category": "command", "label": f"向{idx}号位发复位"},
            f"{rest}_Allow_Pick": {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{idx}号位允许取"},
            f"{rest}_Allow_Place": {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{idx}号位允许放"},
            f"{rest}_Done": {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{idx}号位收尾完成"},
            f"{rest}_Ready": {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{idx}号位空闲就绪"},
            f"{rest}_Present": {"direction": "in", "type": "Bool", "category": "data", "label": f"{idx}号位在位状态"},
            f"{rest}_Current_ToolID": {"direction": "in", "type": "Int", "category": "data", "label": f"{idx}号位当前ToolID"},
            f"{rest}_ErrorID": {"direction": "in", "type": "DInt", "category": "feedback", "label": f"{idx}号位故障码"},
        })

    steps: list[dict[str, Any]] = [
        {
            "step": 0,
            "name": "执行站待命与设备原位确认",
            "requirement": "确保扳机松开、工位接口信号清零、机器人可接单且上次工单撤回",
            "do": [
                {"call": "TriggerCyl.Home"},
                {"set": "Port.Exec_Ready", "value": False},
                {"set": "Port.Exec_Paused", "value": False},
                {"set": "Port.ST01_Req_Pick", "value": False},
                {"set": "Port.ST01_Req_Place", "value": False},
                {"set": "Port.ST01_Reset", "value": False},
                {"set": "Port.ST02_Req_Pick", "value": False},
                {"set": "Port.ST02_Req_Place", "value": False},
                {"set": "Port.ST02_Reset", "value": False},
                {"set": "BreakSeg", "value": 0},
            ],
            "wait": "NOT Port.Ord_Start AND NOT Port.ST01_Done AND NOT Port.ST02_Done AND TriggerCyl.AtHome AND Robot.CanAccept",
            "next": 5,
        },
        {
            "step": 5,
            "name": "空闲就绪等待总控工单派发",
            "requirement": "对外报告 Exec_Ready=1，收到有效 Ord_Start 后锁存工单参数并按 ToolID 分流取工具",
            "do": [
                {"set": "Port.Exec_Ready", "value": True},
                {"set": "Port.Exec_HandTool", "value": "CurToolID"},
                {"set": "Port.Exec_Paused", "value": False},
            ],
            "when": [
                {
                    "if": "Port.Ord_Start AND (CurToolID <> 0)",
                    "alarm": {"component": "快换盘机构", "problem": "状态不一致", "extra": "CurToolID"},
                },
                {
                    "if": "Port.Ord_Start AND (Port.Ord_ToolID = 1)",
                    "do": [
                        {"set": "Port.Exec_Ready", "value": False},
                        {"set": "TaskNo", "value": "Port.Ord_TaskNo"},
                        {"set": "ToolNo", "value": 1},
                        {"set": "JobNo", "value": "Port.Ord_JobNo"},
                        {"set": "TargetMs", "value": "Port.Ord_TargetMs"},
                        {"set": "TargetCycles", "value": "Port.Ord_TargetCycles"},
                        {"set": "ResultCode", "value": 0},
                        {"set": "ActualMs", "value": 0},
                        {"set": "PeakCurrent", "value": 0.0},
                        {"set": "LastVoltage", "value": 0.0},
                        {"set": "BreakSeg", "value": 0},
                    ],
                    "goto": 10,
                },
                {
                    "if": "Port.Ord_Start AND (Port.Ord_ToolID = 2)",
                    "do": [
                        {"set": "Port.Exec_Ready", "value": False},
                        {"set": "TaskNo", "value": "Port.Ord_TaskNo"},
                        {"set": "ToolNo", "value": 2},
                        {"set": "JobNo", "value": "Port.Ord_JobNo"},
                        {"set": "TargetMs", "value": "Port.Ord_TargetMs"},
                        {"set": "TargetCycles", "value": "Port.Ord_TargetCycles"},
                        {"set": "ResultCode", "value": 0},
                        {"set": "ActualMs", "value": 0},
                        {"set": "PeakCurrent", "value": 0.0},
                        {"set": "LastVoltage", "value": 0.0},
                        {"set": "BreakSeg", "value": 0},
                    ],
                    "goto": 20,
                },
            ],
        },
        *_pick_steps(1, "ST01", 10, 1),
        *_pick_steps(2, "ST02", 20, 2),
        {
            "step": 30,
            "name": "启动KUKA测试作业与电参数监测",
            "requirement": "启动电池/电参数计时并按配方 JobNo 与断点 BreakSeg 驱动 KUKA 作业轨迹",
            "do": [
                {"call": "TriggerCyl.Home"},
                {"call": "BattMon.JobStart"},
                {"call": "Robot.RunJob", "args": ["JobNo", "BreakSeg"]},
            ],
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
                {
                    "if": "Port.Ctrl_Abort OR Host.Cancel OR AbortCmd.Active",
                    "do": [
                        {"set": "ResultCode", "value": 4},
                        {"call": "Robot.Cancel"},
                    ],
                    "goto": 50,
                },
            ],
            "wait": "Robot.Running AND TriggerCyl.AtHome",
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "next": 35,
        },
        {
            "step": 35,
            "name": "按下气动扳机开启电动工具测试",
            "requirement": "确认末端工具仍在手且 ID 一致，伸出扳机气缸启动电动工具运转",
            "do": [{"call": "TriggerCyl.Work"}],
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
                {
                    "if": "EEToolId.Valid AND (EEToolId.ToolNo <> ToolNo)",
                    "alarm": {"component": "末端工具识别针", "problem": "识别不符", "extra": "EEToolId.ToolNo"},
                },
                {
                    "if": "Port.Ctrl_Abort OR Host.Cancel OR AbortCmd.Active",
                    "do": [
                        {"set": "ResultCode", "value": 4},
                        {"call": "TriggerCyl.Home"},
                    ],
                    "goto": 50,
                },
                {
                    "if": "Port.Ctrl_Hold OR HoldCmd.Active",
                    "do": [
                        {"set": "BreakSeg", "value": "Robot.Segment"},
                        {"call": "TriggerCyl.Home"},
                        {"set": "Port.Exec_Paused", "value": True},
                    ],
                    "goto": 45,
                },
            ],
            "wait": "TriggerCyl.AtWork",
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "气动扳机气缸", "problem": "动作超时"}},
            "next": 40,
        },
        {
            "step": 40,
            "name": "电动工具带载测试与电参数/工单闭环",
            "requirement": "持续采样工作电压/电流，支持 Hold 暂停、Abort 中止与过流/欠压 NG 保护后自动安全归还工具",
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
                {
                    "if": "EEToolId.Valid AND (EEToolId.ToolNo <> ToolNo)",
                    "alarm": {"component": "末端工具识别针", "problem": "识别不符", "extra": "EEToolId.ToolNo"},
                },
                {
                    "if": "Port.Ctrl_Abort OR Host.Cancel OR AbortCmd.Active",
                    "do": [
                        {"set": "ResultCode", "value": 4},
                        {"set": "LastVoltage", "value": "PowerV.Value"},
                        {"call": "TriggerCyl.Home"},
                    ],
                    "goto": 50,
                },
                {
                    "if": "(PowerI.Value > Param.JobImax) OR PowerI.HiHi",
                    "do": [
                        {"set": "ResultCode", "value": 2},
                        {"set": "PeakCurrent", "value": "PowerI.Value"},
                        {"set": "LastVoltage", "value": "PowerV.Value"},
                        {"call": "TriggerCyl.Home"},
                    ],
                    "goto": 50,
                },
                {
                    "if": "(PowerV.Value < Param.LowVoltage) OR PowerV.LoLo OR BattMon.LowBattery",
                    "do": [
                        {"set": "ResultCode", "value": 3},
                        {"set": "LastVoltage", "value": "PowerV.Value"},
                        {"call": "TriggerCyl.Home"},
                    ],
                    "goto": 50,
                },
                {
                    "if": "Port.Ctrl_Hold OR HoldCmd.Active",
                    "do": [
                        {"set": "BreakSeg", "value": "Robot.Segment"},
                        {"call": "TriggerCyl.Home"},
                        {"set": "Port.Exec_Paused", "value": True},
                    ],
                    "goto": 45,
                },
                {
                    "if": "TRUE",
                    "do": [
                        {"set": "LastVoltage", "value": "PowerV.Value"},
                        {"set": "ActualMs", "value": "ActualMs + 100"},
                        {"if": "PowerI.Value > PeakCurrent", "do": [{"set": "PeakCurrent", "value": "PowerI.Value"}]},
                    ],
                },
            ],
            "wait": "Robot.Done OR ((ActualMs >= TargetMs) AND (PowerV.Value >= Param.JobVmin) AND (PowerI.Value >= Param.JobImin))",
            "timeout_ms": 120000,
            "on_timeout": {"alarm": {"component": "工具电参数监测", "problem": "动作超时"}},
            "then": [
                {"set": "ResultCode", "value": 1},
                {"set": "LastVoltage", "value": "PowerV.Value"},
                {"call": "TriggerCyl.Home"},
            ],
            "next": 50,
        },
        {
            "step": 45,
            "name": "上位机指令暂停测试保持",
            "requirement": "保持扳机松开且机器人暂停，等待上位机 ResumeCmd 断点续作或 AbortCmd 退刀还工具",
            "do": [
                {"call": "TriggerCyl.Home"},
                {"call": "Robot.Hold"},
                {"set": "Port.Exec_Paused", "value": True},
            ],
            "when": [
                {"if": "NOT QuickChanger.AtA", "alarm": {"component": "快换盘机构", "problem": "掉料报警"}},
                {
                    "if": "Port.Ctrl_Abort OR Host.Cancel OR AbortCmd.Active",
                    "do": [
                        {"set": "Port.Exec_Paused", "value": False},
                        {"set": "ResultCode", "value": 4},
                    ],
                    "goto": 50,
                },
                {
                    "if": "(Port.Ctrl_Resume OR ResumeCmd.Active) AND NOT Port.Ctrl_Hold AND NOT HoldCmd.Active",
                    "do": [{"set": "Port.Exec_Paused", "value": False}],
                    "goto": 30,
                },
            ],
        },
        {
            "step": 50,
            "name": "停止工具扳机并退回安全过渡位",
            "requirement": "不论测试 OK、过程 NG 或上位机中止，均先松开扳机并撤销机器人运行以准备自动还工具",
            "do": [{"call": "TriggerCyl.Home"}],
            "when": [
                {"if": "Robot.Running AND NOT Robot.Done", "do": [{"call": "Robot.Cancel"}]},
            ],
            "wait": "TriggerCyl.AtHome AND (Robot.Done OR Robot.Ready OR Robot.CanAccept)",
            "timeout_ms": 15000,
            "on_timeout": {"alarm": {"component": "气动扳机气缸", "problem": "动作超时"}},
            "next": 55,
        },
        {
            "step": 55,
            "name": "更新过程遥测并按工具ID自动归还",
            "requirement": "上报测量结果及电参数，按当前持有工具号路由至 ST01 或 ST02 自动放回",
            "do": [
                {"set": "Port.Exec_ResultCode", "value": "ResultCode"},
                {"set": "Port.Exec_ActualMs", "value": "ActualMs"},
                {"set": "Port.Exec_PeakCurrent", "value": "PeakCurrent"},
                {"set": "Port.Exec_LastVoltage", "value": "LastVoltage"},
            ],
            "when": [
                {"if": "CurToolID = 1", "goto": 60},
                {"if": "CurToolID = 2", "goto": 70},
                {"if": "CurToolID = 0", "goto": 90},
            ],
        },
        *_place_steps(1, "ST01", 60, 1),
        *_place_steps(2, "ST02", 70, 2),
        {
            "step": 90,
            "name": "机器人回待机安全位与总控结单握手",
            "requirement": "驱动 KUKA 回等待位，置位 Ord_Done=1 与 ST00 同步工单结局并撤回",
            "do": [
                {"call": "Robot.ToWait"},
                {"set": "Port.Exec_ResultCode", "value": "ResultCode"},
                {"set": "Port.Exec_ActualMs", "value": "ActualMs"},
                {"set": "Port.Exec_PeakCurrent", "value": "PeakCurrent"},
                {"set": "Port.Exec_LastVoltage", "value": "LastVoltage"},
                {"set": "Port.Exec_HandTool", "value": "CurToolID"},
                {"set": "Port.Ord_Done", "value": True},
            ],
            "wait": "NOT Port.Ord_Start AND (Robot.Done OR Robot.Ready OR Robot.CanAccept)",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "KUKA机器人本体", "problem": "动作超时"}},
            "then": [{"set": "Port.Ord_Done", "value": False}],
            "next": 0,
        },
        {
            "step": 999,
            "name": "执行站机械安全故障保持与人工确认复位",
            "no_guard": True,
            "do": [
                {"call": "TriggerCyl.Home"},
                {"set": "Port.Exec_Ready", "value": False},
                {"set": "Port.Exec_Paused", "value": False},
                {"set": "Port.ST01_Req_Pick", "value": False},
                {"set": "Port.ST01_Req_Place", "value": False},
                {"set": "Port.ST01_Reset", "value": False},
                {"set": "Port.ST02_Req_Pick", "value": False},
                {"set": "Port.ST02_Req_Place", "value": False},
                {"set": "Port.ST02_Reset", "value": False},
            ],
            "when": [
                {
                    "if": "(Host.Reset OR Port.Ctrl_Reset) AND NOT Alarm.Active AND NOT Port.Ord_Start",
                    "do": [
                        {"call": "Robot.Ack"},
                        {"set": "Port.Ord_Done", "value": False},
                    ],
                    "goto": 0,
                }
            ],
        },
    ]

    return {
        "schema": "station/1",
        "station": "ST03",
        "number": 3,
        "name": "KUKA机器臂与测试执行站",
        "unit": "U3",
        "em_index": 1,
        "role": "station",
        "vars": {
            "TaskNo": "DInt",
            "ToolNo": "Int",
            "JobNo": "Int",
            "CurToolID": "Int",
            "BreakSeg": "Int",
            "TargetMs": "DInt",
            "TargetCycles": "Int",
            "ActualMs": "DInt",
            "ResultCode": "Int",
            "PeakCurrent": "Real",
            "LastVoltage": "Real",
        },
        "devices": {
            "Robot": {
                "driver": "robot_job",
                "label": "KUKA 6轴测试机器人",
                "device_id": "ST03-RB01",
                "location": "KUKA测试单元工区",
                "component": "KUKA机器人本体",
                "io": {"i_Sts": "@DB_KUKA_Robot.Sts", "o_Cmd": "@DB_KUKA_Robot.Cmd"},
                "params": {"i_tAcceptTimeout": "T#3s", "i_tMaxMoveTime": "T#60s", "i_tHeartbeatTimeout": "T#3s"},
            },
            "QuickChanger": {
                "driver": "actuator_2pos",
                "label": "机器人末端快换盘",
                "device_id": "ST03-QC01",
                "location": "KUKA J6 法兰",
                "component": "快换盘机构",
                "io": {"i_bAtA": "EE_Locked", "i_bAtB": "EE_Unlocked", "o_qA": "EE_Clamp", "o_qB": "EE_Unclamp"},
                "params": {"i_bSingleFeedback": False, "i_tTimeout": "T#3s"},
            },
            "EEToolId": {
                "driver": "tool_id_pins",
                "label": "末端工具ID识别针",
                "device_id": "ST03-ID01",
                "location": "KUKA J6 快换盘",
                "component": "末端工具识别针",
                "io": {"i_bPin1": "EE_ToolPin1", "i_bPin2": "EE_ToolPin2", "i_bClamped": "EE_Locked"},
                "params": {"i_tSettle": "T#100ms"},
            },
            "TriggerCyl": {
                "driver": "valve_1sol",
                "label": "电动工具气动扳机",
                "device_id": "ST03-TG01",
                "location": "末端测试夹具",
                "component": "气动扳机气缸",
                "io": {"i_bAtWork": "EE_TriggerAtWork", "i_bAtHome": "EE_TriggerAtHome", "o_qWork": "EE_TriggerWork"},
                "params": {"i_tTimeout": "T#3s"},
            },
            "PowerV": {
                "driver": "analog_in",
                "label": "工具工作电压监测",
                "device_id": "ST03-VM01",
                "location": "电参数采控箱",
                "component": "工具电参数监测",
                "io": {"i_rRaw": "Tool_Voltage"},
                "params": {
                    "i_rScaleMin": 0.0,
                    "i_rScaleMax": 30.0,
                    "i_rRawMin": 0.0,
                    "i_rRawMax": 30.0,
                    "i_rHiHi": 28.0,
                    "i_rHi": 25.0,
                    "i_rLo": 16.0,
                    "i_rLoLo": 14.5,
                },
            },
            "PowerI": {
                "driver": "analog_in",
                "label": "工具工作电流监测",
                "device_id": "ST03-IM01",
                "location": "电参数采控箱",
                "component": "工具电参数监测",
                "io": {"i_rRaw": "Tool_Current"},
                "params": {
                    "i_rScaleMin": 0.0,
                    "i_rScaleMax": 60.0,
                    "i_rRawMin": 0.0,
                    "i_rRawMax": 60.0,
                    "i_rHiHi": 35.0,
                    "i_rHi": 30.0,
                    "i_rLo": 4.0,
                    "i_rLoLo": 1.0,
                },
            },
            "BattMon": {
                "driver": "battery_mon",
                "label": "工具续航与带载监视器",
                "device_id": "ST03-BM01",
                "location": "电参数采控箱",
                "component": "工具电参数监测",
                "io": {"i_rVoltage": "Tool_Voltage", "i_rCurrent": "Tool_Current"},
                "params": {
                    "i_bToolRunning": "TriggerCyl.AtWork AND Robot.ToolRun",
                    "i_rJobVmin": "Param.JobVmin",
                    "i_rJobImin": "Param.JobImin",
                    "i_rLowCurrent": "Param.LowCurrent",
                    "i_tLowDelay": "Param.LowDelay",
                    "i_tPlanJobTime": "Param.PlanJobTime",
                },
            },
            "HoldCmd": {
                "driver": "digital_sensor",
                "label": "上位机暂停指令输入",
                "device_id": "ST03-CMD01",
                "location": "过程控制接口",
                "component": "过程控制接口",
                "io": {"i_bRaw": "Cell_HoldReq"},
                "params": {"i_tOnDelay": "T#10ms", "i_tOffDelay": "T#10ms"},
            },
            "ResumeCmd": {
                "driver": "digital_sensor",
                "label": "上位机继续指令输入",
                "device_id": "ST03-CMD02",
                "location": "过程控制接口",
                "component": "过程控制接口",
                "io": {"i_bRaw": "Cell_ResumeReq"},
                "params": {"i_tOnDelay": "T#10ms", "i_tOffDelay": "T#10ms"},
            },
            "AbortCmd": {
                "driver": "digital_sensor",
                "label": "上位机中止还工具输入",
                "device_id": "ST03-CMD03",
                "location": "过程控制接口",
                "component": "过程控制接口",
                "io": {"i_bRaw": "Cell_AbortReq"},
                "params": {"i_tOnDelay": "T#10ms", "i_tOffDelay": "T#10ms"},
            },
        },
        "ports": {
            "Ord_Start": {"direction": "in", "type": "Bool", "category": "command", "label": "总控启动执行"},
            "Ord_TaskNo": {"direction": "in", "type": "DInt", "category": "data", "label": "工单任务号"},
            "Ord_ToolID": {"direction": "in", "type": "Int", "category": "data", "label": "目标工具ID"},
            "Ord_JobNo": {"direction": "in", "type": "Int", "category": "data", "label": "测试作业配方号"},
            "Ord_TargetMs": {"direction": "in", "type": "DInt", "category": "data", "label": "目标有效作业时长ms"},
            "Ord_TargetCycles": {"direction": "in", "type": "Int", "category": "data", "label": "目标循环次数"},
            "Ctrl_Hold": {"direction": "in", "type": "Bool", "category": "command", "label": "过程暂停保持"},
            "Ctrl_Resume": {"direction": "in", "type": "Bool", "category": "command", "label": "过程恢复继续"},
            "Ctrl_Abort": {"direction": "in", "type": "Bool", "category": "command", "label": "过程中止控制"},
            "Ctrl_Reset": {"direction": "in", "type": "Bool", "category": "command", "label": "故障复位"},
            "Ord_Done": {"direction": "out", "type": "Bool", "category": "feedback", "label": "工单结束与还回完成"},
            "Exec_Ready": {"direction": "out", "type": "Bool", "category": "feedback", "label": "执行站空闲就绪"},
            "Exec_Paused": {"direction": "out", "type": "Bool", "category": "feedback", "label": "暂停保持状态"},
            "Exec_HandTool": {"direction": "out", "type": "Int", "category": "data", "label": "末端当前持有工具ID"},
            "Exec_ResultCode": {"direction": "out", "type": "Int", "category": "data", "label": "工单结论(1OK/2过流/3欠压/4中止)"},
            "Exec_ActualMs": {"direction": "out", "type": "DInt", "category": "data", "label": "累计有效作业时长ms"},
            "Exec_PeakCurrent": {"direction": "out", "type": "Real", "category": "data", "label": "作业峰值电流A"},
            "Exec_LastVoltage": {"direction": "out", "type": "Real", "category": "data", "label": "作业末态电压V"},
            **rest_in_out_ports,
        },
        "guards": [
            {"if": "Robot.HeartbeatLost", "alarm": {"component": "KUKA机器人本体", "problem": "通信丢失"}},
            {"if": "Robot.Fault", "alarm": {"component": "KUKA机器人本体", "problem": "外部故障", "extra": "Robot.ErrorCode"}},
            {"if": "Port.ST01_ErrorID <> 0", "alarm": {"component": "ST01_逻辑仲裁", "problem": "外部故障", "station": 1}},
            {"if": "Port.ST02_ErrorID <> 0", "alarm": {"component": "ST02_逻辑仲裁", "problem": "外部故障", "station": 2}},
        ],
        "steps": steps,
        "initial_step": 0,
        "fault_step": 999,
    }


def _assign_device_ids_for_rest(doc: dict[str, Any], st_id: str, loc: str) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out.pop("region", None)
    out["unit"] = "U1" if st_id == "ST01" else "U2"
    out["em_index"] = 1
    devs = out.get("devices") or {}
    id_map = {
        "PartPresent": f"{st_id}-BG01",
        "PartEmpty": f"{st_id}-BG02",
        "Dock": f"{st_id}-YV01",
        "DockCloseSen": f"{st_id}-BG03",
        "ToolId": f"{st_id}-ID01",
    }
    for dname, dspec in devs.items():
        if isinstance(dspec, dict) and dname in id_map:
            dspec["device_id"] = id_map[dname]
            dspec["location"] = loc
    return out


def build_db_scl() -> str:
    return (
        'DATA_BLOCK "DB_KUKA_Robot"\n'
        "{ S7_Optimized_Access := 'TRUE' }\n"
        "VERSION : 0.1\n"
        "NON_RETAIN\n"
        "   STRUCT\n"
        '      Sts : "UDT_RobotSts";\n'
        '      Cmd : "UDT_RobotCmd";\n'
        "   END_STRUCT;\n"
        "BEGIN\n"
        "END_DATA_BLOCK\n"
    )


def build_host_comm_items() -> list[dict[str, Any]]:
    return [
        {"field_name": "HoldReq", "direction": "cmd", "data_type": "Bool", "offset": "20.0", "comment": "上位机暂停当前测试指令"},
        {"field_name": "ResumeReq", "direction": "cmd", "data_type": "Bool", "offset": "20.1", "comment": "上位机恢复继续测试指令"},
        {"field_name": "AbortReq", "direction": "cmd", "data_type": "Bool", "offset": "20.2", "comment": "上位机中止工单并自动归还工具"},
        {"field_name": "TargetDurationMs", "direction": "param", "data_type": "DInt", "default": "300", "comment": "工单目标作业有效时长ms"},
        {"field_name": "TargetCycles", "direction": "param", "data_type": "Int", "default": "1", "comment": "工单目标测试循环次数"},
        {"field_name": "JobVmin", "direction": "param", "data_type": "Real", "default": "16.0", "comment": "有效测试最低电压V"},
        {"field_name": "JobImin", "direction": "param", "data_type": "Real", "default": "4.0", "comment": "有效带载最低电流A"},
        {"field_name": "JobImax", "direction": "param", "data_type": "Real", "default": "35.0", "comment": "堵转过流上限电流A"},
        {"field_name": "LowVoltage", "direction": "param", "data_type": "Real", "default": "14.5", "comment": "电池欠压保护门限V"},
        {"field_name": "OrderBatchCode", "direction": "status", "data_type": "String[32]", "offset": "128.0", "db_name": "DB_Host_Ext", "comment": "工单批次条码扩展字段"},
    ]


def build_io_rows_and_bindings() -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    rows = [
        # ST01 (Byte 0)
        ("ST01_PartPresent_In", "%I0.0", "Bool", "I", "1号工具位在位传感"),
        ("ST01_PartEmpty_In", "%I0.1", "Bool", "I", "1号工具位空位传感"),
        ("ST01_Dock_AtOpen", "%I0.2", "Bool", "I", "1号工具位开盖到位"),
        ("ST01_Dock_AtClose", "%I0.3", "Bool", "I", "1号工具位关盖到位"),
        ("ST01_ToolId_Pin1", "%I0.4", "Bool", "I", "1号工具位ToolID位1"),
        ("ST01_ToolId_Pin2", "%I0.5", "Bool", "I", "1号工具位ToolID位2"),
        ("ST01_ToolId_Clamped", "%I0.6", "Bool", "I", "1号工具位ToolID选通"),
        ("ST01_Dock_CmdOpen", "%Q0.0", "Bool", "Q", "1号工具位开盖阀"),
        ("ST01_Dock_CmdClose", "%Q0.1", "Bool", "Q", "1号工具位关盖阀"),
        # ST02 (Byte 1)
        ("ST02_PartPresent_In", "%I1.0", "Bool", "I", "2号工具位在位传感"),
        ("ST02_PartEmpty_In", "%I1.1", "Bool", "I", "2号工具位空位传感"),
        ("ST02_Dock_AtOpen", "%I1.2", "Bool", "I", "2号工具位开盖到位"),
        ("ST02_Dock_AtClose", "%I1.3", "Bool", "I", "2号工具位关盖到位"),
        ("ST02_ToolId_Pin1", "%I1.4", "Bool", "I", "2号工具位ToolID位1"),
        ("ST02_ToolId_Pin2", "%I1.5", "Bool", "I", "2号工具位ToolID位2"),
        ("ST02_ToolId_Clamped", "%I1.6", "Bool", "I", "2号工具位ToolID选通"),
        ("ST02_Dock_CmdOpen", "%Q1.0", "Bool", "Q", "2号工具位开盖阀"),
        ("ST02_Dock_CmdClose", "%Q1.1", "Bool", "Q", "2号工具位关盖阀"),
        # ST03 (Byte 2 + Real %ID64 / %ID68)
        ("EE_Locked", "%I2.0", "Bool", "I", "快换盘夹紧到位"),
        ("EE_Unlocked", "%I2.1", "Bool", "I", "快换盘松开到位"),
        ("EE_ToolPin1", "%I2.2", "Bool", "I", "末端ToolID识别针1"),
        ("EE_ToolPin2", "%I2.3", "Bool", "I", "末端ToolID识别针2"),
        ("EE_TriggerAtWork", "%I2.4", "Bool", "I", "气动扳机按压到位"),
        ("EE_TriggerAtHome", "%I2.5", "Bool", "I", "气动扳机松开原位"),
        ("EE_Clamp", "%Q2.0", "Bool", "Q", "快换盘夹紧电磁阀"),
        ("EE_Unclamp", "%Q2.1", "Bool", "Q", "快换盘松开电磁阀"),
        ("EE_TriggerWork", "%Q2.2", "Bool", "Q", "气动扳机按压电磁阀"),
        ("Cell_HoldReq", "%I2.6", "Bool", "I", "过程暂停保持输入信号"),
        ("Cell_ResumeReq", "%I2.7", "Bool", "I", "过程恢复继续输入信号"),
        ("Cell_AbortReq", "%I3.0", "Bool", "I", "过程中止退刀还回信号"),
        ("Tool_Voltage", "%ID64", "Real", "I", "电动工具工作电压模拟量"),
        ("Tool_Current", "%ID68", "Real", "I", "电动工具工作电流模拟量"),
    ]
    csv_rows = [
        {"Name": n, "Data Type": dt, "Logical Address": addr, "Direction": d, "Comment": c}
        for n, addr, dt, d, c in rows
    ]
    bindings = [{"signal": n, "address": addr, "tag_name": f"IO_{n}"} for n, addr, _, _, _ in rows]
    return csv_rows, bindings


def _base_status(st1_has: bool = True, st2_has: bool = True) -> dict[str, dict[str, Any]]:
    def _rest(has_tool: bool, tid: int, opened: bool = False) -> dict[str, Any]:
        return {
            "Dock.Closed": not opened,
            "Dock.Opened": opened,
            "DockCloseSen.Active": not opened,
            "PartPresent.Active": has_tool,
            "PartEmpty.Active": not has_tool,
            "ToolId.Valid": has_tool,
            "ToolId.ToolNo": tid if has_tool else 0,
        }

    return {
        "ST01": _rest(st1_has, 1, False),
        "ST02": _rest(st2_has, 2, False),
        "ST03": {
            "Robot.Ready": True,
            "Robot.CanAccept": True,
            "Robot.Busy": False,
            "Robot.WaitClamp": False,
            "Robot.WaitRelease": False,
            "Robot.InPos": False,
            "Robot.Running": False,
            "Robot.Suspended": False,
            "Robot.Done": False,
            "Robot.Fault": False,
            "Robot.Timeout": False,
            "Robot.HeartbeatLost": False,
            "Robot.ToolRun": False,
            "Robot.Segment": 0,
            "Robot.ErrorCode": 0,
            "Robot.State": 0,
            "QuickChanger.AtA": False,
            "QuickChanger.AtB": True,
            "QuickChanger.Busy": False,
            "EEToolId.Valid": False,
            "EEToolId.ToolNo": 0,
            "TriggerCyl.AtWork": False,
            "TriggerCyl.AtHome": True,
            "PowerV.Value": 0.0,
            "PowerV.HiHi": False,
            "PowerV.LoLo": False,
            "PowerI.Value": 0.0,
            "PowerI.HiHi": False,
            "BattMon.LowBattery": False,
            "BattMon.LowPulse": False,
            "BattMon.EffJobTime": 0,
            "BattMon.Remaining": 1800000,
            "HoldCmd.Active": False,
            "ResumeCmd.Active": False,
            "AbortCmd.Active": False,
        },
    }


def _scan(st1_overrides: dict[str, Any] | None = None, st2_overrides: dict[str, Any] | None = None, st3_overrides: dict[str, Any] | None = None, host: dict[str, Any] | None = None, dt_ms: int = 100) -> dict[str, Any]:
    s = _base_status()
    if st1_overrides:
        s["ST01"].update(st1_overrides)
    if st2_overrides:
        s["ST02"].update(st2_overrides)
    if st3_overrides:
        s["ST03"].update(st3_overrides)
    out: dict[str, Any] = {"dt_ms": dt_ms, "status": s}
    if host:
        out["host"] = host
    return out


def build_replays() -> dict[str, list[dict[str, Any]]]:
    def _idle_host(**extra: Any) -> dict[str, Any]:
        base = {
            "Start": False,
            "Cancel": False,
            "Reset": False,
            "TaskNo": 0,
            "ToolNo": 0,
            "JobNo": 0,
            "HoldReq": False,
            "ResumeReq": False,
            "AbortReq": False,
            "TargetDurationMs": 300,
            "TargetCycles": 1,
        }
        base.update(extra)
        return base

    def _run_tool_order(*, task_no: int, tool_id: int, job_no: int, mode: str) -> list[dict[str, Any]]:
        scans: list[dict[str, Any]] = []

        def rest_state(in_hand: bool, opened: bool) -> tuple[dict[str, Any], dict[str, Any]]:
            present = not in_hand
            st = {
                "Dock.Closed": not opened,
                "Dock.Opened": opened,
                "DockCloseSen.Active": not opened,
                "PartPresent.Active": present,
                "PartEmpty.Active": not present,
                "ToolId.Valid": present,
                "ToolId.ToolNo": tool_id if present else 0,
            }
            return (st, {}) if tool_id == 1 else ({}, st)

        r_full_closed = rest_state(in_hand=False, opened=False)
        r_full_open = rest_state(in_hand=False, opened=True)
        r_empty_open = rest_state(in_hand=True, opened=True)
        r_empty_closed = rest_state(in_hand=True, opened=False)

        # Scans 1-3: Boot S0 -> S5 & propagate Ready/Present/ToolID outputs to ST00
        for _ in range(3):
            scans.append(_scan(*r_full_closed, host=_idle_host()))

        # Scan 4: Host starts order (Dock stays closed until rest station enters S10!)
        scans.append(_scan(*r_full_closed, host=_idle_host(Start=True, TaskNo=task_no, ToolNo=tool_id, JobNo=job_no, TargetDurationMs=300)))
        # Scan 5: ST01/ST02 sees Req_Pick -> S5 -> S10 (Dock.Open)
        scans.append(_scan(*r_full_closed, host=_idle_host()))
        # Scan 6: Dock physically opens -> Rest S10 -> S20 (Allow_Pick=True)
        scans.append(_scan(*r_full_open, host=_idle_host()))
        # Scan 7: ST03 sees Allow_Pick -> S10/S20 -> S12/S22 (Robot.Pick)
        scans.append(_scan(*r_full_open, host=_idle_host()))
        # Scan 8: Robot reaches WaitClamp -> S12/22 -> S14/24
        scans.append(_scan(*r_full_open, {"Robot.CanAccept": True, "Robot.Busy": True, "Robot.WaitClamp": True}, host=_idle_host()))

        if mode == "hardware_fault_mismatch":
            wrong_id = 2 if tool_id == 1 else 1
            for _ in range(2):
                scans.append(_scan(
                    *r_full_open,
                    {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": wrong_id},
                    host=_idle_host(),
                ))
            return scans

        # Scans 9-10: QuickChanger clamps & EEToolId validates (stable_ms=100ms) -> Robot.Clamped, S14 -> S16
        for _ in range(2):
            scans.append(_scan(
                *r_full_open,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.WaitClamp": True},
                host=_idle_host(),
            ))
        # Scans 11-13: Tool lifted out (PartEmpty=True, Dock still open until Rest S20 settle 150ms passes -> S30 Dock.Close)
        scans.append(_scan(
            *r_empty_open,
            {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Done": True, "Robot.CanAccept": True},
            host=_idle_host(),
        ))
        for _ in range(2):
            scans.append(_scan(
                *r_empty_open,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Done": True, "Robot.CanAccept": True},
                host=_idle_host(),
            ))
        # Scans 14-16: Dock closes -> Rest S30 -> S40 -> S0 -> S5; ST03 S18 -> S19 -> S30 (RunJob)
        for _ in range(3):
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Done": True, "Robot.CanAccept": True},
                host=_idle_host(),
            ))
        # Scan 17: Robot.Running -> ST03 S30 -> S35 (TriggerCyl.Work)
        scans.append(_scan(
            *r_empty_closed,
            {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.ToolRun": True, "Robot.Segment": 1, "PowerV.Value": 20.0, "PowerI.Value": 12.5},
            host=_idle_host(),
        ))
        # Scan 18: TriggerCyl.AtWork -> ST03 S35 -> S40 (active testing)
        scans.append(_scan(
            *r_empty_closed,
            {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.ToolRun": True, "Robot.Segment": 2, "TriggerCyl.AtWork": True, "TriggerCyl.AtHome": False, "PowerV.Value": 20.0, "PowerI.Value": 12.5},
            host=_idle_host(),
        ))

        if mode == "hold_resume":
            # Mid-test HoldCmd -> ST03 S40 -> S45 (Robot.Hold, TriggerCyl.Home, Exec_Paused=True)
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.Segment": 2, "TriggerCyl.AtHome": True, "TriggerCyl.AtWork": False, "HoldCmd.Active": True, "PowerV.Value": 20.1, "PowerI.Value": 11.8},
                host=_idle_host(),
            ))
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Suspended": True, "Robot.Segment": 2, "TriggerCyl.AtHome": True, "TriggerCyl.AtWork": False, "HoldCmd.Active": True, "PowerV.Value": 20.2, "PowerI.Value": 0.5},
                host=_idle_host(),
            ))
            # ResumeCmd -> ST03 S45 -> S30 (RunJob from BreakSeg=2) -> S35 -> S40
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Suspended": True, "Robot.Segment": 2, "TriggerCyl.AtHome": True, "TriggerCyl.AtWork": False, "ResumeCmd.Active": True, "PowerV.Value": 20.2, "PowerI.Value": 0.5},
                host=_idle_host(),
            ))
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.ToolRun": True, "Robot.Segment": 3, "TriggerCyl.AtHome": True, "TriggerCyl.AtWork": False, "PowerV.Value": 20.0, "PowerI.Value": 5.0},
                host=_idle_host(),
            ))
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.ToolRun": True, "Robot.Segment": 3, "TriggerCyl.AtWork": True, "TriggerCyl.AtHome": False, "PowerV.Value": 19.9, "PowerI.Value": 13.0},
                host=_idle_host(),
            ))

        if mode == "overcurrent_ng":
            # Overcurrent 42.0A triggers ResultCode=2 -> S40 -> S50
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Running": True, "Robot.ToolRun": True, "Robot.Segment": 3, "TriggerCyl.AtWork": True, "TriggerCyl.AtHome": False, "PowerV.Value": 19.5, "PowerI.Value": 42.0, "PowerI.HiHi": True},
                host=_idle_host(),
            ))
        else:
            # Normal test completion -> ResultCode=1 -> S40 -> S50
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Done": True, "Robot.CanAccept": True, "TriggerCyl.AtWork": True, "TriggerCyl.AtHome": False, "PowerV.Value": 19.8, "PowerI.Value": 12.8},
                host=_idle_host(),
            ))

        # Place phase: S50 -> S55 -> S60/S70 (keep Dock CLOSED while Rest transitions S5 -> S50)
        for _ in range(3):
            scans.append(_scan(
                *r_empty_closed,
                {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.Done": True, "Robot.CanAccept": True, "TriggerCyl.AtHome": True, "TriggerCyl.AtWork": False, "PowerV.Value": 19.8, "PowerI.Value": 0.2},
                host=_idle_host(),
            ))

        # Rest opens dock -> Allow_Place=True -> ST03 S60 -> S62 (Robot.Place) -> WaitRelease
        scans.append(_scan(
            *r_empty_open,
            {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.WaitRelease": True, "TriggerCyl.AtHome": True},
            host=_idle_host(),
        ))
        scans.append(_scan(
            *r_empty_open,
            {"QuickChanger.AtA": True, "QuickChanger.AtB": False, "EEToolId.Valid": True, "EEToolId.ToolNo": tool_id, "Robot.WaitRelease": True, "TriggerCyl.AtHome": True},
            host=_idle_host(),
        ))
        # Tool seated on rest + QuickChanger unclamp + Robot.Done (keep Dock OPEN until Rest S60 settle 150ms -> S70!)
        scans.append(_scan(
            *r_full_open,
            {"QuickChanger.AtA": False, "QuickChanger.AtB": True, "EEToolId.Valid": False, "EEToolId.ToolNo": 0, "Robot.Done": True, "Robot.CanAccept": True, "TriggerCyl.AtHome": True},
            host=_idle_host(),
        ))
        for _ in range(3):
            scans.append(_scan(
                *r_full_open,
                {"QuickChanger.AtA": False, "QuickChanger.AtB": True, "EEToolId.Valid": False, "EEToolId.ToolNo": 0, "Robot.Done": True, "Robot.CanAccept": True, "TriggerCyl.AtHome": True},
                host=_idle_host(),
            ))
        # Rest closes dock & verifies ToolID -> Done=1 -> Done=0 -> ST03 S90 -> ST00 S20 -> All S0 -> S5 Ready!
        for _ in range(8):
            scans.append(_scan(
                *r_full_closed,
                {"QuickChanger.AtA": False, "QuickChanger.AtB": True, "Robot.Done": True, "Robot.Ready": True, "Robot.CanAccept": True, "TriggerCyl.AtHome": True},
                host=_idle_host(),
            ))
        return scans

    return {
        "replay_1_tool1_ok": _run_tool_order(task_no=202601, tool_id=1, job_no=101, mode="ok"),
        "replay_2_tool2_ok": _run_tool_order(task_no=202602, tool_id=2, job_no=102, mode="ok"),
        "replay_3_hold_resume_ok": _run_tool_order(task_no=202603, tool_id=1, job_no=103, mode="hold_resume"),
        "replay_4_overcurrent_ng_autoreturn": _run_tool_order(task_no=202604, tool_id=1, job_no=104, mode="overcurrent_ng"),
        "replay_5_hardware_fault_hold": _run_tool_order(task_no=202605, tool_id=1, job_no=105, mode="hardware_fault_mismatch"),
    }


def main() -> None:
    step1 = json.loads(STEP1_SPEC.read_text(encoding="utf-8-sig"))["data"]
    step1_files = dict(step1["files"])
    step1_cell = yaml.safe_load(step1_files["cell.yaml"])
    step1_st01 = yaml.safe_load(step1_files["stations/ST01.yaml"])
    step1_st02 = yaml.safe_load(step1_files["stations/ST02.yaml"])

    cell_text = yaml.safe_dump(build_cell_yaml(step1_cell), allow_unicode=True, sort_keys=False)
    st00_text = yaml.safe_dump(build_st00_yaml(), allow_unicode=True, sort_keys=False)
    st01_text = yaml.safe_dump(_assign_device_ids_for_rest(step1_st01, "ST01", "工具休息架1号位"), allow_unicode=True, sort_keys=False)
    st02_text = yaml.safe_dump(_assign_device_ids_for_rest(step1_st02, "ST02", "工具休息架2号位"), allow_unicode=True, sort_keys=False)
    st03_text = yaml.safe_dump(build_st03_yaml(), allow_unicode=True, sort_keys=False)

    assert not _PLC_CODE_FORBIDDEN_CORE_RE.search(cell_text), _PLC_CODE_FORBIDDEN_CORE_RE.search(cell_text)
    for name, txt in (("ST00", st00_text), ("ST01", st01_text), ("ST02", st02_text), ("ST03", st03_text)):
        m = _PLC_CODE_STATION_FORBIDDEN_RE.search(txt)
        assert not m, f"Forbidden token in {name}: {m.group(0)!r}"

    patch_payload = {
        "kind": "import_files",
        "files": {
            "af-driver-registry.yaml": step1_files["af-driver-registry.yaml"],
            "cell.yaml": cell_text,
            "stations/ST00.yaml": st00_text,
            "stations/ST01.yaml": st01_text,
            "stations/ST02.yaml": st02_text,
            "stations/ST03.yaml": st03_text,
        },
    }
    from plc_engine.af.station import build as af_build
    from plc_engine.af.station.spec import Workspace

    compiled_units = af_build.compile_workspace(Workspace(_files=patch_payload["files"]))
    assert compiled_units, "Expected compiled SCL output"

    (OUT_DIR / "patch_4stations.json").write_text(json.dumps(patch_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "DB_KUKA_Robot.scl").write_text(build_db_scl(), encoding="utf-8")
    (OUT_DIR / "host_comm.json").write_text(json.dumps(build_host_comm_items(), ensure_ascii=False, indent=2), encoding="utf-8")

    csv_rows, io_bindings = build_io_rows_and_bindings()
    with (OUT_DIR / "io_table.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=["Name", "Data Type", "Logical Address", "Direction", "Comment"])
        writer.writeheader()
        writer.writerows(csv_rows)
    (OUT_DIR / "io_bindings.json").write_text(json.dumps(io_bindings, ensure_ascii=False, indent=2), encoding="utf-8")

    s7f_binding = {
        "target": "siemens",
        "display_name": "KUKA测试单元主控 S7-1515F-2 PN",
        "controller_model_id": "siemens_s7_1515f",
        "profile": {
            "tia_version": "V19",
            "cpu_type_id": "OrderNumber:6ES7 515-2FM01-0AB0/V2.9",
        },
        "safety_channels": [
            {
                "logical_signal": "Safety.EStopOk",
                "channel_type": "F_DI",
                "physical_address": "%I100.0",
                "safety_module": "F-DI 16x24VDC",
                "comment": "单元急停安全双通道反馈",
            },
            {
                "logical_signal": "Safety.CellGateClosed",
                "channel_type": "F_DI",
                "physical_address": "%I100.1",
                "safety_module": "F-DI 16x24VDC",
                "comment": "KUKA安全围栏门锁闭锁信号",
            },
        ],
        "tasks": [
            {"name": "Main", "type": "cyclic", "interval": "T#10ms", "priority": 1, "pou_instance": "OB1", "role": "main"},
            {"name": "Task_Fast", "type": "cyclic", "interval": "T#2ms", "priority": 5, "pou_instance": "OB30", "role": "fast"},
        ],
        "opcua": {
            "endpoint": "opc.tcp://192.168.10.20:4840",
            "address_style": "siemens_s7",
            "namespace": 3,
        },
    }
    (OUT_DIR / "s7_1515f_binding.json").write_text(json.dumps(s7f_binding, ensure_ascii=False, indent=2), encoding="utf-8")

    for rname, scans in build_replays().items():
        (OUT_DIR / f"{rname}.json").write_text(json.dumps(scans, ensure_ascii=False, indent=2), encoding="utf-8")
    print("GENERATED_ALL_ARTIFACTS_OK")


if __name__ == "__main__":
    main()
