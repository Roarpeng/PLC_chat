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
    """Attach Sched_Req / Sched_Done links between an existing process scheduler station and new station(s)."""
    if not target_instances:
        return files
    ws = Workspace.from_files(files)
    sched_sid = next((sid for sid, st in ws.stations.items() if st.role == "process"), "")
    if not sched_sid or sched_sid not in ws.station_files:
        return files
    first_inst = target_instances[0]
    if first_inst not in ws.station_files or ws.station_files[first_inst] == ws.station_files[sched_sid]:
        return files

    out_files = dict(files)
    cell = yaml.safe_load(out_files["cell.yaml"])
    sched_path = ws.station_files[sched_sid]
    st_path = ws.station_files[first_inst]
    sched_doc = yaml.safe_load(out_files[sched_path])
    st_doc = yaml.safe_load(out_files[st_path])

    st_ports = st_doc.setdefault("ports", {})
    st_ports.setdefault("Sched_Req", {"direction": "in", "type": "Bool", "category": "command", "label": "调度启动请求"})
    st_ports.setdefault("Sched_Done", {"direction": "out", "type": "Bool", "category": "feedback", "label": "调度执行完成"})

    sched_ports = sched_doc.setdefault("ports", {})
    links = cell.setdefault("links", {})
    for inst_id in target_instances:
        req_p = f"{inst_id}_Sched_Req"
        done_p = f"{inst_id}_Sched_Done"
        sched_ports.setdefault(req_p, {"direction": "out", "type": "Bool", "category": "command", "label": f"{inst_id} 启动请求"})
        sched_ports.setdefault(done_p, {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{inst_id} 执行完成"})
        rel = f"{relation_prefix}_{inst_id}"
        _upsert_link(links, f"L_Sched_{inst_id}_Req", source=f"{sched_sid}.{req_p}", target=f"{inst_id}.Sched_Req", relation=rel, role="request")
        _upsert_link(links, f"L_Sched_{inst_id}_Done", source=f"{inst_id}.Sched_Done", target=f"{sched_sid}.{done_p}", relation=rel, role="ack")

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

        # Keep non-template devices; manage PartPresent, Fixture, WorkOk cleanly
        for managed in ("PartPresent", "Fixture", "WorkOk"):
            devices.pop(managed, None)
            for inst in instances:
                if isinstance(inst, dict):
                    (inst.get("io") or {}).pop(managed, None)
                    (inst.get("devices") or {}).pop(managed, None)

        if profile.get("has_part_sensor", True):
            if multi_instance:
                devices["PartPresent"] = {"driver": "digital_sensor", "label": "工件到位检测", "component": comp_work}
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    sig = _safe_ident(f"{iid}_PartPresent_In", iid, used_sigs)
                    _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 工件到位传感", owner_station=None)
                    inst.setdefault("io", {})["PartPresent"] = {"i_bRaw": sig}
                    inst.setdefault("devices", {})["PartPresent"] = {
                        "device_id": _next_dev_id(iid, "BG"),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_work,
                    }
            else:
                sig = _safe_ident(f"{st_id}_PartPresent_In", st_id, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 工件到位传感", owner_station=None)
                devices["PartPresent"] = {
                    "driver": "digital_sensor",
                    "label": "工件到位检测",
                    "component": comp_work,
                    "io": {"i_bRaw": sig},
                }

        if profile.get("has_fixture", True):
            if multi_instance:
                devices["Fixture"] = {"driver": "actuator_2pos", "label": "定位夹紧气缸", "component": comp_work}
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
                    inst.setdefault("devices", {})["Fixture"] = {
                        "device_id": _next_dev_id(iid, "FX"),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_work,
                    }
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
                devices["Fixture"] = {
                    "driver": "actuator_2pos",
                    "label": "定位夹紧气缸",
                    "component": comp_work,
                    "io": {"i_bAtA": s_a, "i_bAtB": s_b, "o_qA": q_a, "o_qB": q_b},
                }

        if profile.get("has_result_ok", False):
            if multi_instance:
                devices["WorkOk"] = {"driver": "digital_sensor", "label": "作业结果合格信号", "component": comp_work}
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    sig = _safe_ident(f"{iid}_WorkOk_In", iid, used_sigs)
                    _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_work, label=f"{iid} 作业合格OK反馈", owner_station=None)
                    inst.setdefault("io", {})["WorkOk"] = {"i_bRaw": sig}
                    inst.setdefault("devices", {})["WorkOk"] = {
                        "device_id": _next_dev_id(iid, "OK"),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_work,
                    }
            else:
                sig = _safe_ident(f"{st_id}_WorkOk_In", st_id, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_work, label=f"{st_id} 作业合格OK反馈", owner_station=None)
                devices["WorkOk"] = {
                    "driver": "digital_sensor",
                    "label": "作业结果合格信号",
                    "component": comp_work,
                    "io": {"i_bRaw": sig},
                }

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
        out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        ws_after = Workspace.from_files(out_files)
        if len(ws_after.stations) > 1:
            station_owners = {int(st_spec.number): sid for sid, st_spec in ws_after.stations.items()}
            _set_outputs_owner(cell, station_owners)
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
        preserved = [
            s
            for s in (st_doc.get("steps") or [])
            if not (int(s_lo) <= int(s.get("step", -1)) <= int(s_hi)) and (attached or int(s.get("step", -1)) != 999)
        ]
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
    """User-defined reusable station template wrapping a built-in base template with saved defaults."""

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

        base = registry.get(self.base_template_id) or STANDARD_PICK_PLACE_STATION_TEMPLATE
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
        res = self._base.preview(name=name or self.name, mode=mode, profile=eff_profile, params=eff_params)
        res["template_id"] = self.id
        res["template_name"] = self.name
        res["short_badge"] = self.short_badge
        return res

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
        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        return self._base.instantiate(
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

    def rebuild_station(self, files: dict[str, str], **kwargs: Any) -> dict[str, str]:
        return self._base.rebuild_station(files, **kwargs)


STANDARD_PICK_PLACE_STATION_TEMPLATE = StandardPickPlaceStationTemplate()
STANDARD_GENERAL_WORK_STATION_TEMPLATE = StandardGeneralWorkStationTemplate()


def register_station_templates() -> None:
    registry.register(STANDARD_TOOL_REST_STATION_TEMPLATE)
    registry.register(STANDARD_PICK_PLACE_STATION_TEMPLATE)
    registry.register(STANDARD_GENERAL_WORK_STATION_TEMPLATE)
