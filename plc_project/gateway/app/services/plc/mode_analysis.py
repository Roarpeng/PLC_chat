"""Read-only interference analysis and version-bound cold-start exercises."""

from pydantic import Field

from plc_engine.af.methods.resources import Strict, digest
from plc_engine.af.station.coordination import unresolved
from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import SpecError

from . import blueprint_projects as bp


class Inspect(Strict):
    spec_hash: str
    replay_id: str = Field(pattern="^[0-9a-f]{32}$")
    scan: int = Field(ge=1, le=2000)
    actions: list[str] = Field(default_factory=list, max_length=8)
    restart: bool = False


def _stmts_match_call(stmts: tuple, raw_call: str, expected_index: int | None) -> bool:
    for x in stmts:
        if x.call == raw_call:
            if expected_index is None:
                return True
            if x.index == expected_index or (isinstance(x.index, str) and x.index.strip() == str(expected_index)):
                return True
        if x.do and _stmts_match_call(x.do, raw_call, expected_index):
            return True
    return False


def commands(ws):
    result = {}
    for sid, s in ws.stations.items():
        if s.reserved or s.role == "process":
            continue
        for name, plan in ws.plans[sid].items():
            if name not in s.devices:
                continue
            for i, device in enumerate(plan.device_ids):
                ref = f"{name}[{i + 1}]" if plan.is_array else name
                expected_index = (i + 1) if plan.is_array else None
                for method, action in plan.driver.actions.items():
                    if not (action.cmd or action.oneshot or action.params):
                        continue
                    raw_call = f"{name}.{method}"
                    call = f"{ref}.{method}"
                    key = f"{sid}/{call}"
                    matches = [
                        step
                        for step in s.steps
                        if _stmts_match_call((*step.do, *step.then), raw_call, expected_index)
                    ]
                    title = matches[0].name if matches else method
                    result[key] = {
                        "station": sid,
                        "device": device,
                        "device_ref": ref,
                        "key": key,
                        "label": f"{s.name} · {s.devices[name].label or ref} · {title} ({call})",
                        "steps": [x.step for x in matches],
                    }
    return result


def analyze(ws, frame, actions):
    from plc_engine.af.methods.resources import catalog

    selected = commands(ws)
    if not actions or len(actions) != len(set(actions)) or not all(k in selected for k in actions):
        raise SpecError("请选择当前版本中不同的手动动作")
    devices = catalog(ws)
    c = frame.get("coordination")
    if not c or [z["name"] for z in c["zones"]] != [r.name for r in ws.coordination.resources]:
        raise SpecError("该记录缺少同版本互锁证据，请重新导入扫描")
    rows = []
    for key in actions:
        item = selected[key]
        sid = item["station"]
        covered = False
        if c["locked"]:
            rows.append(
                {
                    "key": key,
                    "zone": "全单元",
                    "reason": "单元处于中止或重启复核状态",
                    "type": "locked",
                    "station": sid,
                }
            )
        if any(
            other != key
            and selected[other]["station"] == sid
            and (
                (item["device"] and selected[other]["device"] == item["device"])
                or selected[other].get("device_ref") == item.get("device_ref")
            )
            for other in actions
        ):
            rows.append(
                {
                    "key": key,
                    "zone": item["device"] or item.get("device_ref") or "",
                    "reason": "同一元件收到多个动作",
                    "type": "conflict",
                    "station": sid,
                }
            )
        for zone, z in zip(ws.coordination.resources, c["zones"], strict=True):
            participant = next((m for m in zone.members if m.station == sid), None)
            if not participant:
                continue
            covered = True

            def record(kind, actor, description, step=None, key=key, zone=zone):
                rows.append(
                    {
                        "key": key,
                        "zone": zone.name,
                        "reason": description,
                        "type": kind,
                        "station": actor,
                        "step": step,
                    }
                )

            for m in zone.members:
                actor = m.station
                state = frame["stations"].get(actor, {})
                n = state.get("step")
                if z["owner"] == actor or n in m.hold:
                    record(
                        "conflict",
                        actor,
                        "本机自动步序持有资源" if actor == sid else "其他设备持有资源",
                        n,
                    )
                elif n in m.request or actor in z["waiting"]:
                    record("pending", actor, "自动步序正在申请", n)
                if any(other != key and selected[other]["station"] == actor for other in actions):
                    record("conflict", actor, "同时提出的手动动作涉及同一区域", n)
                if n is None:
                    record("unknown", actor, "缺少工站步骤")
                for contact, want in m.release.items():
                    info = devices[actor]["contacts"][contact]
                    got = state.get("observations", {}).get(contact)
                    label = f"{info['label']} {info['device']} {contact}"
                    if unresolved(info) or type(got) not in (int, bool) or got not in (0, 1):
                        record("unknown", actor, label + " · 释放证据缺失", n)
                    elif bool(got) != want:
                        record(
                            "pending", actor, f"{label} · 期望 {int(want)}，回放值 {int(got)}", n
                        )
            state = frame["stations"].get(sid, {})
            if state.get("step") != ws.stations[sid].initial_step or state.get("alarm"):
                record("pending", sid, "本机尚未回到待命", state.get("step"))
        if not covered:
            rows.append(
                {
                    "key": key,
                    "zone": "范围未知",
                    "reason": "该设备未声明资源边界",
                    "type": "unknown",
                    "station": sid,
                }
            )
    return {
        "actions": [selected[k] for k in actions],
        "rows": rows,
        "scan": frame["scan"],
        "evidence": digest(frame),
    }


