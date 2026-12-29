"""Station-level Standard Flow Templates (Pick+Place Dual Flow, General Work Station, and Custom Templates)."""
from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from plc_engine.af.station.spec import SpecError, Workspace

from .base import (
    CapabilityOption,
    HookSlotSpec,
    NameMatchRule,
    ParamField,
    preserve_user_step_splices,
    registry,
)
from .pick_place import (
    COMMON_PROBLEMS,
    PICK_HOOKS,
    PICK_PARAMS,
    PICK_PLACE_CAPABILITIES,
    PLACE_HOOKS,
    PLACE_PARAMS,
    STANDARD_PICK_TEMPLATE,
    STANDARD_PLACE_TEMPLATE,
    _alloc_station_id,
    _alloc_station_number,
    _base_cell,
    _default_registry_text,
    _ensure_component,
    _ensure_signal,
    _find_free_seq_base,
    _merge_hooks,
    _merge_params,
    _merge_profile,
    _safe_ident,
    _set_outputs_owner,
    _upsert_link,
)
from .tool_rest import STANDARD_TOOL_REST_STATION_TEMPLATE


def _merge_unique_params(*groups: tuple[ParamField, ...]) -> tuple[ParamField, ...]:
    seen: set[str] = set()
    out: list[ParamField] = []
    for grp in groups:
        for fld in grp:
            if fld.key in seen:
                continue
            seen.add(fld.key)
            out.append(fld)
    return tuple(out)


PICK_PLACE_DUAL_PARAMS: tuple[ParamField, ...] = _merge_unique_params(PICK_PARAMS, PLACE_PARAMS)
PICK_PLACE_DUAL_HOOKS: tuple[HookSlotSpec, ...] = (*PICK_HOOKS, *PLACE_HOOKS)


