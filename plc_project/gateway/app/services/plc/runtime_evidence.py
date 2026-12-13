"""Identity and observed state transitions for a single read-only monitoring session."""

from datetime import datetime
from time import monotonic


def verify(state, session, values):
    table = state["map"]
    build = table.get("build") or {}
    proof = table.get("identity") or {}
    generation = session.generation

    def reject(reason):
        state.pop("pulse", None)
        return {"verified": False, "reason": reason, "build": build}

    if not session.connected:
        return reject("连接中断")
    if (
        not build
        or build.get("project_id") != state["project_id"]
        or build.get("job_id") != state.get("job_id")
        or not build.get("spec_hash")
    ):
        return reject("未选择可核验的构建快照")
    if not proof:
        return reject("此版本未生成运行标识")
    if proof["endpoint"] != session.endpoint:
        return reject("连接地址与构建目标不同")
    identity = values.get(proof["key"])
    beat = values.get(proof["heartbeat"])
    if not identity or type(beat) is not int:
        return reject("缺少程序标识或心跳")
    if identity != proof["expected"]:
        return reject("运行程序与构建指纹不同")
    now = monotonic()
    prev = state.get("pulse")
    if not prev or prev[0] != generation:
        state["pulse"] = (generation, beat, now, False)
        return {"verified": False, "reason": "等待下一次心跳", "build": build}
    if beat != prev[1]:
        state["pulse"] = (generation, beat, now, True)
    elif now - prev[2] > max(3, session.interval_ms * 0.003):
        return reject("心跳过期")
    elif not prev[3]:
        return {"verified": False, "reason": "等待下一次心跳", "build": build}
    return {"verified": True, "reason": "运行程序与构建一致", "build": build}


def timeline(state, proof, stations):
    log = state.setdefault("timeline", [])
    last = state.setdefault("last", {})
    at = datetime.now().isoformat(timespec="milliseconds")
    now = monotonic()
    if now - state.get("seen", now) > max(4, state.get("interval_ms", 1000) * 0.003):
        log.append({"at": at, "summary": "采样间隔过长，期间状态未知"})
        last.clear()
    state["seen"] = now
    if not proof["verified"]:
        if last.get("gap") != proof["reason"]:
            log.append({"at": at, "summary": proof["reason"]})
        last.clear()
        last["gap"] = proof["reason"]
    else:
        last.pop("gap", None)
        for st in stations:
            sid = st["id"]
            number = st["step"]["number"]
            alarm = st["resolvedAlarm"]
            if number is None or st["waitUnknown"]:
                summary = "缺测，等待原因未知"
            elif alarm:
                summary = "观测到报警 · " + str(
                    alarm.get("summary") or st["blockCode"] or "编码缺失"
                )
            elif st["blocked"]:
                summary = "等待 " + "、".join(
                    (
                        row["provider"]["name"] + " / " + row["provider"]["port"]
                        if row.get("provider")
                        else row.get("deviceId") or row.get("label") or row["variable"] or ""
                    )
                    + " "
                    + str(row.get("expected") or "")
                    for row in st["blockedBy"]
                )
            else:
                summary = "步骤状态 " + str(st["step"]["state"])
            token = (
                number,
                summary,
                st["blockCode"],
                st["commands"],
                st["blockedBy"],
                st["firstAlarm"],
            )
            if last.get(sid) != token:
                log.append(
                    {
                        "at": at,
                        "station": sid,
                        "step": number,
                        "summary": st["name"]
                        + " · "
                        + str(number if number is not None else "未知")
                        + " · "
                        + summary,
                        "blockedBy": st["blockedBy"],
                        "commands": st["commands"],
                        "source": "opcua",
                        "quality": "unknown" if st["waitUnknown"] or number is None else "observed",
                        "firstAlarm": st["firstAlarm"],
                    }
                )
                last[sid] = token
    del log[:-200]
    return list(log)