def inspect(pid, body):
    from .resource_review import _load

    with bp._project_lock(pid):
        root, _, ws = _load(pid, body.spec_hash)
        if not ws.coordination:
            raise SpecError("当前版本没有已审查的互锁区")
        replay = bp.analysis_trace(pid, body.spec_hash, body.replay_id)
        frames = replay["trace"]
        if not 1 <= body.scan <= len(frames) or any(
            f["scan"] != i for i, f in enumerate(frames, 1)
        ):
            raise SpecError("需要完整的同版逐扫描记录")
        frame = frames[body.scan - 1]
        if not body.restart:
            return analyze(ws, frame, body.actions)
        if not ws.coordination.restart or body.scan >= len(frames) or body.actions:
            raise SpecError("须有上电复核策略及后续反馈，不能同时模拟手动动作")
        if replay.get("drill") or any(f.get("coordination", {}).get("blackout") for f in frames):
            raise SpecError("请从正常记录生成掉电演练，避免混用多次演练")
        # Use only the subsequent observed inputs. Never invent review pulses or
        # treat a pre-cut status, command or stored acknowledgement as fresh.
        tail = []
        for f in frames[body.scan :]:
            status = {}
            for sid, state in f["stations"].items():
                keys = set(ws.stations[sid].devices) | {"IO", "Alarm", "Req"}
                status[sid] = {
                    k: v
                    for k, v in state["observations"].items()
                    if k.split(".")[0].split("[")[0] in keys
                }
            tail.append(
                {
                    "status": status,
                    "host": f["host"]["cmd"],
                    "dt_ms": f["dt_ms"],
                    "power_cycle": not tail,
                }
            )
        result = replay_cell(ws, tail)
        cut = result["trace"][0]["coordination"]["blackout"]
        cut.update(
            last_scan=body.scan,
            task=frame["host"]["cmd"].get("TaskNo"),
            steps={sid: s["step"] for sid, s in frame["stations"].items()},
            claims=[
                {k: z[k] for k in ("name", "owner", "ticket", "waiting")}
                for z in frame["coordination"]["zones"]
                if z["owner"] or z["waiting"]
            ],
        )
        provenance = {
            "origin": body.replay_id,
            "cut": body.scan,
            "digest": digest(frames),
            "spec_hash": body.spec_hash,
        }
        result.update(
            kind="single",
            drill=provenance,
            project_id=pid,
            scenario_name=f"掉电演练 · 原记录 #{body.scan} 后",
            scenario_sha256=digest([provenance, tail]),
            method_lock=replay.get("method_lock"),
        )
        return bp._persist_replay(root, result)