def _wire_station_to_scheduler(
    files: dict[str, str],
    target_instances: list[str],
    *,
    relation_prefix: str = "调度控制",
) -> dict[str, str]:
    """Attach Sched_Req / Sched_Done links, handshakes, and dispatch steps between ST00 and station(s)."""
    if not target_instances:
        return files
    ws = Workspace.from_files(files)
    out_files = dict(files)
    cell = yaml.safe_load(out_files["cell.yaml"])
    sched_sid = next((sid for sid, st in ws.stations.items() if st.role == "process"), "")
    if not sched_sid or sched_sid not in ws.station_files:
        used_ids = set(ws.stations.keys()) | set(ws.station_types.values())
        used_nums = {int(n) for n in (cell.get("stations") or {}).keys()}
        sched_sid = "ST00" if "ST00" not in used_ids else _alloc_station_id("ST", 10, used_ids)
        sched_num = 0 if 0 not in used_nums else _alloc_station_number(10, used_nums)
        cell.setdefault("stations", {})[sched_num] = "单元调度节点"
        sched_path = f"stations/{sched_sid}.yaml"
        sched_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": sched_sid,
            "number": sched_num,
            "name": "单元调度节点",
            "region": "R1",
            "role": "process",
            "ports": {},
            "steps": [{"step": 0, "name": "调度待命", "when": []}],
            "initial_step": 0,
            "fault_step": 999,
        }
    else:
        sched_path = ws.station_files[sched_sid]
        sched_doc = yaml.safe_load(out_files[sched_path])

    first_inst = target_instances[0]
    if first_inst not in ws.station_files or ws.station_files[first_inst] == sched_path:
        return files

    st_path = ws.station_files[first_inst]
    st_doc = yaml.safe_load(out_files[st_path])

    st_ports = st_doc.setdefault("ports", {})
    st_ports["Sched_Req"] = {"direction": "in", "type": "Bool", "category": "command", "label": "调度启动请求"}
    st_ports["Sched_Done"] = {"direction": "out", "type": "Bool", "category": "feedback", "label": "调度执行完成"}

    # Wire target station Step 0 and Done step(s) for 4-phase Sched_Req / Sched_Done handshake
    st_steps = list(st_doc.get("steps") or [])
    st_fault = int(st_doc.get("fault_step", 999))
    st_s0 = next((s for s in st_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
    if st_s0 is not None:
        s0_do = list(st_s0.get("do") or [])
        if not any(isinstance(x, dict) and x.get("set") == "Port.Sched_Done" for x in s0_do):
            s0_do.append({"set": "Port.Sched_Done", "value": False})
        st_s0["do"] = s0_do
        if st_s0.get("next") is not None:
            old_w = str(st_s0.get("wait") or "").strip()
            if "Port.Sched_Req" not in old_w:
                if not old_w or old_w.upper() in {"TRUE", "HOST.START"}:
                    st_s0["wait"] = "Port.Sched_Req"
                else:
                    st_s0["wait"] = f"Port.Sched_Req AND ({old_w})"
        elif st_s0.get("when"):
            for h in st_s0["when"]:
                if isinstance(h, dict) and h.get("goto") not in (None, 0, st_fault):
                    old_if = str(h.get("if") or "").strip()
                    if "Port.Sched_Req" not in old_if:
                        if not old_if or old_if.upper() in {"TRUE", "HOST.START"}:
                            h["if"] = "Port.Sched_Req"
                        else:
                            h["if"] = f"Port.Sched_Req AND ({old_if})"
    for s in st_steps:
        if not isinstance(s, dict):
            continue
        sno = int(s.get("step", -1))
        if sno != 0 and sno != st_fault and s.get("next") == 0:
            s_do = list(s.get("do") or [])
            if not any(isinstance(x, dict) and x.get("set") == "Port.Sched_Done" for x in s_do):
                s_do.append({"set": "Port.Sched_Done", "value": True})
            s["do"] = s_do
            old_w = str(s.get("wait") or "").strip()
            if "NOT Port.Sched_Req" not in old_w:
                s["wait"] = f"({old_w}) AND NOT Port.Sched_Req" if (old_w and old_w.upper() != "TRUE") else "NOT Port.Sched_Req"
            s_then = list(s.get("then") or [])
            if not any(isinstance(x, dict) and x.get("set") == "Port.Sched_Done" for x in s_then):
                s_then.append({"set": "Port.Sched_Done", "value": False})
            s["then"] = s_then
    st_s999 = next((s for s in st_steps if isinstance(s, dict) and int(s.get("step", -1)) == st_fault), None)
    if st_s999 is not None:
        s999_do = list(st_s999.get("do") or [])
        if not any(isinstance(x, dict) and x.get("set") == "Port.Sched_Done" for x in s999_do):
            s999_do.append({"set": "Port.Sched_Done", "value": False})
        st_s999["do"] = s999_do
    st_doc["steps"] = st_steps

    sched_ports = sched_doc.setdefault("ports", {})
    links = cell.setdefault("links", {})
    handshakes = cell.setdefault("handshakes", {})
    sched_steps = list(sched_doc.get("steps") or [])
    if len(sched_steps) == 1 and sched_steps[0].get("wait") == "FALSE":
        sched_steps = [{"step": 0, "name": "调度待命", "when": []}]
    used_nos = {int(s["step"]) for s in sched_steps if isinstance(s, dict) and "step" in s}

    def _alloc_sched_step(start: int) -> int:
        cand = start
        while cand in used_nos or cand == 999:
            cand += 1
        used_nos.add(cand)
        return cand

    sched_s0 = next((s for s in sched_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
    if sched_s0 is None:
        sched_s0 = {"step": 0, "name": "调度待命", "when": []}
        sched_steps.insert(0, sched_s0)
        used_nos.add(0)
    s0_do = list(sched_s0.get("do") or [])
    s0_when = list(sched_s0.get("when") or [])

    new_pairs: list[tuple[int, int]] = []
    for inst_id in target_instances:
        req_p = f"{inst_id}_Sched_Req"
        done_p = f"{inst_id}_Sched_Done"
        sched_ports.setdefault(req_p, {"direction": "out", "type": "Bool", "category": "command", "label": f"{inst_id} 启动请求"})
        sched_ports.setdefault(done_p, {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{inst_id} 执行完成"})
        rel = f"{relation_prefix}_{inst_id}"
        req_lid = _upsert_link(links, f"L_Sched_{inst_id}_Req", source=f"{sched_sid}.{req_p}", target=f"{inst_id}.Sched_Req", relation=rel, role="request")
        ack_lid = _upsert_link(links, f"L_Sched_{inst_id}_Done", source=f"{inst_id}.Sched_Done", target=f"{sched_sid}.{done_p}", relation=rel, role="ack")
        handshakes[f"HS_Sched_{inst_id}"] = {"relation": rel, "request": req_lid, "ack": ack_lid}

        s_req = _alloc_sched_step(10 + len(new_pairs) * 10)
        s_clr = _alloc_sched_step(s_req + 1)
        new_pairs.append((s_req, s_clr))
        s0_do.append({"set": f"Port.{req_p}", "value": False})
        sched_steps.append({
            "step": s_req,
            "name": f"调度启动 {inst_id}",
            "do": [{"set": f"Port.{req_p}", "value": True}],
            "wait": f"Port.{done_p}",
            "then": [{"set": f"Port.{req_p}", "value": False}],
            "next": s_clr,
        })
        sched_steps.append({
            "step": s_clr,
            "name": f"等待 {inst_id} 完成复位",
            "wait": f"NOT Port.{done_p}",
            "next": 0,
        })

    # Chain all new_pairs sequentially and link from ST00 step 0
    for idx_p in range(len(new_pairs) - 1):
        _req_s, clr_s = new_pairs[idx_p]
        next_req_s, _ = new_pairs[idx_p + 1]
        for s in sched_steps:
            if isinstance(s, dict) and s.get("step") == clr_s:
                s["next"] = next_req_s
                break
    if new_pairs:
        first_new = new_pairs[0][0]
        last_clr = new_pairs[-1][1]
        tail = next((s for s in sched_steps if isinstance(s, dict) and int(s.get("step", -1)) != 0 and s.get("next") == 0 and s.get("step") not in {c for _, c in new_pairs}), None)
        if tail is not None:
            tail["next"] = first_new
        elif not any(isinstance(h, dict) and "Host.Start" in str(h.get("if") or "") for h in s0_when):
            s0_when.append({"if": "Host.Start", "goto": first_new})
        else:
            s0_when.append({"if": "Host.Start", "goto": first_new})
        sched_s0["do"] = s0_do
        sched_s0["when"] = s0_when
        for s in sched_steps:
            if isinstance(s, dict) and s.get("step") == last_clr:
                s["next"] = 0
                break
    if not any(isinstance(s, dict) and int(s.get("step", -1)) == 999 for s in sched_steps):
        sched_steps.append({
            "step": 999,
            "name": "安全故障与复位",
            "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
        })
    sched_doc["steps"] = sorted(sched_steps, key=lambda item: int(item["step"]))

    out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
    out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
    out_files[sched_path] = yaml.safe_dump(sched_doc, allow_unicode=True, sort_keys=False)
    Workspace.from_files(out_files)
    return out_files


class StandardPickPlaceStationTemplate:
    """Atomic Pick+Place dual-flow station template: physical pick/place stations ALWAYS mount both Pick & Place."""

    def __init__(self) -> None:
        self.id = "std.pick_place_station"
        self.version = 1
        self.name = "标准取放工位（取料 + 放料双流程）"
        self.short_badge = "STD-P&P v1"
        self.category = "标准工位节点"
        self.description = (
            "物理取放工位统一成套植入标准 00–70 取料与 00–70 放料双流程及 H2S/S2H 安全互锁，支持自动配对执行器/机器人与多实例生成。"
        )
        self.catalog_visible = True
        self.is_custom = False
        self.base_template_id = ""
        self.roles = ("pair", "attach_hand", "attach_existing", "station_only")
        self.capabilities = PICK_PLACE_CAPABILITIES
        self.params = PICK_PLACE_DUAL_PARAMS
        self.hooks = PICK_PLACE_DUAL_HOOKS
        self.match_rules = NameMatchRule(
            keywords=(
                "取放",
                "取料",
                "放料",
                "上料",
                "下料",
                "休息工位",
                "工具休息",
                "休息位",
                "工具位",
                "工具座",
                "刀库",
                "换爪",
                "移栽",
                "搬运",
                "抓取",
                "落料",
                "机器人",
                "机械手",
                "kuka",
                "夹爪",
                "真空",
                "吸盘",
                "pick",
                "place",
                "dock",
                "load",
                "unload",
            ),
            weight=0.95,
            regex=r"(?:取放|取|抓|吸|拿|放|落|还|上下)(?:料|工具)|工具休息|休息工?位|刀库",
        )

    def default_profile(self) -> dict[str, Any]:
        return {opt.key: opt.default for opt in self.capabilities}

    def default_params(self) -> dict[str, Any]:
        return {fld.key: fld.default for fld in self.params}

    def default_hooks(self) -> dict[str, dict[str, Any]]:
        return {slot.key: {} for slot in self.hooks}

    def infer_profile(self, text: str) -> dict[str, Any]:
        return STANDARD_PICK_TEMPLATE.infer_profile(text)

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "short_badge": self.short_badge,
            "category": self.category,
            "description": self.description,
            "is_custom": self.is_custom,
            "base_template_id": self.base_template_id,
            "keywords": list(self.match_rules.keywords),
            "roles": list(self.roles),
            "capabilities": [c.to_dict() for c in self.capabilities],
            "params": [p.to_dict() for p in self.params],
            "hooks": [h.to_dict() for h in self.hooks],
            "default_profile": self.default_profile(),
            "default_params": self.default_params(),
        }

    def preview(
        self,
        *,
        name: str = "",
        mode: str = "pair",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        pick_prev = STANDARD_PICK_TEMPLATE.preview(name=name or "取放工位", mode=mode, profile=eff_profile, params=eff_params)
        place_prev = STANDARD_PLACE_TEMPLATE.preview(name=name or "取放工位", mode=mode, profile=eff_profile, params=eff_params)

        steps: list[dict[str, Any]] = []
        locked: list[int] = []
        for s in pick_prev["steps"]:
            s_no = 100 + int(s["step"])
            steps.append({**s, "step": s_no, "name": f"取料 · {s['name']}"})
            if s.get("locked"):
                locked.append(s_no)
        for s in place_prev["steps"]:
            s_no = 200 + int(s["step"])
            steps.append({**s, "step": s_no, "name": f"放料 · {s['name']}"})
            if s.get("locked"):
                locked.append(s_no)

        return {
            "template_id": self.id,
            "template_name": self.name,
            "short_badge": self.short_badge,
            "version": self.version,
            "name": (name or "").strip() or "标准取放工位",
            "mode": mode,
            "profile": eff_profile,
            "params": eff_params,
            "locked_steps": locked,
            "station_io_count": pick_prev["station_io_count"],
            "hand_io_count": pick_prev["hand_io_count"],
            "handshake_ports": 8 if mode != "station_only" else 0,
            "steps": steps,
        }

    def instantiate(
        self,
        files: dict[str, str],
        project_name: str,
        *,
        name: str = "",
        mode: str = "pair",
        station_id: str = "",
        hand_station: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        instance_count: int = 1,
        wire_to_scheduler: bool = False,
    ) -> dict[str, str]:
        out_files = dict(files)
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        st_label = (name or "").strip() or "标准取放工位"

        if mode == "attach_existing":
            ws = Workspace.from_files(out_files)
            target_sid = station_id.strip()
            if not target_sid or target_sid not in ws.station_files:
                raise SpecError(f"工站 {target_sid or '(未指定)'} 不存在", code="dangling_ref")
            st_doc = yaml.safe_load(out_files[ws.station_files[target_sid]])
            if st_doc.get("role") == "process":
                raise SpecError("调度节点不支持挂载物理取放模板，请选择物理工位", code="invalid_request", station=target_sid)

            mounted = {
                fn.get("template")
                for fn in (st_doc.get("flow_nodes") or [])
                if isinstance(fn, dict) and not fn.get("detached")
            }
            if {"std.pick_pair", "std.place_pair"}.issubset(mounted):
                raise SpecError(
                    f"工站 {target_sid} 已完整挂载标准取料 + 放料双流程，无需重复植入",
                    code="invalid_request",
                    station=target_sid,
                )

            resolved_hand = hand_station.strip()
            if not resolved_hand:
                peer_from_node = next(
                    (
                        str(fn.get("peer_station") or "")
                        for fn in (st_doc.get("flow_nodes") or [])
                        if isinstance(fn, dict) and not fn.get("detached") and fn.get("peer_station")
                    ),
                    "",
                )
                if peer_from_node:
                    resolved_hand = peer_from_node

            pick_hooks = {k: v for k, v in eff_hooks.items() if k in {"on_pre_pick", "on_grip_fail", "on_post_pick"}}
            place_hooks = {k: v for k, v in eff_hooks.items() if k in {"on_pre_place", "on_release_fail", "on_post_place"}}

            if "std.pick_pair" not in mounted:
                out_files = STANDARD_PICK_TEMPLATE.instantiate(
                    out_files,
                    project_name,
                    name=st_label,
                    mode="attach_existing",
                    station_id=target_sid,
                    hand_station=resolved_hand,
                    profile=eff_profile,
                    params=eff_params,
                    hooks=pick_hooks,
                )
                if not resolved_hand:
                    ws_after = Workspace.from_files(out_files)
                    st_after = yaml.safe_load(out_files[ws_after.station_files[target_sid]])
                    resolved_hand = next(
                        (
                            str(fn.get("peer_station") or "")
                            for fn in (st_after.get("flow_nodes") or [])
                            if isinstance(fn, dict) and fn.get("template") == "std.pick_pair" and not fn.get("detached")
                        ),
                        "",
                    )

            if "std.place_pair" not in mounted:
                out_files = STANDARD_PLACE_TEMPLATE.instantiate(
                    out_files,
                    project_name,
                    name=st_label,
                    mode="attach_existing",
                    station_id=target_sid,
                    hand_station=resolved_hand,
                    profile=eff_profile,
                    params=eff_params,
                    hooks=place_hooks,
                )
            Workspace.from_files(out_files)
            return out_files

        # Fresh station creation (1 or N instances), always mounting BOTH Pick & Place
        count = max(1, min(8, int(instance_count or 1)))
        if not out_files or "af-driver-registry.yaml" not in out_files:
            out_files["af-driver-registry.yaml"] = _default_registry_text()

        cell = yaml.safe_load(out_files["cell.yaml"]) if "cell.yaml" in out_files else _base_cell(project_name)
        problems = cell.setdefault("problems", {})
        for k, v in COMMON_PROBLEMS.items():
            problems.setdefault(k, v)

        existing_ws = Workspace.from_files(out_files) if "cell.yaml" in out_files and any(k.startswith("stations/") for k in out_files) else None
        used_ids: set[str] = set(existing_ws.stations.keys()) | set(existing_ws.station_types.values()) if existing_ws else set()
        used_nums: set[int] = {int(n) for n in (cell.get("stations") or {}).keys()}

        requested_sid = station_id.strip()
        target_instances: list[str] = []

        if count == 1:
            st_id = requested_sid if (requested_sid and requested_sid not in used_ids) else _alloc_station_id("ST", 1, used_ids)
            used_ids.add(st_id)
            st_num = _alloc_station_number(1, used_nums)
            used_nums.add(st_num)
            cell.setdefault("stations", {})[st_num] = st_label
            st_path = f"stations/{st_id}.yaml"
            station_doc = {
                "schema": "station/1",
                "station": st_id,
                "number": st_num,
                "name": st_label,
                "region": "R1",
                "devices": {},
                "ports": {},
                "steps": [
                    {"step": 0, "name": "待命分流", "when": []},
                    {"step": 999, "name": "安全故障与复位", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
                ],
                "flow_nodes": [],
                "initial_step": 0,
                "fault_step": 999,
            }
            out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
            target_instances = [st_id]
        else:
            type_id = _alloc_station_id("T", 1, used_ids)
            used_ids.add(type_id)
            inst_entries: list[dict[str, Any]] = []
            for idx in range(count):
                iid = _alloc_station_id("ST", 1, used_ids)
                used_ids.add(iid)
                inum = _alloc_station_number(1, used_nums)
                used_nums.add(inum)
                inst_label = f"{st_label}{idx + 1}"
                inst_entries.append({"id": iid, "number": inum, "name": inst_label})
                cell.setdefault("stations", {})[inum] = inst_label
                target_instances.append(iid)
            st_path = f"stations/{type_id}.yaml"
            station_doc = {
                "schema": "station/1",
                "station": type_id,
                "number": inst_entries[0]["number"],
                "name": st_label,
                "region": "R1",
                "instances": inst_entries,
                "devices": {},
                "ports": {},
                "steps": [
                    {"step": 0, "name": "待命分流", "when": []},
                    {"step": 999, "name": "安全故障与复位", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
                ],
                "flow_nodes": [],
                "initial_step": 0,
                "fault_step": 999,
            }
            out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)

        paired = mode in {"pair", "attach_hand"}
        resolved_hand = "none"
        if paired:
            if mode == "attach_hand" and hand_station and existing_ws and hand_station in existing_ws.stations:
                resolved_hand = hand_station
            else:
                hand_id = _alloc_station_id("ST", 10, used_ids)
                used_ids.add(hand_id)
                hand_num = _alloc_station_number(10, used_nums)
                used_nums.add(hand_num)
                cell.setdefault("stations", {})[hand_num] = "标准移栽执行器"
                hand_doc = {
                    "schema": "station/1",
                    "station": hand_id,
                    "number": hand_num,
                    "name": "标准移栽执行器",
                    "region": "R1",
                    "devices": {},
                    "vars": {"Hand_Loaded": "Bool", "PickRetry": "Int"},
                    "ports": {},
                    "guards": [],
                    "steps": [
                        {"step": 0, "name": "待机与调度分发", "wait": "Host.Start", "next": 0},
                        {"step": 999, "name": "安全故障与复位", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
                    ],
                    "sequences": {},
                    "flow_nodes": [],
                    "initial_step": 0,
                    "fault_step": 999,
                }
                out_files[f"stations/{hand_id}.yaml"] = yaml.safe_dump(hand_doc, allow_unicode=True, sort_keys=False)
                resolved_hand = hand_id

        ws_shell = Workspace.from_files({**out_files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)})
        if len(ws_shell.stations) > 1:
            station_owners = {int(st_spec.number): sid for sid, st_spec in ws_shell.stations.items()}
            _set_outputs_owner(cell, station_owners)
        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)

        pick_hooks = {k: v for k, v in eff_hooks.items() if k in {"on_pre_pick", "on_grip_fail", "on_post_pick"}}
        place_hooks = {k: v for k, v in eff_hooks.items() if k in {"on_pre_place", "on_release_fail", "on_post_place"}}

        # Pick + Place combined require 2 * count subflow sequences on Hand
        min_hand_base = max(100, ((count * 2 + 2) * 10 + 99) // 100 * 100)
        out_files = STANDARD_PICK_TEMPLATE.instantiate(
            out_files,
            project_name,
            name=st_label,
            mode="attach_existing",
            station_id=target_instances[0],
            hand_station=resolved_hand,
            profile=eff_profile,
            params=eff_params,
            hooks=pick_hooks,
            min_hand_seq_base=min_hand_base,
        )
        out_files = STANDARD_PLACE_TEMPLATE.instantiate(
            out_files,
            project_name,
            name=st_label,
            mode="attach_existing",
            station_id=target_instances[0],
            hand_station=resolved_hand,
            profile=eff_profile,
            params=eff_params,
            hooks=place_hooks,
            min_hand_seq_base=min_hand_base,
        )

        if wire_to_scheduler:
            out_files = _wire_station_to_scheduler(out_files, target_instances)

        Workspace.from_files(out_files)
        return out_files

    def rebuild_station(
        self,
        files: dict[str, str],
        *,
        station_id: str,
        node_id: str,
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        label: str | None = None,
        sync_peer: bool = True,
    ) -> dict[str, str]:
        ws = Workspace.from_files(files)
        if station_id not in ws.station_files:
            raise KeyError(f"工站 {station_id} 不存在")
        st_doc = yaml.safe_load(files[ws.station_files[station_id]])
        cur_files = dict(files)
        for fn in st_doc.get("flow_nodes") or []:
            if not isinstance(fn, dict) or fn.get("detached"):
                continue
            tid = str(fn.get("template") or "")
            if tid in {"std.pick_pair", "std.place_pair"}:
                tpl = STANDARD_PICK_TEMPLATE if tid == "std.pick_pair" else STANDARD_PLACE_TEMPLATE
                cur_files = tpl.rebuild_station(
                    cur_files,
                    station_id=station_id,
                    node_id=str(fn.get("id") or ""),
                    profile=profile,
                    params=params,
                    hooks=hooks,
                    label=label,
                    sync_peer=sync_peer,
                )
        return cur_files


GENERAL_WORK_CAPABILITIES: tuple[CapabilityOption, ...] = (
    CapabilityOption(
        key="has_fixture",
        label="定位/夹紧气缸",
        kind="bool",
        default=True,
        hint="开启后自动生成定位夹紧(Step 10)与松开复位(Step 30)；无夹具工位关闭以避免幽灵 IO",
    ),
    CapabilityOption(
        key="has_part_sensor",
        label="物料到位检测传感器",
        kind="bool",
        default=True,
        hint="关闭后由外部启动或上位机触发直接开始工艺作业",
    ),
    CapabilityOption(
        key="has_result_ok",
        label="工艺合格结果信号 (OK)",
        kind="bool",
        default=False,
        hint="视觉拍照、拧紧机、压装或电测工位开启，等待检测结果信号到位再放行",
    ),
    CapabilityOption(
        key="fault_fixture_policy",
        label="异常停机时夹具策略",
        kind="enum",
        default="hold",
        options=(
            {"value": "hold", "label": "保持当前状态（防掉件）"},
            {"value": "release", "label": "自动松开复位（便人工取件）"},
        ),
        hint="仅当启用定位/夹紧气缸时生效",
    ),
)

GENERAL_WORK_PARAMS: tuple[ParamField, ...] = (
    ParamField("t_clamp_ms", "Step 10 定位夹紧超时", "int", 3000, unit="ms", min=200, max=30000, step=100),
    ParamField("t_work_ms", "Step 20 工艺作业超时", "int", 5000, unit="ms", min=200, max=60000, step=100),
    ParamField("work_dwell_ms", "Step 20 作业保持/稳态时间", "int", 500, unit="ms", min=20, max=30000, step=50),
    ParamField("t_release_ms", "Step 30 松开复位超时", "int", 3000, unit="ms", min=200, max=30000, step=100),
)

GENERAL_WORK_HOOKS: tuple[HookSlotSpec, ...] = (
    HookSlotSpec(
        key="on_pre_work",
        label="作业启动附加允许条件（Step 00）",
        step_no=0,
        description="附加在待机启动判据上的前置互锁或允许表达式",
        fields=({"key": "extra_wait", "label": "附加允许条件表达式", "type": "str", "placeholder": "例：Host.Start"},),
    ),
    HookSlotSpec(
        key="on_work_custom",
        label="工艺作业说明（Step 20）",
        step_no=20,
        description="对拧紧/焊接/拍照/装配核心步的工艺要求备注",
        fields=({"key": "note", "label": "工艺动作描述", "type": "str", "placeholder": "例：触发视觉拍照并等待结果OK"},),
    ),
)


class StandardGeneralWorkStationTemplate:
    """Standard 00-40 + 999 General Work Station (Machining / Inspection / Assembly)."""

    def __init__(self) -> None:
        self.id = "std.general_work_station"
        self.version = 1
        self.name = "通用作业工位（加工 / 检测 / 装配）"
        self.short_badge = "STD-WORK v1"
        self.category = "标准工位节点"
        self.description = (
            "面向拧紧、焊接、视觉检测、压装、装配等单站工艺的 00–40 + 999 标准工位骨架，按硬件能力自动裁剪气缸/传感器与故障夹紧策略。"
        )
        self.catalog_visible = True
        self.is_custom = False
        self.base_template_id = ""
        self.roles = ("station_only", "attach_existing")
        self.capabilities = GENERAL_WORK_CAPABILITIES
        self.params = GENERAL_WORK_PARAMS
        self.hooks = GENERAL_WORK_HOOKS
        self.match_rules = NameMatchRule(
            keywords=(
                "加工",
                "拧紧",
                "焊接",
                "检测",
                "拍照",
                "视觉",
                "装配",
                "压装",
                "点胶",
                "测试",
                "贴标",
                "打标",
                "打磨",
                "作业",
                "work",
                "inspect",
                "test",
                "weld",
                "press",
                "assemble",
            ),
            weight=0.92,
            regex=r"(?:加工|拧紧|焊接|检测|拍照|视觉|装配|压装|点胶|测试|贴标|打标)(?:工?位|站|单元)?",
        )

    def default_profile(self) -> dict[str, Any]:
        return {opt.key: opt.default for opt in self.capabilities}

    def default_params(self) -> dict[str, Any]:
        return {fld.key: fld.default for fld in self.params}

    def default_hooks(self) -> dict[str, dict[str, Any]]:
        return {slot.key: {} for slot in self.hooks}

    def infer_profile(self, text: str) -> dict[str, Any]:
        profile = self.default_profile()
        low = (text or "").lower()
        if any(k in low for k in ("无夹具", "无气缸", "纯检测", "no_fixture")):
            profile["has_fixture"] = False
        if any(k in low for k in ("无传感", "无到位")):
            profile["has_part_sensor"] = False
        if any(k in low for k in ("检测", "拍照", "视觉", "测试", "合格", "ok", "inspect")):
            profile["has_result_ok"] = True
        if any(k in low for k in ("松开", "释放", "release")):
            profile["fault_fixture_policy"] = "release"
        return profile

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "short_badge": self.short_badge,
            "category": self.category,
            "description": self.description,
            "is_custom": self.is_custom,
            "base_template_id": self.base_template_id,
            "keywords": list(self.match_rules.keywords),
            "roles": list(self.roles),
            "capabilities": [c.to_dict() for c in self.capabilities],
            "params": [p.to_dict() for p in self.params],
            "hooks": [h.to_dict() for h in self.hooks],
            "default_profile": self.default_profile(),
            "default_params": self.default_params(),
        }

    def _build_steps(
        self,
        *,
        profile: dict[str, Any],
        params: dict[str, Any],
        hooks: dict[str, dict[str, Any]],
        comp_work: str,
        base_step: int = 0,
        include_fault: bool = True,
        return_step: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        has_fixture = bool(profile.get("has_fixture", True))
        has_sensor = bool(profile.get("has_part_sensor", True))
        has_ok = bool(profile.get("has_result_ok", False))
        release_on_fault = profile.get("fault_fixture_policy") == "release"
        exit_step = return_step if return_step is not None else base_step

        pre_extra = str((hooks.get("on_pre_work") or {}).get("extra_wait") or "").strip()
        work_note = str((hooks.get("on_work_custom") or {}).get("note") or "").strip()

        base_wait = "PartPresent.Active" if has_sensor else "Host.Start"
        if pre_extra:
            base_wait = f"({base_wait}) AND ({pre_extra})"

        first_after_idle = base_step + (10 if has_fixture else 20)
        after_work = base_step + (30 if has_fixture else 40)

        steps: list[dict[str, Any]] = [
            {
                "step": base_step + 0,
                "name": "00 待机自检",
                "requirement": "检测工件到位与启动条件，准备进入工位作业",
                "wait": base_wait,
                "next": first_after_idle,
            }
        ]
        if has_fixture:
            steps.append(
                {
                    "step": base_step + 10,
                    "name": "10 定位夹紧",
                    "requirement": "驱动定位/夹紧气缸锁紧工件并校验到位",
                    "do": [{"call": "Fixture.A"}],
                    "wait": "Fixture.AtA",
                    "next": base_step + 20,
                    "timeout_ms": int(params["t_clamp_ms"]),
                    "on_timeout": {"alarm": {"component": comp_work, "problem": "动作超时"}},
                }
            )
        steps.append(
            {
                "step": base_step + 20,
                "name": "20 执行工艺作业",
                "requirement": work_note or ("执行工位工艺并校验合格结果信号" if has_ok else "执行工位工艺作业并稳定保持"),
                "wait": "WorkOk.Active" if has_ok else "TRUE",
                "stable_ms": int(params["work_dwell_ms"]),
                "next": after_work,
                "timeout_ms": int(params["t_work_ms"]),
                "on_timeout": {"alarm": {"component": comp_work, "problem": "动作超时"}},
            }
        )
        if has_fixture:
            steps.append(
                {
                    "step": base_step + 30,
                    "name": "30 松开复位",
                    "requirement": "工艺完成后驱动夹紧气缸松开至安全位",
                    "do": [{"call": "Fixture.B"}],
                    "wait": "Fixture.AtB",
                    "next": base_step + 40,
                    "timeout_ms": int(params["t_release_ms"]),
                    "on_timeout": {"alarm": {"component": comp_work, "problem": "动作超时"}},
                }
            )
        steps.append(
            {
                "step": base_step + 40,
                "name": "40 作业完成",
                "requirement": "单周期作业结束，返回待命位",
                "wait": "TRUE",
                "next": exit_step,
            }
        )
        if include_fault:
            s999: dict[str, Any] = {
                "step": 999,
                "name": "安全故障与复位",
                "requirement": "异常停机并等待人工确认复位" + ("（自动松开夹具）" if has_fixture and release_on_fault else ""),
                "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
            }
            if has_fixture and release_on_fault:
                s999["do"] = [{"call": "Fixture.B"}]
            steps.append(s999)

        locked = [base_step + 0, base_step + 40]
        if include_fault:
            locked.append(999)
        return steps, locked

    def _provision_devices_into(
        self,
        *,
        cell: dict[str, Any],
        station_doc: dict[str, Any],
        st_id: str,
        st_num: int,
        multi_station: bool,
        profile: dict[str, Any],
        used_dev_ids: set[str] | None = None,
    ) -> str:
        instances = list(station_doc.get("instances") or [])
        multi_instance = len(instances) > 0
        devices = dict(station_doc.get("devices") or {})
        used_sigs = set((cell.get("signals") or {}).keys())
        dev_ids = used_dev_ids if used_dev_ids is not None else set()

        comp_work = _ensure_component(cell, f"{st_id}_工位执行", st_num, multi_instance=multi_instance)

        def _next_dev_id(iid: str, prefix: str) -> str:
            idx = 1
            while True:
                cand = f"{iid}-{prefix}{idx:02d}"
                if cand not in dev_ids:
                    dev_ids.add(cand)
                    return cand
                idx += 1

        # Keep non-template devices; preserve metadata & params on PartPresent, Fixture, WorkOk
        saved_devs: dict[str, dict[str, Any]] = {}
        saved_inst_devs: dict[str, dict[str, dict[str, Any]]] = {}
        for managed in ("PartPresent", "Fixture", "WorkOk"):
            old_dev = devices.pop(managed, None)
            if isinstance(old_dev, dict):
                saved_devs[managed] = copy.deepcopy(old_dev)
            for inst in instances:
                if isinstance(inst, dict):
                    iid = str(inst.get("id") or "")
                    (inst.get("io") or {}).pop(managed, None)
                    old_idv = (inst.get("devices") or {}).pop(managed, None)
                    if iid and isinstance(old_idv, dict):
                        saved_inst_devs.setdefault(iid, {})[managed] = copy.deepcopy(old_idv)

        def _restore_dev(dev_name: str, spec: dict[str, Any]) -> dict[str, Any]:
            old = saved_devs.get(dev_name)
            if not old:
                return spec
            for k in ("device_id", "location", "component", "label", "params"):
                if old.get(k):
                    spec[k] = copy.deepcopy(old[k])
            return spec

        def _restore_inst_dev(iid: str, dev_name: str, prefix: str, loc_fallback: str, comp_name: str) -> dict[str, Any]:
            old_idv = saved_inst_devs.get(iid, {}).get(dev_name) or {}
            dev_id = str(old_idv.get("device_id") or "")
            if not dev_id:
                dev_id = _next_dev_id(iid, prefix)
            else:
                dev_ids.add(dev_id)
            return {
                "device_id": dev_id,
                "location": str(old_idv.get("location") or loc_fallback),
                "component": str(old_idv.get("component") or comp_name),
            }

        if profile.get("has_part_sensor", True):
            if multi_instance:
                devices["PartPresent"] = _restore_dev("PartPresent", {"driver": "digital_sensor", "label": "工件到位检测", "component": comp_work})
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    sig = _safe_ident(f"{iid}_PartPresent_In", iid, used_sigs)
                    _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 工件到位传感", owner_station=None)
                    inst.setdefault("io", {})["PartPresent"] = {"i_bRaw": sig}
                    inst.setdefault("devices", {})["PartPresent"] = _restore_inst_dev(
                        iid, "PartPresent", "BG", str(inst.get("location") or inst.get("name") or iid), comp_work
                    )
            else:
                sig = _safe_ident(f"{st_id}_PartPresent_In", st_id, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 工件到位传感", owner_station=None)
                devices["PartPresent"] = _restore_dev("PartPresent", {
                    "driver": "digital_sensor",
                    "label": "工件到位检测",
                    "component": comp_work,
                    "io": {"i_bRaw": sig},
                })

        if profile.get("has_fixture", True):
            if multi_instance:
                devices["Fixture"] = _restore_dev("Fixture", {"driver": "actuator_2pos", "label": "定位夹紧气缸", "component": comp_work})
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    owner_inst = iid if (multi_station or len(instances) > 1) else None
                    s_a = _safe_ident(f"{iid}_Fix_AtA", iid, used_sigs)
                    s_b = _safe_ident(f"{iid}_Fix_AtB", iid, used_sigs)
                    q_a = _safe_ident(f"{iid}_Fix_CmdA", iid, used_sigs)
                    q_b = _safe_ident(f"{iid}_Fix_CmdB", iid, used_sigs)
                    _ensure_signal(cell, s_a, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 夹紧到位", owner_station=None)
                    _ensure_signal(cell, s_b, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 松开到位", owner_station=None)
                    _ensure_signal(cell, q_a, dir_="Q", st_num=inum, component=comp_work, label=f"{iid} 夹紧阀", owner_station=owner_inst)
                    _ensure_signal(cell, q_b, dir_="Q", st_num=inum, component=comp_work, label=f"{iid} 松开阀", owner_station=owner_inst)
                    inst.setdefault("io", {})["Fixture"] = {"i_bAtA": s_a, "i_bAtB": s_b, "o_qA": q_a, "o_qB": q_b}
                    inst.setdefault("devices", {})["Fixture"] = _restore_inst_dev(
                        iid, "Fixture", "FX", str(inst.get("location") or inst.get("name") or iid), comp_work
                    )
            else:
                owner = st_id if multi_station else None
                s_a = _safe_ident(f"{st_id}_Fix_AtA", st_id, used_sigs)
                s_b = _safe_ident(f"{st_id}_Fix_AtB", st_id, used_sigs)
                q_a = _safe_ident(f"{st_id}_Fix_CmdA", st_id, used_sigs)
                q_b = _safe_ident(f"{st_id}_Fix_CmdB", st_id, used_sigs)
                _ensure_signal(cell, s_a, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 夹紧到位", owner_station=None)
                _ensure_signal(cell, s_b, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 松开到位", owner_station=None)
                _ensure_signal(cell, q_a, dir_="Q", st_num=st_num, component=comp_work, label=f"{st_id} 夹紧阀", owner_station=owner)
                _ensure_signal(cell, q_b, dir_="Q", st_num=st_num, component=comp_work, label=f"{st_id} 松开阀", owner_station=owner)
                devices["Fixture"] = _restore_dev("Fixture", {
                    "driver": "actuator_2pos",
                    "label": "定位夹紧气缸",
                    "component": comp_work,
                    "io": {"i_bAtA": s_a, "i_bAtB": s_b, "o_qA": q_a, "o_qB": q_b},
                })

        if profile.get("has_result_ok", False):
            if multi_instance:
                devices["WorkOk"] = _restore_dev("WorkOk", {"driver": "digital_sensor", "label": "作业结果合格信号", "component": comp_work})
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    sig = _safe_ident(f"{iid}_WorkOk_In", iid, used_sigs)
                    _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 作业合格OK反馈", owner_station=None)
                    inst.setdefault("io", {})["WorkOk"] = {"i_bRaw": sig}
                    inst.setdefault("devices", {})["WorkOk"] = _restore_inst_dev(
                        iid, "WorkOk", "OK", str(inst.get("location") or inst.get("name") or iid), comp_work
                    )
            else:
                sig = _safe_ident(f"{st_id}_WorkOk_In", st_id, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 作业合格OK反馈", owner_station=None)
                devices["WorkOk"] = _restore_dev("WorkOk", {
                    "driver": "digital_sensor",
                    "label": "作业结果合格信号",
                    "component": comp_work,
                    "io": {"i_bRaw": sig},
                })

        station_doc["devices"] = devices
        return comp_work

    def _prune_removed_signals(self, cell: dict[str, Any], st_id: str, inst_ids: list[str], profile: dict[str, Any]) -> None:
        sigs = cell.get("signals") or {}
        prefixes = {st_id, *inst_ids}
        for k in list(sigs.keys()):
            if not profile.get("has_fixture", True) and any(k.startswith(f"{px}_Fix_") for px in prefixes):
                sigs.pop(k, None)
            if not profile.get("has_part_sensor", True) and any(k.startswith(f"{px}_PartPresent_") for px in prefixes):
                sigs.pop(k, None)
            if not profile.get("has_result_ok", False) and any(k.startswith(f"{px}_WorkOk_") for px in prefixes):
                sigs.pop(k, None)

    def preview(
        self,
        *,
        name: str = "",
        mode: str = "station_only",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        steps, locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=self.default_hooks(),
            comp_work="工位执行",
        )
        station_io = (
            (1 if eff_profile.get("has_part_sensor", True) else 0)
            + (4 if eff_profile.get("has_fixture", True) else 0)
            + (1 if eff_profile.get("has_result_ok", False) else 0)
        )
        return {
            "template_id": self.id,
            "template_name": self.name,
            "short_badge": self.short_badge,
            "version": self.version,
            "name": (name or "").strip() or "通用作业工位",
            "mode": mode,
            "profile": eff_profile,
            "params": eff_params,
            "locked_steps": locked,
            "station_io_count": station_io,
            "hand_io_count": 0,
            "handshake_ports": 0,
            "steps": [
                {
                    "step": s["step"],
                    "name": s["name"],
                    "requirement": s.get("requirement", ""),
                    "locked": s["step"] in locked,
                    "timeout_ms": s.get("timeout_ms"),
                }
                for s in steps
                if s["step"] != 999
            ],
        }

    def instantiate(
        self,
        files: dict[str, str],
        project_name: str,
        *,
        name: str = "",
        mode: str = "station_only",
        station_id: str = "",
        hand_station: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        instance_count: int = 1,
        wire_to_scheduler: bool = False,
    ) -> dict[str, str]:
        out_files = dict(files)
        if not out_files or "af-driver-registry.yaml" not in out_files:
            out_files["af-driver-registry.yaml"] = _default_registry_text()

        cell = yaml.safe_load(out_files["cell.yaml"]) if "cell.yaml" in out_files else _base_cell(project_name)
        problems = cell.setdefault("problems", {})
        for k, v in COMMON_PROBLEMS.items():
            problems.setdefault(k, v)

        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        st_label = (name or "").strip() or "通用作业工位"

        if mode == "attach_existing":
            ws = Workspace.from_files(out_files)
            target_sid = station_id.strip()
            if not target_sid or target_sid not in ws.station_files:
                raise SpecError(f"工站 {target_sid or '(未指定)'} 不存在", code="dangling_ref")
            st_path = ws.station_files[target_sid]
            st_doc = yaml.safe_load(out_files[st_path])
            if st_doc.get("role") == "process":
                raise SpecError("调度节点不支持挂载通用作业模板，请选择物理工位", code="invalid_request", station=target_sid)
            existing_nodes = list(st_doc.get("flow_nodes") or [])
            if any(isinstance(n, dict) and n.get("template") == self.id and not n.get("detached") for n in existing_nodes):
                raise SpecError(f"工站 {target_sid} 已挂载 {self.short_badge}", code="invalid_request", station=target_sid)

            st_key = str(st_doc["station"])
            st_num = int(st_doc["number"])
            comp_work = self._provision_devices_into(
                cell=cell,
                station_doc=st_doc,
                st_id=st_key,
                st_num=st_num,
                multi_station=len(ws.stations) > 1,
                profile=eff_profile,
            )
            base_step = _find_free_seq_base(st_doc)
            work_steps, locked = self._build_steps(
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_work=comp_work,
                base_step=base_step,
                include_fault=False,
                return_step=0,
            )
            cur_steps = list(st_doc.get("steps") or [])
            s0 = next((s for s in cur_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
            if s0 is None:
                s0 = {"step": 0, "name": "待命分流", "when": []}
                cur_steps.insert(0, s0)
            s0.setdefault("when", []).append({"if": "Host.Start", "goto": base_step})
            st_doc["steps"] = sorted([*cur_steps, *work_steps], key=lambda item: int(item["step"]))
            existing_nodes.append(
                {
                    "id": f"fn_work_{st_key}",
                    "template": self.id,
                    "version": self.version,
                    "label": st_label,
                    "role": "standalone",
                    "peer_station": "",
                    "peer_node_id": "",
                    "sequence": "",
                    "step_range": [base_step, base_step + 40],
                    "locked_steps": locked,
                    "profile": eff_profile,
                    "params": eff_params,
                    "hooks": eff_hooks,
                    "detached": False,
                }
            )
            st_doc["flow_nodes"] = existing_nodes
            out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
            out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
            Workspace.from_files(out_files)
            return out_files

        count = max(1, min(8, int(instance_count or 1)))
        existing_ws = Workspace.from_files(out_files) if "cell.yaml" in out_files and any(k.startswith("stations/") for k in out_files) else None
        used_ids: set[str] = set(existing_ws.stations.keys()) | set(existing_ws.station_types.values()) if existing_ws else set()
        used_nums: set[int] = {int(n) for n in (cell.get("stations") or {}).keys()}

        target_instances: list[str] = []
        if count == 1:
            st_id = station_id.strip() if (station_id.strip() and station_id.strip() not in used_ids) else _alloc_station_id("ST", 1, used_ids)
            used_ids.add(st_id)
            st_num = _alloc_station_number(1, used_nums)
            used_nums.add(st_num)
            cell.setdefault("stations", {})[st_num] = st_label
            st_key = st_id
            st_path = f"stations/{st_id}.yaml"
            station_doc: dict[str, Any] = {
                "schema": "station/1",
                "station": st_id,
                "number": st_num,
                "name": st_label,
                "region": "R1",
                "devices": {},
                "ports": {},
                "steps": [],
                "flow_nodes": [],
                "initial_step": 0,
                "fault_step": 999,
            }
            target_instances = [st_id]
        else:
            type_id = _alloc_station_id("T", 1, used_ids)
            used_ids.add(type_id)
            inst_entries = []
            for idx in range(count):
                iid = _alloc_station_id("ST", 1, used_ids)
                used_ids.add(iid)
                inum = _alloc_station_number(1, used_nums)
                used_nums.add(inum)
                inst_label = f"{st_label}{idx + 1}"
                inst_entries.append({"id": iid, "number": inum, "name": inst_label})
                cell.setdefault("stations", {})[inum] = inst_label
                target_instances.append(iid)
            st_key = type_id
            st_num = inst_entries[0]["number"]
            st_path = f"stations/{type_id}.yaml"
            station_doc = {
                "schema": "station/1",
                "station": type_id,
                "number": st_num,
                "name": st_label,
                "region": "R1",
                "instances": inst_entries,
                "devices": {},
                "ports": {},
                "steps": [],
                "flow_nodes": [],
                "initial_step": 0,
                "fault_step": 999,
            }

        multi_station = bool(existing_ws and len(existing_ws.stations) >= 1) or count > 1
        comp_work = self._provision_devices_into(
            cell=cell,
            station_doc=station_doc,
            st_id=st_key,
            st_num=st_num,
            multi_station=multi_station,
            profile=eff_profile,
        )
        steps, locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comp_work=comp_work,
            base_step=0,
            include_fault=True,
        )
        station_doc["steps"] = steps
        station_doc["flow_nodes"] = [
            {
                "id": f"fn_work_{st_key}",
                "template": self.id,
                "version": self.version,
                "label": st_label,
                "role": "standalone",
                "peer_station": "",
                "peer_node_id": "",
                "sequence": "",
                "step_range": [0, 40],
                "locked_steps": locked,
                "profile": eff_profile,
                "params": eff_params,
                "hooks": eff_hooks,
                "detached": False,
            }
        ]
        station_owners: dict[int, str] = (
            {int(s.number): sid for sid, s in existing_ws.stations.items()} if existing_ws else {}
        )
        if count > 1:
            for inst in station_doc.get("instances") or []:
                if isinstance(inst, dict) and inst.get("id") and inst.get("number") is not None:
                    station_owners[int(inst["number"])] = str(inst["id"])
        else:
            station_owners[int(st_num)] = st_key
        if len(station_owners) > 1:
            _set_outputs_owner(cell, station_owners)
        out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        if wire_to_scheduler:
            out_files = _wire_station_to_scheduler(out_files, target_instances)
        Workspace.from_files(out_files)
        return out_files

    def rebuild_station(
        self,
        files: dict[str, str],
        *,
        station_id: str,
        node_id: str,
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        label: str | None = None,
        sync_peer: bool = True,
    ) -> dict[str, str]:
        ws = Workspace.from_files(files)
        if station_id not in ws.station_files:
            raise KeyError(f"工站 {station_id} 不存在")
        out_files = dict(files)
        cell = yaml.safe_load(out_files["cell.yaml"])
        st_path = ws.station_files[station_id]
        st_doc = yaml.safe_load(out_files[st_path])
        nodes = list(st_doc.get("flow_nodes") or [])
        idx = next((i for i, n in enumerate(nodes) if isinstance(n, dict) and n.get("id") == node_id), None)
        if idx is None:
            raise KeyError(f"流程节点 {node_id} 不存在")
        target = dict(nodes[idx])
        if target.get("detached"):
            raise ValueError(f"流程节点 {target.get('label') or node_id} 已拆解为普通步骤，请直接微调单步")

        eff_profile = _merge_profile(target.get("profile") or self.default_profile(), profile)
        eff_params = _merge_params(target.get("params") or self.default_params(), params)
        eff_hooks = _merge_hooks(target.get("hooks") or self.default_hooks(), hooks)
        if label and label.strip():
            target["label"] = label.strip()
            if (target.get("step_range") or [0, 40])[0] == 0:
                st_doc["name"] = label.strip()
                cell["stations"][int(st_doc["number"])] = label.strip()

        st_key = str(st_doc["station"])
        st_num = int(st_doc["number"])
        inst_ids = [str(inst["id"]) for inst in (st_doc.get("instances") or []) if isinstance(inst, dict)]
        comp_work = self._provision_devices_into(
            cell=cell,
            station_doc=st_doc,
            st_id=st_key,
            st_num=st_num,
            multi_station=len(ws.stations) > 1,
            profile=eff_profile,
        )
        self._prune_removed_signals(cell, st_key, inst_ids, eff_profile)

        s_lo, s_hi = target.get("step_range") or [0, 40]
        attached = int(s_lo) >= 100
        new_steps, new_locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comp_work=comp_work,
            base_step=int(s_lo),
            include_fault=not attached,
            return_step=0 if attached else None,
        )
        orig_steps = list(st_doc.get("steps") or [])
        preserved = [
            s
            for s in orig_steps
            if not (int(s_lo) <= int(s.get("step", -1)) <= int(s_hi)) and (attached or int(s.get("step", -1)) != 999)
        ]
        preserve_user_step_splices(orig_steps, new_steps, preserved)
        st_doc["steps"] = sorted([*preserved, *new_steps], key=lambda item: int(item["step"]))
        target["locked_steps"] = new_locked
        target["profile"] = eff_profile
        target["params"] = eff_params
        target["hooks"] = eff_hooks
        nodes[idx] = target
        st_doc["flow_nodes"] = nodes

        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
        Workspace.from_files(out_files)
        return out_files


class CustomStationTemplate:
    """User-defined reusable station template wrapping a base template or full station_snapshot."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.id = str(spec["id"])
        self.version = int(spec.get("version") or 1)
        self.name = str(spec.get("name") or self.id)
        self.short_badge = str(spec.get("short_badge") or "CUSTOM v1")
        self.category = str(spec.get("category") or "自定义工位模板")
        self.description = str(spec.get("description") or "")
        self.base_template_id = str(spec.get("base_template_id") or "std.pick_place_station")
        self.catalog_visible = True
        self.is_custom = True

        base = registry.get(self.base_template_id) or STANDARD_GENERAL_WORK_STATION_TEMPLATE
        self._base = base
        self.roles = base.roles
        self.capabilities = base.capabilities
        self.params = base.params
        self.hooks = base.hooks
        raw_kws = [str(k).strip() for k in (spec.get("keywords") or []) if str(k).strip()]
        if not raw_kws:
            raw_kws = [self.name]
        self.keywords = tuple(raw_kws)
        self.match_rules = NameMatchRule(keywords=self.keywords, weight=1.15)
        self._saved_profile = dict(spec.get("default_profile") or {})
        self._saved_params = dict(spec.get("default_params") or {})
        self._saved_hooks = copy.deepcopy(spec.get("default_hooks") or {})
        self.station_snapshot: dict[str, Any] | None = (
            copy.deepcopy(spec["station_snapshot"])
            if isinstance(spec.get("station_snapshot"), dict)
            else None
        )

    def default_profile(self) -> dict[str, Any]:
        return _merge_profile(self._base.default_profile(), self._saved_profile)

    def default_params(self) -> dict[str, Any]:
        return _merge_params(self._base.default_params(), self._saved_params)

    def default_hooks(self) -> dict[str, dict[str, Any]]:
        return _merge_hooks(self._base.default_hooks(), self._saved_hooks)

    def infer_profile(self, text: str) -> dict[str, Any]:
        base_inferred = self._base.infer_profile(text)
        return _merge_profile(base_inferred, self._saved_profile)

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "short_badge": self.short_badge,
            "category": self.category,
            "description": self.description,
            "is_custom": True,
            "base_template_id": self.base_template_id,
            "keywords": list(self.keywords),
            "roles": list(self.roles),
            "capabilities": [c.to_dict() for c in self.capabilities],
            "params": [p.to_dict() for p in self.params],
            "hooks": [h.to_dict() for h in self.hooks],
            "default_profile": self.default_profile(),
            "default_params": self.default_params(),
            "has_snapshot": bool(self.station_snapshot),
            **({"station_snapshot": copy.deepcopy(self.station_snapshot)} if self.station_snapshot else {}),
        }

    def preview(
        self,
        *,
        name: str = "",
        mode: str = "pair",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        if self.station_snapshot:
            snap = self.station_snapshot
            snap_steps = [
                {
                    "step": int(s["step"]),
                    "name": str(s.get("name") or f"步骤 {s['step']}"),
                    "requirement": str(s.get("requirement") or ""),
                    "locked": False,
                    "timeout_ms": s.get("timeout_ms"),
                }
                for s in (snap.get("steps") or [])
                if isinstance(s, dict) and int(s.get("step", -1)) != int(snap.get("fault_step", 999))
            ]
            return {
                "template_id": self.id,
                "template_name": self.name,
                "short_badge": self.short_badge,
                "version": self.version,
                "name": (name or "").strip() or self.name,
                "mode": mode,
                "profile": eff_profile,
                "params": eff_params,
                "locked_steps": [],
                "station_io_count": len(snap.get("signals") or {}),
                "hand_io_count": 0,
                "handshake_ports": len(snap.get("ports") or {}),
                "steps": snap_steps,
            }
        res = self._base.preview(name=name or self.name, mode=mode, profile=eff_profile, params=eff_params)
        res["template_id"] = self.id
        res["template_name"] = self.name
        res["short_badge"] = self.short_badge
        return res

    @staticmethod
    def _remap_text(text: str, src_prefixes: list[str], target_sid: str, sig_remap: dict[str, str], comp_remap: dict[str, str]) -> str:
        out = text
        for orig_sig, new_sig in sorted(sig_remap.items(), key=lambda kv: len(kv[0]), reverse=True):
            out = re.sub(rf"\bIO\.{re.escape(orig_sig)}\b", f"IO.{new_sig}", out)
        for orig_comp, new_comp in sorted(comp_remap.items(), key=lambda kv: len(kv[0]), reverse=True):
            out = out.replace(orig_comp, new_comp)
        return out

    def _remap_stmts(
        self,
        stmts: list[dict[str, Any]],
        src_prefixes: list[str],
        target_sid: str,
        sig_remap: dict[str, str],
        comp_remap: dict[str, str],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in stmts:
            if not isinstance(s, dict):
                continue
            ns = copy.deepcopy(s)
            if isinstance(ns.get("value"), str):
                ns["value"] = self._remap_text(ns["value"], src_prefixes, target_sid, sig_remap, comp_remap)
            if isinstance(ns.get("if"), str):
                ns["if"] = self._remap_text(ns["if"], src_prefixes, target_sid, sig_remap, comp_remap)
            if isinstance(ns.get("do"), list):
                ns["do"] = self._remap_stmts(ns["do"], src_prefixes, target_sid, sig_remap, comp_remap)
            out.append(ns)
        return out

    def _remap_handlers(
        self,
        handlers: list[dict[str, Any]],
        src_prefixes: list[str],
        target_sid: str,
        sig_remap: dict[str, str],
        comp_remap: dict[str, str],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for h in handlers:
            if not isinstance(h, dict):
                continue
            nh = copy.deepcopy(h)
            if isinstance(nh.get("if"), str):
                nh["if"] = self._remap_text(nh["if"], src_prefixes, target_sid, sig_remap, comp_remap)
            if isinstance(nh.get("do"), list):
                nh["do"] = self._remap_stmts(nh["do"], src_prefixes, target_sid, sig_remap, comp_remap)
            if isinstance(nh.get("alarm"), dict) and nh["alarm"].get("component"):
                c = str(nh["alarm"]["component"])
                nh["alarm"]["component"] = comp_remap.get(c, c)
            out.append(nh)
        return out

    def _instantiate_from_snapshot(
        self,
        files: dict[str, str],
        project_name: str,
        *,
        name: str = "",
        mode: str = "station_only",
        station_id: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        instance_count: int = 1,
        wire_to_scheduler: bool = False,
    ) -> dict[str, str]:
        assert self.station_snapshot is not None
        snap = copy.deepcopy(self.station_snapshot)
        out_files = dict(files)
        if not out_files or "af-driver-registry.yaml" not in out_files:
            out_files["af-driver-registry.yaml"] = _default_registry_text()

        cell = yaml.safe_load(out_files["cell.yaml"]) if "cell.yaml" in out_files else _base_cell(project_name)
        problems = cell.setdefault("problems", {})
        for k, v in {**COMMON_PROBLEMS, **dict(snap.get("problems") or {})}.items():
            problems.setdefault(k, int(v))

        existing_ws = Workspace.from_files(out_files) if "cell.yaml" in out_files and any(k.startswith("stations/") for k in out_files) else None
        used_ids: set[str] = set(existing_ws.stations.keys()) | set(existing_ws.station_types.values()) if existing_ws else set()
        used_nums: set[int] = {int(n) for n in (cell.get("stations") or {}).keys()}
        used_sigs: set[str] = set((cell.get("signals") or {}).keys())
        used_dev_ids: set[str] = set()
        if existing_ws:
            for st in existing_ws.stations.values():
                for d in st.devices.values():
                    for did in (d.device_id if isinstance(d.device_id, tuple) else (d.device_id,)):
                        if did:
                            used_dev_ids.add(str(did))

        st_label = (name or "").strip() or self.name
        if mode == "attach_existing" and station_id.strip() and existing_ws and station_id.strip() in existing_ws.station_files:
            st_id = station_id.strip()
            st_path = existing_ws.station_files[st_id]
            existing_doc = yaml.safe_load(out_files[st_path]) or {}
            st_num = int(existing_doc["number"])
            st_label = (name or "").strip() or str(existing_doc.get("name") or self.name)
        else:
            req_sid = station_id.strip()
            st_id = req_sid if (req_sid and req_sid not in used_ids) else _alloc_station_id("ST", 1, used_ids)
            used_ids.add(st_id)
            st_num = _alloc_station_number(1, used_nums)
            used_nums.add(st_num)
            cell.setdefault("stations", {})[st_num] = st_label
            st_path = f"stations/{st_id}.yaml"

        src_prefixes = [str(p) for p in dict.fromkeys([snap.get("source_station"), snap.get("source_key")]) if p]

        # Remap components
        comp_remap: dict[str, str] = {}
        snap_comps = dict(snap.get("components") or {})
        for orig_comp, cspec in snap_comps.items():
            new_comp = orig_comp
            for pfx in src_prefixes:
                if orig_comp.startswith(f"{pfx}_"):
                    new_comp = f"{st_id}_{orig_comp[len(pfx) + 1:]}"
                    break
            comp_remap[orig_comp] = new_comp
            if new_comp not in cell.setdefault("components", {}):
                raw_st = cspec.get("station", st_num) if isinstance(cspec, dict) else st_num
                target_st: int | str = "self" if raw_st == "self" else st_num
                used_comp_nos = {
                    int(c["number"])
                    for c in cell["components"].values()
                    if isinstance(c, dict) and c.get("station") == target_st and c.get("number") is not None
                }
                pref_no = int(cspec.get("number", 1)) if isinstance(cspec, dict) else 1
                comp_no = pref_no if pref_no not in used_comp_nos else ((max(used_comp_nos) if used_comp_nos else 0) + 1)
                cell["components"][new_comp] = {"station": target_st, "number": comp_no}

        # Collect existing addresses/tag_names to avoid collisions
        used_addrs = {
            str(s.get("address") or "").strip().upper()
            for s in (cell.get("signals") or {}).values()
            if isinstance(s, dict) and str(s.get("address") or "").strip()
        }
        used_tags = {
            str(s.get("tag_name") or "").strip()
            for s in (cell.get("signals") or {}).values()
            if isinstance(s, dict) and str(s.get("tag_name") or "").strip()
        }

        # Remap signals
        sig_remap: dict[str, str] = {}
        for orig_sig, sspec in (snap.get("signals") or {}).items():
            if not isinstance(sspec, dict):
                continue
            cand = orig_sig
            matched_pfx = False
            for pfx in src_prefixes:
                if orig_sig.startswith(f"{pfx}_"):
                    cand = f"{st_id}_{orig_sig[len(pfx) + 1:]}"
                    matched_pfx = True
                    break
            if not matched_pfx and orig_sig in used_sigs:
                cand = f"{st_id}_{orig_sig}"
            new_sig = _safe_ident(cand, st_id, used_sigs)
            sig_remap[orig_sig] = new_sig
            orig_comp = str(sspec.get("component") or "")
            new_comp = comp_remap.get(orig_comp, orig_comp)
            if new_comp and new_comp not in cell["components"]:
                _ensure_component(cell, new_comp, st_num)
            new_label = str(sspec.get("label") or orig_sig)
            for pfx in src_prefixes:
                new_label = new_label.replace(pfx, st_id)
            new_sig_doc: dict[str, Any] = {
                "dir": sspec.get("dir", "I"),
                "type": sspec.get("type", "Bool"),
                "station": st_num,
                "component": new_comp,
                "label": new_label,
            }
            if sspec.get("dir") == "Q":
                new_sig_doc["owner_station"] = st_id
            if sspec.get("manual_only"):
                new_sig_doc["manual_only"] = True
            addr = str(sspec.get("address") or "").strip()
            if addr and addr.upper() not in used_addrs:
                new_sig_doc["address"] = addr
                used_addrs.add(addr.upper())
            tag = str(sspec.get("tag_name") or "").strip()
            if tag and tag not in used_tags:
                new_sig_doc["tag_name"] = tag
                used_tags.add(tag)
            cell.setdefault("signals", {})[new_sig] = new_sig_doc

        # Remap devices
        devices_out: dict[str, Any] = {}
        for dname, dspec in (snap.get("devices") or {}).items():
            if not isinstance(dspec, dict):
                continue
            nd = copy.deepcopy(dspec)
            if nd.get("component"):
                nd["component"] = comp_remap.get(str(nd["component"]), str(nd["component"]))
            if nd.get("device_id"):
                if isinstance(nd["device_id"], list):
                    nd["device_id"] = [
                        f"{st_id}-{x}" if str(x) in used_dev_ids else str(x)
                        for x in nd["device_id"]
                    ]
                elif str(nd["device_id"]) in used_dev_ids:
                    nd["device_id"] = f"{st_id}-{nd['device_id']}"
            io_val = nd.get("io")
            if isinstance(io_val, dict):
                nd["io"] = {
                    pk: (sig_remap[pv] if isinstance(pv, str) and pv in sig_remap else pv)
                    for pk, pv in io_val.items()
                }
            elif isinstance(io_val, list):
                nd["io"] = [
                    {
                        pk: (sig_remap[pv] if isinstance(pv, str) and pv in sig_remap else pv)
                        for pk, pv in elem.items()
                    }
                    if isinstance(elem, dict) else elem
                    for elem in io_val
                ]
            devices_out[dname] = nd

        # Remap steps, guards, tool
        steps_out: list[dict[str, Any]] = []
        for s in snap.get("steps") or []:
            if not isinstance(s, dict):
                continue
            ns = copy.deepcopy(s)
            for field in ("wait", "stable", "after"):
                if isinstance(ns.get(field), str):
                    ns[field] = self._remap_text(ns[field], src_prefixes, st_id, sig_remap, comp_remap)
            if isinstance(ns.get("do"), list):
                ns["do"] = self._remap_stmts(ns["do"], src_prefixes, st_id, sig_remap, comp_remap)
            if isinstance(ns.get("then"), list):
                ns["then"] = self._remap_stmts(ns["then"], src_prefixes, st_id, sig_remap, comp_remap)
            if isinstance(ns.get("when"), list):
                ns["when"] = self._remap_handlers(ns["when"], src_prefixes, st_id, sig_remap, comp_remap)
            if isinstance(ns.get("on_timeout"), dict) and isinstance(ns["on_timeout"].get("alarm"), dict):
                ac = ns["on_timeout"]["alarm"].get("component")
                if ac:
                    ns["on_timeout"]["alarm"]["component"] = comp_remap.get(str(ac), str(ac))
            steps_out.append(ns)

        guards_out = self._remap_handlers(list(snap.get("guards") or []), src_prefixes, st_id, sig_remap, comp_remap)
        ports_out = copy.deepcopy(snap.get("ports") or {})
        for pspec in ports_out.values():
            if isinstance(pspec, dict):
                pspec.pop("id", None)
                if not wire_to_scheduler and pspec.get("direction") == "in":
                    pspec["optional"] = True

        tool_out = copy.deepcopy(snap.get("tool"))
        if isinstance(tool_out, dict):
            if tool_out.get("signal") in sig_remap:
                tool_out["signal"] = sig_remap[tool_out["signal"]]
            if isinstance(tool_out.get("allow"), str):
                tool_out["allow"] = self._remap_text(tool_out["allow"], src_prefixes, st_id, sig_remap, comp_remap)

        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        step_nos = [int(s["step"]) for s in steps_out if "step" in s]
        min_s = min(step_nos) if step_nos else 0
        max_s = max([n for n in step_nos if n != int(snap.get("fault_step", 999))], default=0)

        station_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": st_id,
            "number": st_num,
            "name": st_label,
            "region": str(snap.get("region") or "R1"),
            "role": str(snap.get("role") or "station"),
            "devices": devices_out,
            **({"vars": copy.deepcopy(snap["vars"])} if snap.get("vars") else {}),
            "ports": ports_out,
            **({"guards": guards_out} if guards_out else {}),
            **({"sequences": copy.deepcopy(snap["sequences"])} if snap.get("sequences") else {}),
            "steps": steps_out,
            "initial_step": int(snap.get("initial_step", 0)),
            "fault_step": int(snap.get("fault_step", 999)),
            "flow_nodes": [
                {
                    "id": f"fn_custom_{st_id}",
                    "template": self.base_template_id if registry.get(self.base_template_id) else "std.general_work_station",
                    "custom_template_id": self.id,
                    "version": self.version,
                    "label": st_label,
                    "role": "standalone",
                    "peer_station": "",
                    "peer_node_id": "",
                    "sequence": "",
                    "step_range": [min_s, max_s],
                    "locked_steps": [],
                    "profile": eff_profile,
                    "params": eff_params,
                    "hooks": eff_hooks,
                    "detached": False,
                }
            ],
        }
        for opt_key in ("stop_step", "reset_step", "start_step", "hold_step", "suspend_step", "complete_step"):
            if snap.get(opt_key) is not None:
                station_doc[opt_key] = int(snap[opt_key])
        if tool_out is not None:
            station_doc["tool"] = tool_out

        station_owners = {
            **({int(s.number): sid for sid, s in existing_ws.stations.items()} if existing_ws else {}),
            st_num: st_id,
        }
        if len(station_owners) > 1:
            _set_outputs_owner(cell, station_owners)
        out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        Workspace.from_files(out_files)
        if wire_to_scheduler:
            out_files = _wire_station_to_scheduler(out_files, [st_id])
        Workspace.from_files(out_files)
        return out_files

    def instantiate(
        self,
        files: dict[str, str],
        project_name: str,
        *,
        name: str = "",
        mode: str = "pair",
        station_id: str = "",
        hand_station: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        instance_count: int = 1,
        wire_to_scheduler: bool = False,
    ) -> dict[str, str]:
        if self.station_snapshot:
            return self._instantiate_from_snapshot(
                files,
                project_name,
                name=name,
                mode=mode,
                station_id=station_id,
                profile=profile,
                params=params,
                hooks=hooks,
                instance_count=instance_count,
                wire_to_scheduler=wire_to_scheduler,
            )
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        out_files = self._base.instantiate(
            files,
            project_name,
            name=(name or "").strip() or self.name,
            mode=mode,
            station_id=station_id,
            hand_station=hand_station,
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            instance_count=instance_count,
            wire_to_scheduler=wire_to_scheduler,
        )
        # Record custom template ID provenance on newly added flow_nodes
        old_node_ids: dict[str, set[str]] = {}
        for path, raw in files.items():
            if path.startswith("stations/") and path.endswith(".yaml"):
                doc = yaml.safe_load(raw) or {}
                if isinstance(doc, dict):
                    old_node_ids[path] = {str(n.get("id")) for n in (doc.get("flow_nodes") or []) if isinstance(n, dict) and n.get("id")}
        updated_provenance = False
        for path, raw in list(out_files.items()):
            if path.startswith("stations/") and path.endswith(".yaml"):
                doc = yaml.safe_load(raw)
                if not isinstance(doc, dict) or not doc.get("flow_nodes"):
                    continue
                prev_ids = old_node_ids.get(path, set())
                changed = False
                for fn in doc["flow_nodes"]:
                    if isinstance(fn, dict) and str(fn.get("id")) not in prev_ids and not fn.get("custom_template_id"):
                        fn["custom_template_id"] = self.id
                        changed = True
                if changed:
                    out_files[path] = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
                    updated_provenance = True
        if updated_provenance:
            Workspace.from_files(out_files)
        return out_files

    def rebuild_station(self, files: dict[str, str], **kwargs: Any) -> dict[str, str]:
        return self._base.rebuild_station(files, **kwargs)


STANDARD_PICK_PLACE_STATION_TEMPLATE = StandardPickPlaceStationTemplate()
STANDARD_GENERAL_WORK_STATION_TEMPLATE = StandardGeneralWorkStationTemplate()


def register_station_templates() -> None:
    registry.register(STANDARD_TOOL_REST_STATION_TEMPLATE)
    registry.register(STANDARD_PICK_PLACE_STATION_TEMPLATE)
    registry.register(STANDARD_GENERAL_WORK_STATION_TEMPLATE)
