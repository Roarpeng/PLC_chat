"""Explicit, reviewable migration of the AF sampling protocol. No application tag assumptions."""

import yaml

from plc_engine.af.station.capture import windows
from plc_engine.af.station.spec import SpecError, Workspace


def _resolved_device_params(dev) -> dict:
    resolved: dict = {}
    for pin, ps in dev.driver.pins_in.items():
        if ps.kind != "param":
            continue
        if pin in dev.spec.params:
            resolved[pin] = dev.spec.params[pin]
        elif ps.init is not None:
            resolved[pin] = ps.init
    return resolved


def _as_float(val) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val.strip())
        except ValueError:
            return None
    return None


def _device_channel_audit_rows(ws: Workspace) -> list[dict]:
    rows: list[dict] = []
    for sid, st in sorted(ws.stations.items()):
        for name, dev in sorted(ws.plans[sid].items()):
            driver = dev.spec.driver
            if driver not in {"analog_in", "battery_mon"}:
                continue
            thresholds = _resolved_device_params(dev)
            for idx, pins in enumerate(dev.io):
                dev_ref = f"{name}[{idx + 1}]" if dev.is_array else name
                channels = [sig for sig in pins.values() if sig in ws.cell.signals]
                unbound = [sig for sig in channels if not ws.cell.signals[sig].address.strip()]
                faults = [
                    f"{dev_ref}.{status_name}"
                    for status_name in ("Error", "ParamError", "HiHi", "LoLo", "LowBattery")
                    if status_name in dev.driver.status
                ]
                issues: list[str] = []
                if unbound:
                    issues.append(f"物理通道 {', '.join(unbound)} 尚未绑定地址")
                if driver == "analog_in":
                    hihi = _as_float(thresholds.get("i_rHiHi"))
                    hi = _as_float(thresholds.get("i_rHi"))
                    lo = _as_float(thresholds.get("i_rLo"))
                    lolo = _as_float(thresholds.get("i_rLoLo"))
                    s_min = _as_float(thresholds.get("i_rScaleMin"))
                    s_max = _as_float(thresholds.get("i_rScaleMax"))
                    r_min = _as_float(thresholds.get("i_rRawMin"))
                    r_max = _as_float(thresholds.get("i_rRawMax"))
                    if hihi is not None and hi is not None and hihi < hi:
                        issues.append("高高限阈值 (i_rHiHi) 小于高限 (i_rHi)")
                    if lo is not None and lolo is not None and lolo > lo:
                        issues.append("低低限阈值 (i_rLoLo) 大于低限 (i_rLo)")
                    if hi is not None and lo is not None and lo >= hi:
                        issues.append("低限 (i_rLo) 不小于高限 (i_rHi)")
                    if s_min is not None and s_max is not None and s_max <= s_min:
                        issues.append("工程量程上限 (i_rScaleMax) 须大于下限 (i_rScaleMin)")
                    if r_min is not None and r_max is not None and r_max <= r_min:
                        issues.append("原始量程上限 (i_rRawMax) 须大于下限 (i_rRawMin)")
                elif driver == "battery_mon":
                    vmin = _as_float(thresholds.get("i_rJobVmin"))
                    imin = _as_float(thresholds.get("i_rJobImin"))
                    low_i = _as_float(thresholds.get("i_rLowCurrent"))
                    if vmin is None or vmin <= 0:
                        issues.append("作业最低电压阈值 (i_rJobVmin) 未设为正值")
                    if imin is None or imin < 0:
                        issues.append("作业最低电流阈值 (i_rJobImin) 非法")
                    if low_i is None or low_i <= 0:
                        issues.append("低电流换电判定阈值 (i_rLowCurrent) 未设为正值")
                    for t_key in ("i_tLowDelay", "i_tPlanJobTime"):
                        if not str(thresholds.get(t_key) or "").strip():
                            issues.append(f"缺少时间阈值参数 {t_key}")
                rows.append({
                    "kind": driver,
                    "station": sid,
                    "name": st.name,
                    "device": dev_ref,
                    "driver": driver,
                    "label": dev.spec.label or dev_ref,
                    "step": None,
                    "channels": channels,
                    "unbound": unbound,
                    "faults": faults,
                    "thresholds": thresholds,
                    "issues": issues,
                    "legacy": False,
                })
    return rows


def sampling_report(ws: Workspace) -> list[dict]:
    capture_rows = [
        {
            "kind": "sampling_window",
            "station": sid,
            "name": st.name,
            "step": item.step,
            "channels": list(item.channels.values()),
            "unbound": list(item.unbound),
            "faults": list(item.faults),
            "legacy": item.legacy,
        }
        for sid, st in ws.stations.items()
        for item in windows(ws, st).values()
    ]
    return capture_rows + _device_channel_audit_rows(ws)


def upgrade_sampling(files):
    ws = Workspace.from_files(files)
    result = dict(files)
    cell = yaml.safe_load(files["cell.yaml"])
    status = cell.setdefault("host", {}).setdefault("status", {})
    paths = {}
    for row in sampling_report(ws):
        if not row["legacy"]:
            continue
        sid = row["station"]
        path = ws.station_files[sid]
        paths.setdefault(path, set()).add(row["step"])
        for key in ("SampleValid", "SampleComplete"):
            if key in ws.stations[sid].vars or sid + "_" + key in status:
                raise SpecError(f"{sid} 已有 {key}，请先核对同名接口")
            status[sid + "_" + key] = {
                "type": "Bool",
                "value": key,
                "label": key,
                "owner_station": sid,
            }
    if not paths:
        raise SpecError("没有可升级的旧版采集窗口")
    for path, numbers in paths.items():
        doc = yaml.safe_load(files[path])
        doc["vars"].update(SampleValid="Bool", SampleComplete="Bool")
        for step in doc["steps"]:
            actions = step.get("do", [])
            if step["step"] in numbers:
                mark = [
                    s
                    for s in step.get("then", [])
                    if s.get("set") == "SampleReady" and s.get("value") is True
                ]
                if len(mark) != 1:
                    raise SpecError("采集完成条件已被定制，请先核对")
                mark[0]["value"] = "SampleValid"
                step["then"].insert(0, {"set": "SampleComplete", "value": True})
                actions.extend(
                    [
                        {"set": "SampleReady", "value": False},
                        {"set": "SampleComplete", "value": False},
                        {"set": "SampleValid", "value": True},
                    ]
                )
            elif any(
                a.get("set") in ("Sampling", "SampleReady") and a.get("value") is False
                for a in actions
            ):
                for name in ("SampleValid", "SampleComplete", "SampleReady"):
                    if not any(a.get("set") == name for a in actions):
                        actions.append({"set": name, "value": False})
        result[path] = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    result["cell.yaml"] = yaml.safe_dump(cell, sort_keys=False, allow_unicode=True)
    Workspace.from_files(result)
    return result
