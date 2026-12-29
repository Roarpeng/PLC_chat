"""Offline comparison of explicitly sourced scan records and four-phase protocol examples."""

from __future__ import annotations

import json
from typing import Any

from .projection import Execution


def compare_capture(result: dict, capture: dict, build: dict) -> dict:
    """Compare user-supplied observations. Matching metadata cannot authenticate field readings."""
    if not capture:
        return {"status": "pending", "reason": "待采集西门子运行轨迹"}
    keys = ("spec_hash", "project_id", "job_id", "source_sha256")
    if build.get("state") != "done" or not all(
        build.get(k) and build[k] == capture.get(k) for k in keys
    ):
        raise ValueError("轨迹与工程版本、构建或源码不匹配")
    if result["spec_hash"] != capture["spec_hash"] or result["project_id"] != capture["project_id"]:
        raise ValueError("轨迹属于其他工程或版本")
    if (
        capture.get("target") not in ("PLCSIM", "PLC")
        or capture.get("probe") != result["source_hash"]
    ):
        raise ValueError("请核对运行来源与试验指纹")
    if any(capture.get(k) != result.get(k) for k in ("scope", "station", "step")):
        raise ValueError("试验对象或步骤不同")
    rows = capture.get("trace")
    if not isinstance(rows, list) or len(rows) != len(result["trace"]):
        raise ValueError("两份运行轨迹的扫描次数不一致")
    differences = []
    for index, (actual, other) in enumerate(zip(result["trace"], rows, strict=True), 1):
        if (
            not isinstance(other, dict)
            or type(other.get("scan")) is not int
            or other["scan"] != index
            or json.dumps(other.get("inputs"), sort_keys=True)
            != json.dumps(actual["inputs"], sort_keys=True)
        ):
            raise ValueError(f"第 {index} 次扫描的输入或顺序不同")
        values = other.get("observed")
        if not isinstance(values, dict) or values.keys() != actual["observed"].keys():
            raise ValueError(f"第 {index} 次扫描缺少观测量或变量集合不同")
        for key, value in values.items():
            ref = actual["observed"][key]
            if type(value) is not type(ref):
                raise ValueError(f"第 {index} 次扫描 {key} 的数据类型不同或缺测")
            if value != ref:
                differences.append({"scan": index, "variable": key, "iron": ref, "siemens": value})
    return {
        "status": "different" if differences else "matched",
        "differences": differences,
        "job_id": build["job_id"],
        "target": capture["target"],
        "scope": result["scope"],
    }


def audit_requests(rows: list[dict[str, Any]]) -> list[dict]:
    """Audit observed task ownership. A request holds the shared endpoint through ack reset."""
    owner = None
    acknowledged = False
    released = False
    history = []
    for index, row in enumerate(rows, 1):
        active = row["requests"]
        ack = row["ack"]
        if ack is None or active is None:
            raise ValueError(f"第 {index} 次观察缺测，无法判断释放顺序")
        issues = []
        if owner is None:
            if ack:
                issues.append("无请求的旧回执")
            elif len(active) == 1:
                owner = active[0]
            elif len(active) > 1:
                issues.append("同时争用，无法确认占用方")
        if owner:
            if any(req != owner for req in active):
                issues.append("前一请求尚未释放")
            if owner not in active:
                if not acknowledged:
                    issues.append("回执前撤销")
                    owner, acknowledged, released = None, False, False
                elif not ack:
                    owner, acknowledged, released = None, False, False
                else:
                    released = True
            elif released:
                issues.append("回执复位前重入")
            elif ack:
                acknowledged = True
            elif acknowledged:
                issues.append("回执提前复位")
        history.append({"scan": index, "inputs": row, "owner": owner, "issues": issues})
    return history


def scenarios(model: Execution):
    if not model.protocols:
        return []
    _, request, ack = model.protocols[0]
    normal = [([request], False), ([request], True), ([], True), ([], False)]
    cases = {
        "延迟回执": [normal[0]] * 3 + normal[1:],
        "请求提前取消": [normal[0], ([], False)],
        "旧回执": [([], True)],
        "争用同一资源": [normal[0], ([request, "另一请求"], False)],
    }
    return [
        {
            "name": name,
            "request": request,
            "ack": ack,
            "trace": audit_requests([{"requests": req, "ack": signal} for req, signal in sequence]),
        }
        for name, sequence in cases.items()
    ]
