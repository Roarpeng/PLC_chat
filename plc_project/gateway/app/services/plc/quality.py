"""Explicit, reviewable migration of the AF sampling protocol. No application tag assumptions."""

import yaml

from plc_engine.af.station.capture import windows
from plc_engine.af.station.spec import SpecError, Workspace


def sampling_report(ws: Workspace) -> list[dict]:
    return [
        {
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
