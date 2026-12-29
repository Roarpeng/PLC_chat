"""Core H2S/S2H paired Pick & Place (00-70) extensible flow templates."""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

from plc_engine.af.station.spec import SCL_RESERVED, SpecError, Workspace

from .base import (
    CapabilityOption,
    HookSlotSpec,
    NameMatchRule,
    ParamField,
    preserve_user_step_splices,
    registry,
)

_DEFAULT_REGISTRY_PATH = (
    Path(__file__).resolve().parents[1] / "station" / "drivers" / "af-driver-registry.yaml"
)
_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
_STEP_STRIDE = 100

COMMON_PROBLEMS: dict[str, int] = {
    "动作超时": 1,
    "状态不一致": 2,
    "识别不符": 3,
    "条件不满足": 4,
    "外部故障": 5,
    "通信丢失": 6,
    "数据非法": 7,
    "命令被拒绝": 8,
    "掉料报警": 9,
    "传感器互斥异常": 10,
}

PICK_PLACE_CAPABILITIES: tuple[CapabilityOption, ...] = (
    CapabilityOption(
        key="controller",
        label="执行器控制方式",
        kind="enum",
        default="plc_direct",
        options=(
            {"value": "plc_direct", "label": "PLC 直控轴/执行器"},
            {"value": "robot_job", "label": "机器人 Job 模式"},
        ),
        hint="机器人模式下由 robot_job 执行轨迹，仅生成握手与监控点位",
    ),
    CapabilityOption(
        key="end_effector",
        label="末端执行形式",
        kind="enum",
        default="gripper",
        options=(
            {"value": "gripper", "label": "机械夹爪（双位气缸）"},
            {"value": "vacuum", "label": "真空吸盘（含破真空吹气）"},
        ),
        hint="真空模式下在放料 Step 40 自动启用破真空正压吹气延时",
    ),
    CapabilityOption(
        key="has_fixture",
        label="工位定位/夹紧治具",
        kind="bool",
        default=True,
        hint="关闭时不生成定位治具气缸及其解锁/锁紧步骤，避免幽灵 IO",
    ),
    CapabilityOption(
        key="part_sensor",
        label="工位物料检测方式",
        kind="enum",
        default="single",
        options=(
            {"value": "single", "label": "单光电（反相判空）"},
            {"value": "dual", "label": "有/无双传感（带互斥防呆）"},
        ),
        hint="单光电仅生成 1 个输入点；双传感额外生成空位传感及双真异常监视",
    ),
    CapabilityOption(
        key="force_guard",
        label="切入/落位接触力监控",
        kind="bool",
        default=False,
        hint="开启后在 Step 30 增加接触力/扭矩超限联锁检查",
    ),
)

PICK_PARAMS: tuple[ParamField, ...] = (
    ParamField("t_req_ms", "Step 10 请求/预接近超时", "int", 5000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_ack_ms", "Step 20 许可应答超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_enter_ms", "Step 30 占用/切入超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_act_ms", "Step 40 抓取与闭环超时", "int", 1500, unit="ms", min=200, max=30000, step=100),
    ParamField("stable_ms", "Step 40 夹持/负压稳定延时", "int", 120, unit="ms", min=0, max=5000, step=10, hint="推荐 50~200 ms"),
    ParamField("t_exit_ms", "Step 50 垂直脱出/离位超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_clear_ms", "Step 60 撤出干涉区超时", "int", 2000, unit="ms", min=200, max=30000, step=100),
    ParamField("t_reset_ms", "Step 70 握手清零超时", "int", 1000, unit="ms", min=100, max=30000, step=100),
    ParamField("retry_limit", "Step 40 抓取失败重试次数", "int", 0, unit="次", min=0, max=5, step=1),
)

PLACE_PARAMS: tuple[ParamField, ...] = (
    ParamField("t_req_ms", "Step 10 请求/预接近超时", "int", 5000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_ack_ms", "Step 20 许可应答超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_enter_ms", "Step 30 占用/落位超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_act_ms", "Step 40 释放/破真空超时", "int", 1500, unit="ms", min=200, max=30000, step=100),
    ParamField("blow_ms", "Step 40 破真空正压吹气延时", "int", 80, unit="ms", min=0, max=2000, step=10, hint="推荐 50~150 ms（真空模式下生效）"),
    ParamField("t_exit_ms", "Step 50 脱出/防带回核验超时", "int", 3000, unit="ms", min=200, max=60000, step=100),
    ParamField("t_clear_ms", "Step 60 撤出与授权锁紧超时", "int", 2000, unit="ms", min=200, max=30000, step=100),
    ParamField("t_reset_ms", "Step 70 握手清零超时", "int", 1000, unit="ms", min=100, max=30000, step=100),
)

PICK_HOOKS: tuple[HookSlotSpec, ...] = (
    HookSlotSpec(
        key="on_pre_pick",
        label="取料前附加条件（Step 00/10）",
        step_no=0,
        description="附加在待机自检跃迁判据上的额外工艺条件（如视觉OK或安全允许）",
        fields=({"key": "extra_wait", "label": "附加等待条件表达式", "type": "str", "placeholder": "例：Host.Start"},),
    ),
    HookSlotSpec(
        key="on_grip_fail",
        label="抓取闭环异常分支（Step 40）",
        step_no=40,
        description="抓取超时或闭环失败时的处理策略（重试次数或直接报警停机）",
        fields=(
            {"key": "alarm_reaction", "label": "最终失败停机策略", "type": "select", "options": ["abort", "stop", "hold"]},
        ),
    ),
    HookSlotSpec(
        key="on_post_pick",
        label="取料完成附加备注（Step 70）",
        step_no=70,
        description="取料归零后的工艺说明或下游流转标记",
        fields=({"key": "note", "label": "后置工艺说明", "type": "str", "placeholder": "例：携料前往下一工位"},),
    ),
)

PLACE_HOOKS: tuple[HookSlotSpec, ...] = (
    HookSlotSpec(
        key="on_pre_place",
        label="放料前附加条件（Step 00/10）",
        step_no=0,
        description="附加在带料自检跃迁判据上的额外工艺条件",
        fields=({"key": "extra_wait", "label": "附加等待条件表达式", "type": "str", "placeholder": "例：Host.Start"},),
    ),
    HookSlotSpec(
        key="on_release_fail",
        label="释放异常停机策略（Step 40）",
        step_no=40,
        description="释放或破真空超时时的单元报警反应方式",
        fields=(
            {"key": "alarm_reaction", "label": "超时停机策略", "type": "select", "options": ["abort", "stop", "hold"]},
        ),
    ),
    HookSlotSpec(
        key="on_post_place",
        label="放料后工位流转说明（Step 70）",
        step_no=70,
        description="授权锁紧并握手归零后触发的后续工艺说明",
        fields=({"key": "note", "label": "后续工位工艺说明", "type": "str", "placeholder": "例：触发加工/出料流转"},),
    ),
)


def _default_registry_text() -> str:
    return _DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8")


def _safe_ident(candidate: str, fallback: str, used: set[str]) -> str:
    cleaned = _IDENT_RE.sub("_", candidate).strip("_") or fallback
    if not (cleaned[0].isalpha() or cleaned[0] == "_"):
        cleaned = f"{fallback}_{cleaned}"
    if cleaned.upper() in SCL_RESERVED:
        cleaned = f"{fallback}_{cleaned}"
    out = cleaned
    idx = 2
    while out in used or out.upper() in SCL_RESERVED:
        out = f"{cleaned}_{idx}"
        idx += 1
    used.add(out)
    return out


def _alloc_station_id(prefix: str, start_num: int, existing: set[str]) -> str:
    n = start_num
    while True:
        cand = f"{prefix}{n:02d}"
        if cand not in existing:
            return cand
        n += 1


def _alloc_station_number(preferred: int, existing_nums: set[int]) -> int:
    n = preferred
    while n in existing_nums:
        n += 1
    return n


def _upsert_link(
    links: dict[str, Any],
    preferred_id: str,
    *,
    source: str,
    target: str,
    relation: str,
    role: str,
) -> str:
    for existing_id, spec in links.items():
        if isinstance(spec, dict) and spec.get("target") == target:
            if spec.get("source") == source:
                spec["relation"] = relation
                spec["role"] = role
            return str(existing_id)
    links[preferred_id] = {
        "source": source,
        "target": target,
        "relation": relation,
        "role": role,
    }
    return preferred_id


def _ensure_component(
    cell: dict[str, Any],
    name: str,
    st_num: int,
    *,
    multi_instance: bool = False,
) -> str:
    components = cell.setdefault("components", {})
    if name in components:
        return name
    target_station: int | str = "self" if multi_instance else st_num
    used_nums = {
        int(c["number"])
        for c in components.values()
        if isinstance(c, dict) and c.get("station") == target_station and c.get("number") is not None
    }
    next_no = (max(used_nums) if used_nums else 0) + 1
    components[name] = {"station": target_station, "number": next_no}
    return name


def _ensure_signal(
    cell: dict[str, Any],
    sig_name: str,
    *,
    dir_: str,
    st_num: int,
    component: str,
    label: str,
    owner_station: str | None,
) -> str:
    signals = cell.setdefault("signals", {})
    existing = signals.get(sig_name)
    entry: dict[str, Any] = {
        "dir": dir_,
        "type": "Bool",
        "station": st_num,
        "component": component,
        "label": label,
    }
    if owner_station:
        entry["owner_station"] = owner_station
    if isinstance(existing, dict) and existing.get("address"):
        entry["address"] = existing["address"]
    if isinstance(existing, dict) and existing.get("tag_name"):
        entry["tag_name"] = existing["tag_name"]
    signals[sig_name] = entry
    return sig_name


def _set_outputs_owner(cell: dict[str, Any], station_owners: dict[int, str]) -> None:
    """When workspace expands to multiple stations, ensure Q signals and host.status declare owner_station."""
    for sig in (cell.get("signals") or {}).values():
        if isinstance(sig, dict) and sig.get("dir") == "Q" and not sig.get("owner_station"):
            st_num = sig.get("station")
            if isinstance(st_num, int) and st_num in station_owners:
                sig["owner_station"] = station_owners[st_num]
    if len(station_owners) > 1 and station_owners:
        default_owner = sorted(station_owners.items())[0][1]
        host = cell.get("host")
        if isinstance(host, dict):
            if not host.get("owner_station"):
                host["owner_station"] = default_owner
            statuses = host.get("status")
            if isinstance(statuses, dict):
                for st_spec in statuses.values():
                    if isinstance(st_spec, dict) and not st_spec.get("owner_station"):
                        st_spec["owner_station"] = default_owner


def _base_cell(project_name: str) -> dict[str, Any]:
    safe_name = _safe_ident(project_name or "FlowCell", "FlowCell", set())
    return {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": safe_name,
        "title": project_name or "标准取放工程",
        "regions": {"R1": "核心作业区"},
        "stations": {},
        "components": {},
        "problems": dict(COMMON_PROBLEMS),
        "params": {},
        "signals": {},
        "host": {"fault_rule": "any"},
        "links": {},
        "handshakes": {},
    }


def _find_free_seq_base(station_doc: dict[str, Any], *, min_base: int = 100) -> int:
    used = {int(s["step"]) for s in station_doc.get("steps") or [] if isinstance(s, dict) and isinstance(s.get("step"), int)}
    seq_count = len(station_doc.get("sequences") or {})
    reserved_min = ((seq_count + 2) * 10 + 99) // 100 * 100
    base = max(100, int(min_base), reserved_min)
    while any((base + off) in used for off in (0, 10, 20, 30, 40, 45, 50, 60, 70)):
        base += _STEP_STRIDE
    return base


def _merge_profile(defaults: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(defaults)
    if raw:
        for k, v in raw.items():
            if k in out and v is not None:
                out[k] = v
    return out


def _merge_params(defaults: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(defaults)
    if raw:
        for k, v in raw.items():
            if k in out and v is not None:
                if isinstance(out[k], int) and not isinstance(out[k], bool):
                    if isinstance(v, bool):
                        raise SpecError(f"参数 {k} 不能为布尔值: {v!r}", code="invalid_params")
                    try:
                        out[k] = int(v)
                    except (TypeError, ValueError) as exc:
                        raise SpecError(f"参数 {k} 必须是整数: {v!r}", code="invalid_params") from exc
                else:
                    out[k] = v
    return out


def _merge_hooks(defaults: dict[str, dict[str, Any]], raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    out = copy.deepcopy(defaults)
    if isinstance(raw, dict):
        for slot, payload in raw.items():
            if isinstance(payload, dict):
                out.setdefault(slot, {}).update(payload)
    return out


def _clean_cond(base: str, extra: str = "") -> str:
    extra_str = str(extra or "").strip()
    if not extra_str:
        return base
    return f"({base}) AND ({extra_str})"


def _alarm_entry(comp: str, problem: str, reaction: str | None = None, *, goto: int | None = None) -> dict[str, Any]:
    alarm: dict[str, Any] = {"component": comp, "problem": problem}
    if reaction and reaction != "abort" and goto is None:
        alarm["reaction"] = reaction
    out: dict[str, Any] = {"alarm": alarm}
    if goto is not None:
        out["goto"] = goto
    return out


def _build_station_side_steps(
    *,
    kind: str,  # "pick" | "place"
    st_id: str,
    paired: bool,
    profile: dict[str, Any],
    params: dict[str, Any],
    hooks: dict[str, dict[str, Any]],
    comp_sensor: str,
    comp_fixture: str | None,
    base_step: int = 0,
    include_fault_step: bool = True,
    return_step: int | None = None,
    present_dev: str = "PartPresent",
    empty_dev: str = "PartEmpty",
    fixture_dev: str = "Fixture",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[int]]:
    is_pick = kind == "pick"
    has_fixture = bool(profile.get("has_fixture"))
    dual_sensor = profile.get("part_sensor") == "dual"
    req_sig = "H2S_Req_Pick" if is_pick else "H2S_Req_Place"
    ack_sig = "S2H_Ack_Pick" if is_pick else "S2H_Ack_Place"
    prefix = "Port." if paired else ""
    exit_step = return_step if return_step is not None else base_step

    def p(name: str) -> str:
        return f"{prefix}{name}"

    present_true = f"{present_dev}.Active"
    empty_true = f"{empty_dev}.Active" if dual_sensor else f"NOT {present_dev}.Active"
    empty_check = (
        f"{empty_dev}.Active AND NOT {present_dev}.Active" if dual_sensor else f"NOT {present_dev}.Active"
    )
    present_check = (
        f"{present_dev}.Active AND NOT {empty_dev}.Active" if dual_sensor else f"{present_dev}.Active"
    )

    pre_hook = hooks.get("on_pre_pick" if is_pick else "on_pre_place") or {}
    fail_hook = hooks.get("on_grip_fail" if is_pick else "on_release_fail") or {}
    post_hook = hooks.get("on_post_pick" if is_pick else "on_post_place") or {}
    reaction = str(fail_hook.get("alarm_reaction") or "abort")
    extra_pre = str(pre_hook.get("extra_wait") or "").strip()
    post_note = str(post_hook.get("note") or "").strip()

    # Step 00: 待机自检 / 带料空位自检 + 实时刷新 S2H 状态端口
    s0_when: list[dict[str, Any]] = [
        {
            "if": f"{present_true} AND NOT {p('S2H_Part_Present')}",
            "do": [
                {"set": p("S2H_Part_Present"), "value": True},
                {"set": p("S2H_Part_Empty"), "value": False},
            ],
        },
        {
            "if": f"NOT {present_true} AND {p('S2H_Part_Present')}",
            "do": [
                {"set": p("S2H_Part_Present"), "value": False},
                {"set": p("S2H_Part_Empty"), "value": True},
            ],
        },
    ]
    s0_ready_cond = present_check if is_pick else empty_check
    if paired:
        s0_wait = _clean_cond(f"{s0_ready_cond} AND {p(req_sig)} AND NOT {p('H2S_Op_Done')}", extra_pre)
    else:
        s0_wait = _clean_cond(s0_ready_cond, extra_pre)

    step00: dict[str, Any] = {
        "step": base_step + 0,
        "name": "00 待机自检" if is_pick else "00 空位自检",
        "requirement": f"{'物料到位并停稳' if is_pick else '确认工位无残料且空位有效'}，维持 S2H_Ready=1，收到 {req_sig}=1 进入 Step 10",
        "do": [
            {"set": p("S2H_Ready"), "value": True},
            {"set": p("S2H_Part_Present"), "value": is_pick},
            {"set": p("S2H_Part_Empty"), "value": not is_pick},
        ],
        "when": s0_when,
        "wait": s0_wait,
        "next": base_step + 10,
    }

    # Step 10: 接收请求与解锁治具
    s10_do: list[dict[str, Any]] = []
    if has_fixture:
        s10_do.append({"call": f"{fixture_dev}.B"})
    step10: dict[str, Any] = {
        "step": base_step + 10,
        "name": "10 接收请求与解锁治具" if has_fixture else "10 接收请求与锁定流转",
        "requirement": (
            f"检测到 {req_sig}=1 且 H2S_Op_Done=0；驱动定位治具解锁到位，锁定工位输送线静止"
            if has_fixture
            else f"检测到 {req_sig}=1 且 H2S_Op_Done=0；锁定工位输送线静止（无定位治具）"
        ),
        **({"do": s10_do} if s10_do else {}),
        "wait": f"{fixture_dev}.AtB" if has_fixture else "TRUE",
        "next": base_step + 20,
        "timeout_ms": int(params["t_req_ms"]),
        "on_timeout": _alarm_entry(comp_fixture or comp_sensor, "动作超时"),
    }

    # Step 20: 许可应答 (LOCKED)
    step20: dict[str, Any] = {
        "step": base_step + 20,
        "name": "20 许可应答",
        "requirement": f"治具解锁且物料静止后，置位 {ack_sig}=1，锁定工位所有移动机构",
        "do": [{"set": p(ack_sig), "value": True}],
        "wait": p(ack_sig),
        "next": base_step + 30,
        "timeout_ms": int(params["t_ack_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "状态不一致"),
    }

    # Step 30: 干涉区被占用监控 (LOCKED)
    step30: dict[str, Any] = {
        "step": base_step + 30,
        "name": "30 干涉区占用监控",
        "requirement": f"检测到 H2S_Zone_Clear=0，进入干涉区占用监控态，保持 {ack_sig}=1",
        "wait": f"NOT {p('H2S_Zone_Clear')}" if paired else "TRUE",
        "next": base_step + 40,
        "timeout_ms": int(params["t_enter_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "动作超时"),
    }

    # Step 40: 等待取走 / 等待落位
    if is_pick:
        s40_wait = f"NOT {present_true}" if paired else "TRUE"
        s40_req = f"维持 {ack_sig}=1 静止等待，直至物料被抓离工位"
    else:
        s40_wait = present_true if paired else "TRUE"
        s40_req = "物料落入治具后检测到 S2H_Part_Present 变 1"
    step40: dict[str, Any] = {
        "step": base_step + 40,
        "name": "40 抓取保持等待" if is_pick else "40 落位接收确认",
        "requirement": s40_req,
        "wait": s40_wait,
        "next": base_step + 50,
        "timeout_ms": int(params["t_act_ms"]) + 500,
        "on_timeout": _alarm_entry(comp_sensor, "动作超时", reaction=reaction),
    }

    # Step 50: 离位信号核验 / 防带回核验 (LOCKED)
    if is_pick:
        s50_do = [
            {"set": p("S2H_Part_Present"), "value": False},
            {"set": p("S2H_Part_Empty"), "value": True},
        ]
        s50_wait = empty_true
        s50_name = "50 离位信号核验"
        s50_req = "物料提起离位，翻转 S2H_Part_Present=0、S2H_Part_Empty=1"
    else:
        s50_do = [
            {"set": p("S2H_Part_Present"), "value": True},
            {"set": p("S2H_Part_Empty"), "value": False},
        ]
        s50_wait = present_true
        s50_name = "50 防带回核验"
        s50_req = "执行器垂直退回期间持续监测 S2H_Part_Present=1，防止物料粘连被带起"
    step50: dict[str, Any] = {
        "step": base_step + 50,
        "name": s50_name,
        "requirement": s50_req,
        "do": s50_do,
        "wait": s50_wait,
        "next": base_step + 60,
        "timeout_ms": int(params["t_exit_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "状态不一致"),
    }

    # Step 60: 撤出干涉区与完成复核 / 授权锁紧 (LOCKED SAFETY SKELETON)
    s60_then: list[dict[str, Any]] = [{"set": p(ack_sig), "value": False}]
    if not is_pick and has_fixture:
        s60_then.append({"call": f"{fixture_dev}.A"})
    step60: dict[str, Any] = {
        "step": base_step + 60,
        "name": "60 撤出确认与恢复" if is_pick else ("60 撤出复核与授权锁紧" if has_fixture else "60 撤出复核与许可复位"),
        "requirement": (
            f"必须同时确认 H2S_Zone_Clear=1、H2S_Op_Done=1 且 {req_sig}=0 后，才允许复位 {ack_sig}=0"
            + ("并驱动定位治具夹紧物料" if (not is_pick and has_fixture) else "")
        ),
        "wait": (
            f"{p('H2S_Zone_Clear')} AND {p('H2S_Op_Done')} AND NOT {p(req_sig)}"
            if paired
            else "TRUE"
        ),
        "then": s60_then,
        "next": base_step + 70,
        "timeout_ms": int(params["t_clear_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "动作超时"),
    }

    # Step 70: 握手清零 (LOCKED)
    step70_wait = f"NOT {p('H2S_Op_Done')}" if paired else "TRUE"
    if not is_pick and has_fixture:
        step70_wait = f"{step70_wait} AND {fixture_dev}.AtA" if paired else f"{fixture_dev}.AtA"
    step70: dict[str, Any] = {
        "step": base_step + 70,
        "name": "70 握手清零与归档",
        "requirement": post_note or ("确认 H2S_Op_Done=0，本次取料交互归档，返回 Step 00" if is_pick else "确认 H2S_Op_Done=0，启动工位后续加工或出料流转"),
        "wait": step70_wait,
        "next": exit_step,
        "timeout_ms": int(params["t_reset_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "状态不一致"),
    }

    fault999: dict[str, Any] = {
        "step": 999,
        "name": "安全故障与复位",
        "requirement": "全单元安全中止，人工复核后复位回待命 Step 00",
        "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
    }

    guards: list[dict[str, Any]] = []
    if dual_sensor:
        guards.append(
            {
                "if": f"{present_dev}.Active AND {empty_dev}.Active",
                "alarm": {"component": comp_sensor, "problem": "传感器互斥异常"},
            }
        )

    steps = [step00, step10, step20, step30, step40, step50, step60, step70]
    if include_fault_step:
        steps.append(fault999)
    locked = [base_step + n for n in (20, 30, 50, 60, 70)]
    return steps, guards, locked


def _build_hand_subflow_steps(
    *,
    kind: str,  # "pick" | "place"
    base_step: int,
    target_station: str,
    target_st_num: int,
    profile: dict[str, Any],
    params: dict[str, Any],
    hooks: dict[str, dict[str, Any]],
    comp_hand: str,
    gripper_dev: str = "Gripper",
    gripper_driver: str = "actuator_2pos",
) -> tuple[list[dict[str, Any]], list[int]]:
    is_pick = kind == "pick"
    controller = str(profile.get("controller") or "plc_direct")
    end_effector = str(profile.get("end_effector") or "gripper")
    force_guard = bool(profile.get("force_guard"))
    retry_limit = int(params.get("retry_limit") or 0) if is_pick else 0

    pre_hook = hooks.get("on_pre_pick" if is_pick else "on_pre_place") or {}
    fail_hook = hooks.get("on_grip_fail" if is_pick else "on_release_fail") or {}
    post_hook = hooks.get("on_post_pick" if is_pick else "on_post_place") or {}
    extra_pre = str(pre_hook.get("extra_wait") or "").strip()
    reaction = str(fail_hook.get("alarm_reaction") or "abort")
    post_note = str(post_hook.get("note") or "").strip()

    def p(name: str) -> str:
        return f"Port.{name.replace('H2S_', f'H2S_{target_station}_').replace('S2H_', f'S2H_{target_station}_')}"

    req_port = p("H2S_Req_Pick" if is_pick else "H2S_Req_Place")
    ack_port = p("S2H_Ack_Pick" if is_pick else "S2H_Ack_Place")
    zone_port = p("H2S_Zone_Clear")
    done_port = p("H2S_Op_Done")
    ready_port = p("S2H_Ready")
    present_port = p("S2H_Part_Present")
    empty_port = p("S2H_Part_Empty")

    # Step +00: 待机/带料自检
    s0_do: list[dict[str, Any]] = [{"set": zone_port, "value": True}]
    if retry_limit > 0:
        s0_do.append({"set": "PickRetry", "value": 0})
    s0_wait_base = (
        f"NOT Hand_Loaded AND {ready_port} AND {present_port}"
        if is_pick
        else f"Hand_Loaded AND {ready_port} AND {empty_port}"
    )
    step00: dict[str, Any] = {
        "step": base_step + 0,
        "name": f"{target_station} 取料 00 待机自检" if is_pick else f"{target_station} 放料 00 带料自检",
        "requirement": "确认加载状态、干涉区净空，且工位就绪及物料判据成立",
        "do": s0_do,
        "wait": _clean_cond(s0_wait_base, extra_pre),
        "next": base_step + 10,
    }

    # Step +10: 发起请求与预接近
    s10_do: list[dict[str, Any]] = [{"set": req_port, "value": True}]
    if controller == "robot_job":
        s10_do.append({"call": "Robot.Pick" if is_pick else "Robot.Place", "args": [target_st_num]})
        s10_wait = "Robot.InPos OR Robot.Ready"
    else:
        s10_do.append({"call": "ServoZ.MoveAbs", "args": [80.0, 120.0]})
        s10_wait = "ServoZ.InPos"
    step10: dict[str, Any] = {
        "step": base_step + 10,
        "name": f"{target_station} {'取料' if is_pick else '放料'} 10 请求与预接近",
        "requirement": "置位请求信号并高速运动至预接近安全点",
        "do": s10_do,
        "wait": s10_wait,
        "next": base_step + 20,
        "timeout_ms": int(params["t_req_ms"]),
        "on_timeout": _alarm_entry(comp_hand, "动作超时"),
    }

    # Step +20: 许可应答 (LOCKED)
    step20: dict[str, Any] = {
        "step": base_step + 20,
        "name": f"{target_station} {'取料' if is_pick else '放料'} 20 许可应答",
        "requirement": "在预接近点等待工位许可应答 Ack=1",
        "wait": ack_port,
        "next": base_step + 30,
        "timeout_ms": int(params["t_ack_ms"]),
        "on_timeout": _alarm_entry(comp_hand, "动作超时"),
    }

    # Step +30: 占用空间与切入/落位 (LOCKED)
    s30_do: list[dict[str, Any]] = [{"set": zone_port, "value": False}]
    if controller == "robot_job":
        s30_wait = "Robot.InPos OR Robot.Busy OR Robot.Done"
    else:
        s30_do.append({"call": "ServoZ.MoveAbs", "args": [0.0, 30.0]})
        s30_wait = "ServoZ.InPos"
    if force_guard:
        s30_wait = f"{s30_wait} AND ForceOk.Active"
    step30: dict[str, Any] = {
        "step": base_step + 30,
        "name": f"{target_station} {'取料 30 占用与切入' if is_pick else '放料 30 占用与落位'}",
        "requirement": "复位 Zone_Clear=0 并低速直线插补切入目标位（带接触力防撞校验）" if force_guard else "复位 Zone_Clear=0 并低速直线插补切入目标位",
        "do": s30_do,
        "wait": s30_wait,
        "next": base_step + 40,
        "timeout_ms": int(params["t_enter_ms"]),
        "on_timeout": _alarm_entry(comp_hand, "动作超时"),
    }

    # Step +40: 抓取与闭环 / 释放与破真空
    s40_do: list[dict[str, Any]] = []
    grip_cmd_close, grip_cmd_open, grip_fb_close, grip_fb_open = (
        ("Work", "Home", "AtWork", "AtHome")
        if gripper_driver == "valve_1sol"
        else ("A", "B", "AtA", "AtB")
    )
    if is_pick:
        if end_effector == "vacuum":
            s40_do.append({"call": "VacValve.Work"})
            s40_wait = "VacValve.AtWork"
        else:
            s40_do.append({"call": f"{gripper_dev}.{grip_cmd_close}"})
            s40_wait = f"{gripper_dev}.{grip_fb_close}"
        s40_then = [{"set": "Hand_Loaded", "value": True}]
        s40_stable = int(params.get("stable_ms", 120))
        s40_timeout = (
            _alarm_entry(comp_hand, "动作超时", goto=base_step + 45)
            if retry_limit > 0
            else _alarm_entry(comp_hand, "动作超时", reaction=reaction)
        )
        step40: dict[str, Any] = {
            "step": base_step + 40,
            "name": f"{target_station} 取料 40 抓取与闭环",
            "requirement": f"闭合末端并维持稳定延时 {s40_stable} ms，置位 Hand_Loaded=1",
            "do": s40_do,
            "wait": s40_wait,
            "stable_ms": s40_stable,
            "then": s40_then,
            "next": base_step + 50,
            "timeout_ms": int(params["t_act_ms"]),
            "on_timeout": s40_timeout,
        }
    else:
        s40_do.append({"set": "Hand_Loaded", "value": False})
        if end_effector == "vacuum":
            s40_do.append({"call": "VacValve.Home"})
            s40_do.append({"call": "BlowValve.Work"})
            s40_wait = f"VacValve.AtHome AND NOT Hand_Loaded AND {present_port}"
            s40_stable = int(params.get("blow_ms", 80))
            s40_then = [{"call": "BlowValve.Home"}]
        else:
            s40_do.append({"call": f"{gripper_dev}.{grip_cmd_open}"})
            s40_wait = f"{gripper_dev}.{grip_fb_open} AND NOT Hand_Loaded AND {present_port}"
            s40_stable = 0
            s40_then = []
        step40 = {
            "step": base_step + 40,
            "name": f"{target_station} 放料 40 释放与破真空" if end_effector == "vacuum" else f"{target_station} 放料 40 释放确认",
            "requirement": f"张开/破真空（吹气 {s40_stable} ms），确认物料落入治具",
            "no_guard": True,
            "do": s40_do,
            "wait": s40_wait,
            **({"stable_ms": s40_stable} if s40_stable > 0 else {}),
            **({"then": s40_then} if s40_then else {}),
            "next": base_step + 50,
            "timeout_ms": int(params["t_act_ms"]),
            "on_timeout": _alarm_entry(comp_hand, "动作超时", reaction=reaction),
        }

    # Optional Step +45: retry branch on pick failure
    steps: list[dict[str, Any]] = [step00, step10, step20, step30, step40]
    if is_pick and retry_limit > 0:
        step45_do: list[dict[str, Any]] = [{"set": "PickRetry", "value": "PickRetry + 1"}]
        step45_do.append({"call": "VacValve.Home" if end_effector == "vacuum" else f"{gripper_dev}.{grip_cmd_open}"})
        steps.append(
            {
                "step": base_step + 45,
                "name": f"{target_station} 取料 45 失败重试判定",
                "requirement": f"重试计数+1，最多重试 {retry_limit} 次，超限报异常停机",
                "do": step45_do,
                "when": [
                    {
                        "if": f"PickRetry > {retry_limit}",
                        "alarm": {"component": comp_hand, "problem": "条件不满足"},
                    }
                ],
                "wait": "TRUE",
                "next": base_step + 40,
            }
        )

    # Step +50: 垂直脱出与安全退回 (LOCKED)
    s50_do: list[dict[str, Any]] = []
    if controller == "robot_job":
        s50_do.append({"call": "Robot.ToWait"})
        s50_pos = "Robot.Done OR Robot.InPos OR Robot.Ready"
    else:
        s50_do.append({"call": "ServoZ.MoveAbs", "args": [150.0, 45.0]})
        s50_pos = "ServoZ.InPos"
    s50_cond = (
        f"{s50_pos} AND Hand_Loaded AND NOT {present_port}"
        if is_pick
        else f"{s50_pos} AND NOT Hand_Loaded AND {present_port}"
    )
    steps.append(
        {
            "step": base_step + 50,
            "name": f"{target_station} {'取料 50 垂直脱出与离位核验' if is_pick else '放料 50 垂直脱出与防带回'}",
            "requirement": "保持 Zone_Clear=0 垂直退回安全高点，核验物料状态与工位信号翻转",
            "do": s50_do,
            "wait": s50_cond,
            "next": base_step + 60,
            "timeout_ms": int(params["t_exit_ms"]),
            "on_timeout": _alarm_entry(comp_hand, "状态不一致"),
        }
    )

    # Step +60: 撤出干涉区与完成通知 (LOCKED SAFETY SKELETON)
    steps.append(
        {
            "step": base_step + 60,
            "name": f"{target_station} {'取料' if is_pick else '放料'} 60 撤出干涉区与完成通知",
            "requirement": "退至干涉包络线外，置位 Zone_Clear=1、复位 Req=0、置位 Op_Done=1，等待 Ack=0",
            "do": [
                {"set": zone_port, "value": True},
                {"set": req_port, "value": False},
                {"set": done_port, "value": True},
            ],
            "wait": f"NOT {ack_port}",
            "next": base_step + 70,
            "timeout_ms": int(params["t_clear_ms"]),
            "on_timeout": _alarm_entry(comp_hand, "动作超时"),
        }
    )

    # Step +70: 握手清零 (LOCKED)
    steps.append(
        {
            "step": base_step + 70,
            "name": f"{target_station} {'取料' if is_pick else '放料'} 70 握手清零",
            "requirement": post_note or ("复位 Op_Done=0，携料进入下一流程（开启掉料监控）" if is_pick else "复位 Op_Done=0，结束本次放料任务"),
            "do": [{"set": done_port, "value": False}],
            "return": True,
        }
    )

    locked = [base_step + 20, base_step + 30, base_step + 50, base_step + 60, base_step + 70]
    return steps, locked


def _rebuild_hand_main_flow(hand_doc: dict[str, Any]) -> None:
    """Keep Hand main sequence (steps 0..99, 999) cleanly chained over declared flow subflows."""
    seqs = dict(hand_doc.get("sequences") or {})
    other_steps = [
        s
        for s in (hand_doc.get("steps") or [])
        if isinstance(s, dict) and s.get("step", 0) >= 100 and s.get("step", 0) != 999
    ]
    ports = dict(hand_doc.get("ports") or {})
    init_do: list[dict[str, Any]] = [{"set": "Hand_Loaded", "value": False}]
    for pname, pspec in sorted(ports.items()):
        if isinstance(pspec, dict) and pspec.get("direction") == "out":
            init_do.append({"set": f"Port.{pname}", "value": "Zone_Clear" in pname})

    seq_names = list(seqs.keys())
    other_step_nos = {int(s["step"]) for s in other_steps if "step" in s}
    main_steps: list[dict[str, Any]] = []
    if seq_names:
        caller_nos: list[int] = []
        prefer_step = 10
        for idx in range(len(seq_names)):
            cand = (idx + 1) * 10
            if cand < 100 and cand not in other_step_nos:
                caller_nos.append(cand)
            else:
                # Allocate non-colliding main caller steps when many subflows exist
                c = 1
                while c in other_step_nos or c == 999 or c in caller_nos:
                    c += 1
                caller_nos.append(c)
        main_steps.append(
            {
                "step": 0,
                "name": "待机与调度分发",
                "requirement": "初始化所有 H2S 干涉区净空=1 与握手清零，等待启动执行取放子流程",
                "do": init_do,
                "wait": "Host.Start",
                "next": caller_nos[0],
            }
        )
        for idx, seq_name in enumerate(seq_names):
            step_no = caller_nos[idx]
            next_no = caller_nos[idx + 1] if idx + 1 < len(seq_names) else 0
            main_steps.append(
                {
                    "step": step_no,
                    "name": f"执行 {seq_name}",
                    "requirement": f"调用标准子流程 {seq_name}",
                    "call": seq_name,
                    "next": next_no,
                }
            )
    else:
        main_steps.append(
            {
                "step": 0,
                "name": "待机与归零",
                "requirement": "执行器待机位",
                "do": init_do,
                "wait": "Host.Start",
                "next": 0,
            }
        )
    main_steps.append(
        {
            "step": 999,
            "name": "安全故障与复位",
            "requirement": "全单元安全中止，人工复核后复位回待命 Step 00",
            "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
        }
    )
    hand_doc["steps"] = sorted([*main_steps, *other_steps], key=lambda item: int(item["step"]))


def _remove_hand_subflow(hand_doc: dict[str, Any], flow_node: dict[str, Any]) -> None:
    seq_name = str(flow_node.get("sequence") or "")
    s_lo, s_hi = flow_node.get("step_range") or [0, 0]
    seqs = dict(hand_doc.get("sequences") or {})
    if seq_name in seqs:
        seqs.pop(seq_name)
    hand_doc["sequences"] = seqs
    hand_doc["steps"] = [
        s
        for s in (hand_doc.get("steps") or [])
        if not (s_lo <= int(s.get("step", -1)) <= s_hi and int(s.get("step", -1)) >= 100 and int(s.get("step", -1)) != 999)
    ]


class _PickPlaceTemplateBase:
    """Shared implementation for Core Standard Pick and Standard Place flow-node templates."""

    def __init__(self, kind: str) -> None:
        self.kind = kind  # "pick" | "place"
        is_pick = kind == "pick"
        self.id = "std.pick_pair" if is_pick else "std.place_pair"
        self.version = 1
        self.name = "标准取料流程（H2S / S2H）" if is_pick else "标准放料流程（H2S / S2H）"
        self.short_badge = "STD-PICK v1" if is_pick else "STD-PLACE v1"
        self.category = "物料搬运与防撞握手"
        self.catalog_visible = False
        self.is_custom = False
        self.description = (
            "内置 00~70 步执行器(H2S)与工位(S2H)双向互锁握手、干涉区占用/撤出防撞校验与携料掉料守卫。"
            if is_pick
            else "内置 00~70 步带料自检、干涉区落位防撞、破真空吹气、防带回核验与撤出后授权锁紧逻辑。"
        )
        self.roles = ("pair", "attach_hand", "attach_existing", "station_only")
        self.capabilities = PICK_PLACE_CAPABILITIES
        self.params = PICK_PARAMS if is_pick else PLACE_PARAMS
        self.hooks = PICK_HOOKS if is_pick else PLACE_HOOKS
        self.match_rules = NameMatchRule(
            keywords=(
                ("取料", "抓取", "上料取", "pick", "吸料", "供料取", "取工具", "拿取工具", "取用工具", "抓工具", "工具取")
                if is_pick
                else ("放料", "落料", "下料放", "place", "装料", "入位放", "放回工具", "还工具", "放工具", "工具放回", "工具休息", "休息工位", "休息位", "刀库")
            ),
            weight=1.0,
            regex=(
                r"(?:取|抓|吸|拿)(?:料|工具)(?:位|站|单元|工位)?"
                if is_pick
                else r"(?:(?:放|落|还)(?:料|回?工具)|工具休息|休息工?位)(?:位|站|单元|工位)?"
            ),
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
        if any(k in low for k in ("真空", "吸盘", "吸取", "vacuum")):
            profile["end_effector"] = "vacuum"
        if any(k in low for k in ("机器人", "机械臂", "机器臂", "机械手", "kuka", "abb", "fanuc", "robot")):
            profile["controller"] = "robot_job"
        if any(k in low for k in ("无治具", "纯停放", "自由放置")):
            profile["has_fixture"] = False
        elif any(k in low for k in ("旋转气缸", "保护气缸", "保护", "治具", "夹紧", "定位缸", "定位", "fixture")):
            profile["has_fixture"] = True
        if any(k in low for k in ("双传感", "有无检测", "互斥")):
            profile["part_sensor"] = "dual"
        if any(k in low for k in ("力控", "扭矩", "防顶撞", "接触力", "force")):
            profile["force_guard"] = True
        return profile

    def to_schema_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "short_badge": self.short_badge,
            "category": self.category,
            "description": self.description,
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
        st_steps, _, locked = _build_station_side_steps(
            kind=self.kind,
            st_id="ST01",
            paired=mode != "station_only",
            profile=eff_profile,
            params=eff_params,
            hooks=self.default_hooks(),
            comp_sensor="工位物料检测",
            comp_fixture="定位治具" if eff_profile["has_fixture"] else None,
        )
        # Count pruned physical IO signals precisely
        station_io_count = 2 if eff_profile["part_sensor"] == "dual" else 1
        if eff_profile["has_fixture"]:
            station_io_count += 4
        hand_io_count = 0
        if mode != "station_only":
            if eff_profile["controller"] == "plc_direct":
                hand_io_count += 6  # ServoZ 3 I + 3 Q
            hand_io_count += 4 if eff_profile["end_effector"] == "gripper" else 6  # Vacuum: VacValve + BlowValve
            if eff_profile["force_guard"]:
                hand_io_count += 1
        return {
            "template_id": self.id,
            "template_name": self.name,
            "short_badge": self.short_badge,
            "version": self.version,
            "name": name or ("取料工位" if self.kind == "pick" else "放料工位"),
            "mode": mode,
            "profile": eff_profile,
            "params": eff_params,
            "locked_steps": locked,
            "station_io_count": station_io_count,
            "hand_io_count": hand_io_count,
            "handshake_ports": 7 if mode != "station_only" else 0,
            "steps": [
                {
                    "step": s["step"],
                    "name": s["name"],
                    "requirement": s.get("requirement", ""),
                    "locked": s["step"] in locked,
                    "timeout_ms": s.get("timeout_ms"),
                }
                for s in st_steps
                if s["step"] != 999
            ],
        }

    def _collect_dev_ids(self, station_docs: dict[str, Any]) -> set[str]:
        used: set[str] = set()
        for doc in station_docs.values():
            if not isinstance(doc, dict):
                continue
            for d in (doc.get("devices") or {}).values():
                if isinstance(d, dict) and d.get("device_id"):
                    used.add(str(d["device_id"]))
            for inst in doc.get("instances") or []:
                if isinstance(inst, dict):
                    for d in (inst.get("devices") or {}).values():
                        if isinstance(d, dict) and d.get("device_id"):
                            used.add(str(d["device_id"]))
        return used

    def _alloc_dev_id(self, used_dev_ids: set[str], st_id: str, prefix: str) -> str:
        idx = 1
        while True:
            cand = f"{st_id}-{prefix}{idx:02d}"
            if cand not in used_dev_ids:
                used_dev_ids.add(cand)
                return cand
            idx += 1

    def _detect_station_present_dev(self, station_doc: dict[str, Any]) -> str:
        devices = station_doc.get("devices") or {}
        if "PartPresent" in devices and isinstance(devices["PartPresent"], dict):
            return "PartPresent"
        if (
            "ToolPresent" in devices
            and isinstance(devices["ToolPresent"], dict)
            and devices["ToolPresent"].get("driver") == "digital_sensor"
        ):
            return "ToolPresent"
        return ""

    def _detect_hand_gripper(self, hand_doc: dict[str, Any], end_effector: str) -> tuple[str, str]:
        if end_effector == "vacuum":
            return "", ""
        devices = hand_doc.get("devices") or {}
        for key in ("Gripper", "ClampValve"):
            spec = devices.get(key)
            if isinstance(spec, dict) and spec.get("driver") in ("actuator_2pos", "valve_1sol"):
                return key, str(spec["driver"])
        return "", ""

    def _provision_station_devices_into(
        self,
        *,
        cell: dict[str, Any],
        station_doc: dict[str, Any],
        st_id: str,
        st_num: int,
        multi_station: bool,
        profile: dict[str, Any],
        used_dev_ids: set[str] | None = None,
    ) -> tuple[str, str, str | None]:
        instances = list(station_doc.get("instances") or [])
        multi_instance = len(instances) > 0
        devices = dict(station_doc.get("devices") or {})
        used_sigs = set((cell.get("signals") or {}).keys())
        dev_ids = used_dev_ids if used_dev_ids is not None else set()

        present_dev = self._detect_station_present_dev(station_doc) or "PartPresent"
        if present_dev in devices:
            comp_sensor = str(devices[present_dev].get("component") or f"{st_id}_物料检测")
        else:
            comp_sensor = _ensure_component(cell, f"{st_id}_物料检测", st_num, multi_instance=multi_instance)
            if multi_instance:
                devices[present_dev] = {
                    "driver": "digital_sensor",
                    "label": "物料到位检测",
                    "component": comp_sensor,
                }
                for inst in instances:
                    iid = str(inst["id"])
                    inum = int(inst["number"])
                    part_in = _safe_ident(f"{iid}_PartPresent_In", iid, used_sigs)
                    _ensure_signal(cell, part_in, dir_="I", st_num=inum, component=comp_sensor, label=f"{iid} 物料到位传感", owner_station=None)
                    inst.setdefault("io", {})[present_dev] = {"i_bRaw": part_in}
                    inst.setdefault("devices", {})[present_dev] = {
                        "device_id": self._alloc_dev_id(dev_ids, iid, "BG"),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_sensor,
                    }
            else:
                part_in = _safe_ident(f"{st_id}_PartPresent_In", st_id, used_sigs)
                _ensure_signal(cell, part_in, dir_="I", st_num=st_num, component=comp_sensor, label=f"{st_id} 物料到位传感", owner_station=None)
                devices[present_dev] = {
                    "driver": "digital_sensor",
                    "label": "物料到位检测",
                    "component": comp_sensor,
                    "io": {"i_bRaw": part_in},
                }

        if profile.get("part_sensor") == "dual" and "PartEmpty" not in devices:
            comp_empty = _ensure_component(cell, f"{st_id}_空位检测", st_num, multi_instance=multi_instance)
            if multi_instance:
                devices["PartEmpty"] = {
                    "driver": "digital_sensor",
                    "label": "空位到位检测",
                    "component": comp_empty,
                }
                for inst in instances:
                    iid = str(inst["id"])
                    inum = int(inst["number"])
                    empty_in = _safe_ident(f"{iid}_PartEmpty_In", iid, used_sigs)
                    _ensure_signal(cell, empty_in, dir_="I", st_num=inum, component=comp_empty, label=f"{iid} 工位空位传感", owner_station=None)
                    inst.setdefault("io", {})["PartEmpty"] = {"i_bRaw": empty_in}
                    inst.setdefault("devices", {})["PartEmpty"] = {
                        "device_id": self._alloc_dev_id(dev_ids, iid, "PE"),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_empty,
                    }
            else:
                empty_in = _safe_ident(f"{st_id}_PartEmpty_In", st_id, used_sigs)
                _ensure_signal(cell, empty_in, dir_="I", st_num=st_num, component=comp_empty, label=f"{st_id} 工位空位传感", owner_station=None)
                devices["PartEmpty"] = {
                    "driver": "digital_sensor",
                    "label": "空位到位检测",
                    "component": comp_empty,
                    "io": {"i_bRaw": empty_in},
                }

        comp_fixture: str | None = None
        if profile.get("has_fixture"):
            if "Fixture" in devices and isinstance(devices["Fixture"], dict):
                comp_fixture = str(devices["Fixture"].get("component") or f"{st_id}_定位治具")
            else:
                comp_fixture = _ensure_component(cell, f"{st_id}_定位治具", st_num, multi_instance=multi_instance)
                if multi_instance:
                    devices["Fixture"] = {
                        "driver": "actuator_2pos",
                        "label": "定位夹紧/保护治具",
                        "component": comp_fixture,
                    }
                    for inst in instances:
                        iid = str(inst["id"])
                        inum = int(inst["number"])
                        owner_inst = iid if (multi_station or len(instances) > 1) else None
                        fix_ata = _safe_ident(f"{iid}_Fix_AtA", iid, used_sigs)
                        fix_atb = _safe_ident(f"{iid}_Fix_AtB", iid, used_sigs)
                        fix_qa = _safe_ident(f"{iid}_Fix_CmdA", iid, used_sigs)
                        fix_qb = _safe_ident(f"{iid}_Fix_CmdB", iid, used_sigs)
                        _ensure_signal(cell, fix_ata, dir_="I", st_num=inum, component=comp_fixture, label=f"{iid} 治具夹紧到位", owner_station=None)
                        _ensure_signal(cell, fix_atb, dir_="I", st_num=inum, component=comp_fixture, label=f"{iid} 治具解锁到位", owner_station=None)
                        _ensure_signal(cell, fix_qa, dir_="Q", st_num=inum, component=comp_fixture, label=f"{iid} 治具夹紧电磁阀", owner_station=owner_inst)
                        _ensure_signal(cell, fix_qb, dir_="Q", st_num=inum, component=comp_fixture, label=f"{iid} 治具解锁电磁阀", owner_station=owner_inst)
                        inst.setdefault("io", {})["Fixture"] = {
                            "i_bAtA": fix_ata,
                            "i_bAtB": fix_atb,
                            "o_qA": fix_qa,
                            "o_qB": fix_qb,
                        }
                        inst.setdefault("devices", {})["Fixture"] = {
                            "device_id": self._alloc_dev_id(dev_ids, iid, "FX"),
                            "location": str(inst.get("location") or inst.get("name") or iid),
                            "component": comp_fixture,
                        }
                else:
                    owner = st_id if multi_station else None
                    fix_ata = _safe_ident(f"{st_id}_Fix_AtA", st_id, used_sigs)
                    fix_atb = _safe_ident(f"{st_id}_Fix_AtB", st_id, used_sigs)
                    fix_qa = _safe_ident(f"{st_id}_Fix_CmdA", st_id, used_sigs)
                    fix_qb = _safe_ident(f"{st_id}_Fix_CmdB", st_id, used_sigs)
                    _ensure_signal(cell, fix_ata, dir_="I", st_num=st_num, component=comp_fixture, label=f"{st_id} 治具夹紧到位", owner_station=None)
                    _ensure_signal(cell, fix_atb, dir_="I", st_num=st_num, component=comp_fixture, label=f"{st_id} 治具解锁到位", owner_station=None)
                    _ensure_signal(cell, fix_qa, dir_="Q", st_num=st_num, component=comp_fixture, label=f"{st_id} 治具夹紧电磁阀", owner_station=owner)
                    _ensure_signal(cell, fix_qb, dir_="Q", st_num=st_num, component=comp_fixture, label=f"{st_id} 治具解锁电磁阀", owner_station=owner)
                    devices["Fixture"] = {
                        "driver": "actuator_2pos",
                        "label": "定位夹紧/保护治具",
                        "component": comp_fixture,
                        "io": {"i_bAtA": fix_ata, "i_bAtB": fix_atb, "o_qA": fix_qa, "o_qB": fix_qb},
                    }

        station_doc["devices"] = devices
        return present_dev, comp_sensor, comp_fixture

    def _provision_station_devices(
        self,
        *,
        cell: dict[str, Any],
        st_id: str,
        st_num: int,
        multi_station: bool,
        profile: dict[str, Any],
    ) -> tuple[dict[str, Any], str, str | None]:
        temp_doc: dict[str, Any] = {"station": st_id, "number": st_num, "devices": {}}
        _present, comp_sensor, comp_fixture = self._provision_station_devices_into(
            cell=cell,
            station_doc=temp_doc,
            st_id=st_id,
            st_num=st_num,
            multi_station=multi_station,
            profile=profile,
        )
        return temp_doc["devices"], comp_sensor, comp_fixture

    def _provision_hand_devices(
        self,
        *,
        cell: dict[str, Any],
        hand_doc: dict[str, Any],
        hand_id: str,
        hand_num: int,
        multi_station: bool,
        profile: dict[str, Any],
        used_dev_ids: set[str] | None = None,
    ) -> tuple[str, str, str]:
        instances = list(hand_doc.get("instances") or [])
        multi_instance = len(instances) > 0
        eff_inst_id = str(instances[0]["id"]) if multi_instance else hand_id
        eff_inst_num = int(instances[0]["number"]) if multi_instance else hand_num
        owner = eff_inst_id if (multi_station or multi_instance) else None
        devices = dict(hand_doc.get("devices") or {})
        used_sigs = set((cell.get("signals") or {}).keys())
        dev_ids = used_dev_ids if used_dev_ids is not None else set()
        comp_hand = _ensure_component(cell, f"{hand_id}_末端执行", eff_inst_num, multi_instance=multi_instance)

        def _attach_dev_per_inst(
            dev_key: str,
            drv: str,
            label: str,
            build_io: Any,
            dev_prefix: str,
        ) -> None:
            if multi_instance:
                devices[dev_key] = {"driver": drv, "label": label, "component": comp_hand}
                for inst in instances:
                    iid = str(inst["id"])
                    inum = int(inst["number"])
                    inst_owner = iid if (multi_station or len(instances) > 1) else None
                    inst.setdefault("io", {})[dev_key] = build_io(iid, inum, inst_owner)
                    inst.setdefault("devices", {})[dev_key] = {
                        "device_id": self._alloc_dev_id(dev_ids, iid, dev_prefix),
                        "location": str(inst.get("location") or inst.get("name") or iid),
                        "component": comp_hand,
                    }
            else:
                devices[dev_key] = {
                    "driver": drv,
                    "label": label,
                    "component": comp_hand,
                    "io": build_io(eff_inst_id, eff_inst_num, owner),
                }

        if profile.get("controller") == "robot_job":
            if "Robot" not in devices:
                if multi_instance:
                    devices["Robot"] = {
                        "driver": "robot_job",
                        "label": "搬运机器人",
                        "component": comp_hand,
                    }
                    for inst in instances:
                        iid = str(inst["id"])
                        inst.setdefault("io", {})["Robot"] = {
                            "i_Sts": f"@DB_{iid}_Robot.Sts",
                            "o_Cmd": f"@DB_{iid}_Robot.Cmd",
                        }
                        inst.setdefault("devices", {})["Robot"] = {
                            "device_id": self._alloc_dev_id(dev_ids, iid, "RB"),
                            "location": str(inst.get("location") or inst.get("name") or iid),
                            "component": comp_hand,
                        }
                else:
                    devices["Robot"] = {
                        "driver": "robot_job",
                        "label": "搬运机器人",
                        "component": comp_hand,
                        "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"},
                    }
        else:
            if "ServoZ" not in devices:
                def _servo_io(iid: str, inum: int, inst_owner: str | None) -> dict[str, str]:
                    s_ready = _safe_ident(f"{iid}_Servo_Ready", iid, used_sigs)
                    s_homed = _safe_ident(f"{iid}_Servo_Homed", iid, used_sigs)
                    s_inpos = _safe_ident(f"{iid}_Servo_InPos", iid, used_sigs)
                    s_en = _safe_ident(f"{iid}_Servo_Enable", iid, used_sigs)
                    s_home = _safe_ident(f"{iid}_Servo_Home", iid, used_sigs)
                    s_abs = _safe_ident(f"{iid}_Servo_MoveAbs", iid, used_sigs)
                    _ensure_signal(cell, s_ready, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 伺服就绪", owner_station=None)
                    _ensure_signal(cell, s_homed, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 伺服回原完成", owner_station=None)
                    _ensure_signal(cell, s_inpos, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 伺服定位到位", owner_station=None)
                    _ensure_signal(cell, s_en, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 伺服使能", owner_station=inst_owner)
                    _ensure_signal(cell, s_home, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 伺服回原", owner_station=inst_owner)
                    _ensure_signal(cell, s_abs, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 伺服定位启动", owner_station=inst_owner)
                    return {
                        "i_bHwReady": s_ready,
                        "i_bHwHomed": s_homed,
                        "i_bHwInPos": s_inpos,
                        "o_qEnable": s_en,
                        "o_qHome": s_home,
                        "o_qMoveAbs": s_abs,
                    }

                _attach_dev_per_inst("ServoZ", "servo_axis", "移栽伺服轴", _servo_io, "AX")

        gripper_dev, gripper_driver = self._detect_hand_gripper(hand_doc, str(profile.get("end_effector") or "gripper"))
        if profile.get("end_effector") == "vacuum":
            gripper_dev, gripper_driver = "VacValve", "valve_1sol"
            if "VacValve" not in devices:
                def _vac_io(iid: str, inum: int, inst_owner: str | None) -> dict[str, str]:
                    v_w = _safe_ident(f"{iid}_Vac_WorkPos", iid, used_sigs)
                    v_h = _safe_ident(f"{iid}_Vac_HomePos", iid, used_sigs)
                    v_q = _safe_ident(f"{iid}_Vac_Out", iid, used_sigs)
                    _ensure_signal(cell, v_w, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 负压真空到位", owner_station=None)
                    _ensure_signal(cell, v_h, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 真空释放位", owner_station=None)
                    _ensure_signal(cell, v_q, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 真空吸盘电磁阀", owner_station=inst_owner)
                    return {"i_bAtWork": v_w, "i_bAtHome": v_h, "o_qWork": v_q}

                _attach_dev_per_inst("VacValve", "valve_1sol", "真空吸盘阀", _vac_io, "VC")
            if "BlowValve" not in devices:
                def _blow_io(iid: str, inum: int, inst_owner: str | None) -> dict[str, str]:
                    b_w = _safe_ident(f"{iid}_Blow_WorkPos", iid, used_sigs)
                    b_h = _safe_ident(f"{iid}_Blow_HomePos", iid, used_sigs)
                    b_q = _safe_ident(f"{iid}_Blow_Out", iid, used_sigs)
                    _ensure_signal(cell, b_w, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 破真空吹气反馈", owner_station=None)
                    _ensure_signal(cell, b_h, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 吹气关断反馈", owner_station=None)
                    _ensure_signal(cell, b_q, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 正压破真空吹气阀", owner_station=inst_owner)
                    return {"i_bAtWork": b_w, "i_bAtHome": b_h, "o_qWork": b_q}

                _attach_dev_per_inst("BlowValve", "valve_1sol", "破真空吹气阀", _blow_io, "BL")
        elif not gripper_dev:
            gripper_dev, gripper_driver = "Gripper", "actuator_2pos"
            def _grip_io(iid: str, inum: int, inst_owner: str | None) -> dict[str, str]:
                g_a = _safe_ident(f"{iid}_Grip_AtA", iid, used_sigs)
                g_b = _safe_ident(f"{iid}_Grip_AtB", iid, used_sigs)
                g_qa = _safe_ident(f"{iid}_Grip_CmdA", iid, used_sigs)
                g_qb = _safe_ident(f"{iid}_Grip_CmdB", iid, used_sigs)
                _ensure_signal(cell, g_a, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 夹爪闭合到位", owner_station=None)
                _ensure_signal(cell, g_b, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 夹爪张开到位", owner_station=None)
                _ensure_signal(cell, g_qa, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 夹爪闭合阀", owner_station=inst_owner)
                _ensure_signal(cell, g_qb, dir_="Q", st_num=inum, component=comp_hand, label=f"{iid} 夹爪张开阀", owner_station=inst_owner)
                return {"i_bAtA": g_a, "i_bAtB": g_b, "o_qA": g_qa, "o_qB": g_qb}

            _attach_dev_per_inst("Gripper", "actuator_2pos", "末端气动夹爪", _grip_io, "GR")

        if profile.get("force_guard") and "ForceOk" not in devices:
            def _force_io(iid: str, inum: int, _inst_owner: str | None) -> dict[str, str]:
                f_in = _safe_ident(f"{iid}_ForceOk_In", iid, used_sigs)
                _ensure_signal(cell, f_in, dir_="I", st_num=inum, component=comp_hand, label=f"{iid} 接触力安全窗口", owner_station=None)
                return {"i_bRaw": f_in}

            _attach_dev_per_inst("ForceOk", "digital_sensor", "接触力防撞检测", _force_io, "FC")

        hand_doc["devices"] = devices
        return comp_hand, gripper_dev, gripper_driver

    def _wire_pair_links(
        self,
        *,
        cell: dict[str, Any],
        hand_doc: dict[str, Any],
        station_doc: dict[str, Any],
        hand_instance_id: str | None = None,
        target_instance_id: str | None = None,
    ) -> None:
        is_pick = self.kind == "pick"
        st_id = target_instance_id or str(station_doc["station"])
        hand_id = hand_instance_id or str(hand_doc["station"])
        req_base = "H2S_Req_Pick" if is_pick else "H2S_Req_Place"
        ack_base = "S2H_Ack_Pick" if is_pick else "S2H_Ack_Place"
        req_hand = f"H2S_{st_id}_{'Req_Pick' if is_pick else 'Req_Place'}"
        ack_hand = f"S2H_{st_id}_{'Ack_Pick' if is_pick else 'Ack_Place'}"
        rel_name = f"H2S_{st_id}_{'Pick' if is_pick else 'Place'}"
        shared_rel = f"H2S_{st_id}_Status"

        st_ports = station_doc.setdefault("ports", {})
        st_ports["H2S_Zone_Clear"] = {"direction": "in", "type": "Bool", "category": "interlock", "label": "干涉区安全净空"}
        st_ports[req_base] = {"direction": "in", "type": "Bool", "category": "command", "label": "请求取料" if is_pick else "请求放料"}
        st_ports["H2S_Op_Done"] = {"direction": "in", "type": "Bool", "category": "command", "label": "操作完成通知"}
        st_ports["S2H_Ready"] = {"direction": "out", "type": "Bool", "category": "feedback", "label": "工位就绪"}
        st_ports["S2H_Part_Present"] = {"direction": "out", "type": "Bool", "category": "feedback", "label": "物料到位信号"}
        st_ports["S2H_Part_Empty"] = {"direction": "out", "type": "Bool", "category": "feedback", "label": "工位空位信号"}
        st_ports[ack_base] = {"direction": "out", "type": "Bool", "category": "feedback", "label": "许可取料应答" if is_pick else "许可放料应答"}

        h_ports = hand_doc.setdefault("ports", {})
        h_ports[f"H2S_{st_id}_Zone_Clear"] = {"direction": "out", "type": "Bool", "category": "interlock", "label": f"{st_id} 干涉区净空"}
        h_ports[req_hand] = {"direction": "out", "type": "Bool", "category": "command", "label": f"{st_id} 请求{'取料' if is_pick else '放料'}"}
        h_ports[f"H2S_{st_id}_Op_Done"] = {"direction": "out", "type": "Bool", "category": "command", "label": f"{st_id} 完成通知"}
        h_ports[f"S2H_{st_id}_Ready"] = {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{st_id} 就绪"}
        h_ports[f"S2H_{st_id}_Part_Present"] = {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{st_id} 有料"}
        h_ports[f"S2H_{st_id}_Part_Empty"] = {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{st_id} 空位"}
        h_ports[ack_hand] = {"direction": "in", "type": "Bool", "category": "feedback", "label": f"{st_id} 许可应答"}

        links = cell.setdefault("links", {})
        _upsert_link(links, f"L_{st_id}_H2S_Zone", source=f"{hand_id}.H2S_{st_id}_Zone_Clear", target=f"{st_id}.H2S_Zone_Clear", relation=shared_rel, role="interlock")
        req_link_id = _upsert_link(links, f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Req", source=f"{hand_id}.{req_hand}", target=f"{st_id}.{req_base}", relation=rel_name, role="request")
        _upsert_link(links, f"L_{st_id}_H2S_Done", source=f"{hand_id}.H2S_{st_id}_Op_Done", target=f"{st_id}.H2S_Op_Done", relation=shared_rel, role="request")
        _upsert_link(links, f"L_{st_id}_S2H_Ready", source=f"{st_id}.S2H_Ready", target=f"{hand_id}.S2H_{st_id}_Ready", relation=shared_rel, role="data")
        _upsert_link(links, f"L_{st_id}_S2H_Present", source=f"{st_id}.S2H_Part_Present", target=f"{hand_id}.S2H_{st_id}_Part_Present", relation=shared_rel, role="data")
        _upsert_link(links, f"L_{st_id}_S2H_Empty", source=f"{st_id}.S2H_Part_Empty", target=f"{hand_id}.S2H_{st_id}_Part_Empty", relation=shared_rel, role="data")
        ack_link_id = _upsert_link(links, f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Ack", source=f"{st_id}.{ack_base}", target=f"{hand_id}.{ack_hand}", relation=rel_name, role="ack")

        cell.setdefault("handshakes", {})[f"HS_{st_id}_{'Pick' if is_pick else 'Place'}"] = {
            "relation": rel_name,
            "request": req_link_id,
            "ack": ack_link_id,
        }

    def _drop_guard_expr(self, profile: dict[str, Any], gripper_dev: str, gripper_driver: str) -> str:
        if profile.get("end_effector") == "vacuum":
            return "Hand_Loaded AND NOT VacValve.AtWork"
        if gripper_driver == "valve_1sol":
            return f"Hand_Loaded AND NOT {gripper_dev}.AtWork"
        return f"Hand_Loaded AND {gripper_dev}.AtB"

    @staticmethod
    def _is_pure_template_hand(hand_doc: dict[str, Any]) -> bool:
        steps = hand_doc.get("steps") or []
        if not steps:
            return True
        s0 = next((s for s in steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
        return bool(s0 and str(s0.get("name") or "") in {"待机与调度分发", "待机与归零"})

    @staticmethod
    def _merge_step_do(step_doc: dict[str, Any], additions: list[dict[str, Any]]) -> None:
        cur = list(step_doc.get("do") or [])
        for stmt in additions:
            if stmt not in cur:
                cur.append(stmt)
        if cur:
            step_doc["do"] = cur

    @staticmethod
    def _merge_step_when(step_doc: dict[str, Any], additions: list[dict[str, Any]]) -> None:
        cur = list(step_doc.get("when") or [])
        for h in additions:
            if h not in cur:
                cur.append(h)
        if cur:
            step_doc["when"] = cur

    @staticmethod
    def _merge_guards(doc: dict[str, Any], additions: list[dict[str, Any]]) -> None:
        cur = list(doc.get("guards") or [])
        existing_ifs = {str(g.get("if") or "") for g in cur if isinstance(g, dict)}
        for g in additions:
            if isinstance(g, dict) and str(g.get("if") or "") not in existing_ifs:
                cur.append(g)
                existing_ifs.add(str(g.get("if") or ""))
        if cur:
            doc["guards"] = cur

    def _instantiate_attach_existing(
        self,
        out_files: dict[str, str],
        cell: dict[str, Any],
        *,
        name: str,
        station_id: str,
        hand_station: str,
        eff_profile: dict[str, Any],
        eff_params: dict[str, Any],
        eff_hooks: dict[str, dict[str, Any]],
        min_hand_seq_base: int = 100,
    ) -> dict[str, str]:
        ws = Workspace.from_files(out_files)
        target_sid = station_id.strip()
        if not target_sid or target_sid not in ws.station_files:
            raise SpecError(f"工站 {target_sid or '(未指定)'} 不存在", code="dangling_ref")
        st_path = ws.station_files[target_sid]
        st_doc = yaml.safe_load(out_files[st_path])
        if st_doc.get("role") == "process":
            raise SpecError("调度节点不支持挂载物理取放模板，请选择物理工位", code="invalid_request", station=target_sid)

        existing_nodes = list(st_doc.get("flow_nodes") or [])
        if any(isinstance(n, dict) and n.get("template") == self.id and not n.get("detached") for n in existing_nodes):
            raise SpecError(f"工位 {target_sid} 已挂载 {self.short_badge}，无需重复植入", code="invalid_request", station=target_sid)

        all_station_docs = {
            p: yaml.safe_load(out_files[p])
            for p in set(ws.station_files.values())
        }
        used_dev_ids = self._collect_dev_ids(all_station_docs)

        st_key = str(st_doc["station"])
        st_num = int(st_doc["number"])
        st_label = (name or "").strip() or str(st_doc.get("name") or target_sid)
        target_instances = [str(inst["id"]) for inst in (st_doc.get("instances") or [])] or [st_key]

        # Resolve paired hand / robot station
        resolved_hand_path = ""
        hand_doc: dict[str, Any] | None = None
        if hand_station == "none":
            resolved_hand_path = ""
        elif hand_station and hand_station in ws.station_files:
            cand_path = ws.station_files[hand_station]
            if cand_path != st_path:
                resolved_hand_path = cand_path
        elif not hand_station:
            for sid, st_spec in ws.stations.items():
                if ws.station_files[sid] == st_path or st_spec.role == "process":
                    continue
                if any(d.driver == "robot_job" for d in st_spec.devices.values()) or any(
                    fn.role == "hand" and not fn.detached for fn in getattr(st_spec, "flow_nodes", ())
                ):
                    resolved_hand_path = ws.station_files[sid]
                    break

        if resolved_hand_path:
            hand_doc = all_station_docs[resolved_hand_path]
        paired = hand_doc is not None

        if len(ws.stations) > 1:
            station_owners = {
                int(st_spec.number): sid for sid, st_spec in ws.stations.items()
            }
            _set_outputs_owner(cell, station_owners)

        present_dev, comp_sensor, comp_fixture = self._provision_station_devices_into(
            cell=cell,
            station_doc=st_doc,
            st_id=st_key,
            st_num=st_num,
            multi_station=len(ws.stations) > 1,
            profile=eff_profile,
            used_dev_ids=used_dev_ids,
        )

        st_base = _find_free_seq_base(st_doc)
        st_steps, st_guards, st_locked = _build_station_side_steps(
            kind=self.kind,
            st_id=st_key,
            paired=paired,
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comp_sensor=comp_sensor,
            comp_fixture=comp_fixture,
            base_step=st_base,
            include_fault_step=False,
            return_step=0,
            present_dev=present_dev,
        )

        is_pick = self.kind == "pick"
        req_base = "H2S_Req_Pick" if is_pick else "H2S_Req_Place"
        ack_base = "S2H_Ack_Pick" if is_pick else "S2H_Ack_Place"
        p_prefix = "Port." if paired else ""
        if not paired:
            st_vars = st_doc.setdefault("vars", {})
            for vname in ("H2S_Zone_Clear", req_base, "H2S_Op_Done", "S2H_Ready", "S2H_Part_Present", "S2H_Part_Empty", ack_base):
                st_vars.setdefault(vname, "Bool")

        existing_st_steps = list(st_doc.get("steps") or [])
        s0 = next((s for s in existing_st_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
        if s0 is None:
            s0 = {"step": 0, "name": "等待请求", "when": []}
            existing_st_steps.insert(0, s0)
        self._merge_step_do(s0, [{"set": f"{p_prefix}S2H_Ready", "value": True}])
        standalone_cond = ""
        if not paired:
            dual_sensor = eff_profile.get("part_sensor") == "dual"
            if is_pick:
                standalone_cond = (
                    f"Host.Start AND {present_dev}.Active AND NOT PartEmpty.Active"
                    if dual_sensor
                    else f"Host.Start AND {present_dev}.Active"
                )
            else:
                standalone_cond = (
                    f"Host.Start AND PartEmpty.Active AND NOT {present_dev}.Active"
                    if dual_sensor
                    else f"Host.Start AND NOT {present_dev}.Active"
                )
        self._merge_step_when(
            s0,
            [
                {
                    "if": f"{present_dev}.Active AND NOT {p_prefix}S2H_Part_Present",
                    "do": [
                        {"set": f"{p_prefix}S2H_Part_Present", "value": True},
                        {"set": f"{p_prefix}S2H_Part_Empty", "value": False},
                    ],
                },
                {
                    "if": f"NOT {present_dev}.Active AND {p_prefix}S2H_Part_Present",
                    "do": [
                        {"set": f"{p_prefix}S2H_Part_Present", "value": False},
                        {"set": f"{p_prefix}S2H_Part_Empty", "value": True},
                    ],
                },
                {"if": f"Port.{req_base}" if paired else standalone_cond, "goto": st_base},
            ],
        )

        s999 = next((s for s in existing_st_steps if isinstance(s, dict) and int(s.get("step", -1)) == 999), None)
        if s999 is not None:
            self._merge_step_do(s999, [{"set": f"{p_prefix}{ack_base}", "value": False}])

        st_doc["steps"] = sorted([*existing_st_steps, *st_steps], key=lambda item: int(item["step"]))
        self._merge_guards(st_doc, st_guards)

        st_node_id = f"fn_{self.kind}_{st_key}"
        hand_inst_id = ""
        hand_node_ids: list[str] = []

        if hand_doc is not None:
            hand_instances = list(hand_doc.get("instances") or [])
            hand_inst_id = str(hand_instances[0]["id"]) if hand_instances else str(hand_doc["station"])
            hand_key = str(hand_doc["station"])
            hand_num = int(hand_doc["number"])
            comp_hand, gripper_dev, gripper_driver = self._provision_hand_devices(
                cell=cell,
                hand_doc=hand_doc,
                hand_id=hand_key,
                hand_num=hand_num,
                multi_station=len(ws.stations) > 1,
                profile=eff_profile,
                used_dev_ids=used_dev_ids,
            )
            hand_vars = hand_doc.setdefault("vars", {})
            hand_vars.setdefault("Hand_Loaded", "Bool")
            hand_vars.setdefault("PickRetry", "Int")
            is_pure_hand = self._is_pure_template_hand(hand_doc)
            hand_steps = list(hand_doc.get("steps") or [])
            hand_s0 = next((s for s in hand_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
            hand_s999 = next((s for s in hand_steps if isinstance(s, dict) and int(s.get("step", -1)) == 999), None)

            planned_hand_seqs = len(hand_doc.get("sequences") or {}) + len(target_instances)
            eff_hand_min_base = max(min_hand_seq_base, ((planned_hand_seqs + 2) * 10 + 99) // 100 * 100)
            for inst_id in target_instances:
                inst_num = int(ws.stations[inst_id].number) if inst_id in ws.stations else st_num
                self._wire_pair_links(
                    cell=cell,
                    hand_doc=hand_doc,
                    station_doc=st_doc,
                    hand_instance_id=hand_inst_id,
                    target_instance_id=inst_id,
                )
                seq_name = f"{'Pick' if is_pick else 'Place'}_{inst_id}"
                seq_base = _find_free_seq_base(hand_doc, min_base=eff_hand_min_base)
                hand_sub_steps, hand_locked = _build_hand_subflow_steps(
                    kind=self.kind,
                    base_step=seq_base,
                    target_station=inst_id,
                    target_st_num=inst_num,
                    profile=eff_profile,
                    params=eff_params,
                    hooks=eff_hooks,
                    comp_hand=comp_hand,
                    gripper_dev=gripper_dev,
                    gripper_driver=gripper_driver,
                )
                hand_doc.setdefault("sequences", {})[seq_name] = seq_base
                hand_steps = [*hand_steps, *hand_sub_steps]
                hand_doc["steps"] = hand_steps

                h_node_id = f"fn_{self.kind}_hand_{inst_id}"
                hand_node_ids.append(h_node_id)
                hand_doc.setdefault("flow_nodes", []).append(
                    {
                        "id": h_node_id,
                        "template": self.id,
                        "version": self.version,
                        "label": f"{inst_id} · {'取料' if is_pick else '放料'}执行侧",
                        "role": "hand",
                        "peer_station": st_key,
                        "peer_node_id": st_node_id,
                        "sequence": seq_name,
                        "step_range": [seq_base, seq_base + 70],
                        "locked_steps": hand_locked,
                        "profile": eff_profile,
                        "params": eff_params,
                        "hooks": eff_hooks,
                        "detached": False,
                    }
                )
                if not is_pure_hand and hand_s0 is not None:
                    self._merge_step_do(
                        hand_s0,
                        [
                            {"set": f"Port.H2S_{inst_id}_Zone_Clear", "value": True},
                            {"set": f"Port.H2S_{inst_id}_{'Req_Pick' if is_pick else 'Req_Place'}", "value": False},
                            {"set": f"Port.H2S_{inst_id}_Op_Done", "value": False},
                        ],
                    )
                    self._merge_step_when(
                        hand_s0,
                        [
                            {
                                "if": (
                                    f"Port.S2H_{inst_id}_Ready AND Port.S2H_{inst_id}_{'Part_Present' if is_pick else 'Part_Empty'} "
                                    f"AND {'NOT Hand_Loaded' if is_pick else 'Hand_Loaded'}"
                                ),
                                "call": seq_name,
                                "return": 0,
                            }
                        ],
                    )
                if not is_pure_hand and hand_s999 is not None:
                    self._merge_step_do(
                        hand_s999,
                        [
                            {"set": f"Port.H2S_{inst_id}_Zone_Clear", "value": False},
                            {"set": f"Port.H2S_{inst_id}_{'Req_Pick' if is_pick else 'Req_Place'}", "value": False},
                            {"set": f"Port.H2S_{inst_id}_Op_Done", "value": False},
                        ],
                    )

            drop_if = self._drop_guard_expr(eff_profile, gripper_dev, gripper_driver)
            self._merge_guards(hand_doc, [{"if": drop_if, "alarm": {"component": comp_hand, "problem": "掉料报警"}}])
            if is_pure_hand:
                _rebuild_hand_main_flow(hand_doc)
            else:
                hand_doc["steps"] = sorted(hand_steps, key=lambda item: int(item["step"]))
            out_files[resolved_hand_path] = yaml.safe_dump(hand_doc, allow_unicode=True, sort_keys=False)

        existing_nodes.append(
            {
                "id": st_node_id,
                "template": self.id,
                "version": self.version,
                "label": f"{st_label} · {'取料' if is_pick else '放料'}",
                "role": "station" if paired else "standalone",
                "peer_station": hand_inst_id,
                "peer_node_id": hand_node_ids[0] if hand_node_ids else "",
                "sequence": "",
                "step_range": [st_base, st_base + 70],
                "locked_steps": st_locked,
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
        min_hand_seq_base: int = 100,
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

        if mode == "attach_existing":
            return self._instantiate_attach_existing(
                out_files,
                cell,
                name=name,
                station_id=station_id,
                hand_station=hand_station,
                eff_profile=eff_profile,
                eff_params=eff_params,
                eff_hooks=eff_hooks,
                min_hand_seq_base=min_hand_seq_base,
            )

        existing_stations = {
            k.removeprefix("stations/").removesuffix(".yaml"): yaml.safe_load(v)
            for k, v in out_files.items()
            if k.startswith("stations/") and k.endswith(".yaml")
        }
        used_ids = set(existing_stations.keys())
        used_nums = {int(n) for n in (cell.get("stations") or {}).keys()}

        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)

        default_label = "取料工位" if self.kind == "pick" else "放料工位"
        st_label = (name or "").strip() or default_label
        st_id = station_id.strip() or _alloc_station_id("ST", 1, used_ids)
        if st_id in used_ids:
            st_id = _alloc_station_id("ST", 1, used_ids)
        used_ids.add(st_id)
        st_num = _alloc_station_number(1, used_nums)
        used_nums.add(st_num)

        paired = mode in {"pair", "attach_hand"}
        hand_id = ""
        hand_num = 10
        hand_doc: dict[str, Any] | None = None
        if paired:
            if mode == "attach_hand" and hand_station and hand_station in existing_stations:
                hand_id = hand_station
                hand_doc = existing_stations[hand_id]
                hand_num = int(hand_doc["number"])
            else:
                hand_id = _alloc_station_id("ST", 10, used_ids)
                used_ids.add(hand_id)
                hand_num = _alloc_station_number(10, used_nums)
                used_nums.add(hand_num)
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
                    "steps": [],
                    "sequences": {},
                    "flow_nodes": [],
                    "initial_step": 0,
                    "fault_step": 999,
                }
                cell.setdefault("stations", {})[hand_num] = "标准移栽执行器"

        cell.setdefault("stations", {})[st_num] = st_label
        multi_station = paired or len(existing_stations) >= 1
        station_owners: dict[int, str] = {
            int(doc["number"]): sid for sid, doc in existing_stations.items() if isinstance(doc, dict)
        }
        station_owners[st_num] = st_id
        if hand_doc is not None:
            station_owners[hand_num] = hand_id
        if multi_station:
            _set_outputs_owner(cell, station_owners)

        st_devices, comp_sensor, comp_fixture = self._provision_station_devices(
            cell=cell,
            st_id=st_id,
            st_num=st_num,
            multi_station=multi_station,
            profile=eff_profile,
        )
        st_steps, st_guards, st_locked = _build_station_side_steps(
            kind=self.kind,
            st_id=st_id,
            paired=paired,
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comp_sensor=comp_sensor,
            comp_fixture=comp_fixture,
        )

        st_node_id = f"fn_{self.kind}_{st_id}"
        hand_node_id = f"fn_{self.kind}_hand_{st_id}" if paired else ""
        st_vars: dict[str, str] = {}
        if not paired:
            req_name = "H2S_Req_Pick" if self.kind == "pick" else "H2S_Req_Place"
            ack_name = "S2H_Ack_Pick" if self.kind == "pick" else "S2H_Ack_Place"
            st_vars = {
                "H2S_Zone_Clear": "Bool",
                req_name: "Bool",
                "H2S_Op_Done": "Bool",
                "S2H_Ready": "Bool",
                "S2H_Part_Present": "Bool",
                "S2H_Part_Empty": "Bool",
                ack_name: "Bool",
            }

        station_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": st_id,
            "number": st_num,
            "name": st_label,
            "region": "R1",
            "devices": st_devices,
            **({"vars": st_vars} if st_vars else {}),
            "ports": {},
            **({"guards": st_guards} if st_guards else {}),
            "steps": st_steps,
            "flow_nodes": [
                {
                    "id": st_node_id,
                    "template": self.id,
                    "version": self.version,
                    "label": st_label,
                    "role": "station" if paired else "standalone",
                    "peer_station": hand_id,
                    "peer_node_id": hand_node_id,
                    "sequence": "",
                    "step_range": [0, 70],
                    "locked_steps": st_locked,
                    "profile": eff_profile,
                    "params": eff_params,
                    "hooks": eff_hooks,
                    "detached": False,
                }
            ],
            "initial_step": 0,
            "fault_step": 999,
        }

        if hand_doc is not None:
            comp_hand, gripper_dev, gripper_driver = self._provision_hand_devices(
                cell=cell,
                hand_doc=hand_doc,
                hand_id=hand_id,
                hand_num=hand_num,
                multi_station=multi_station,
                profile=eff_profile,
            )
            hand_vars = hand_doc.setdefault("vars", {})
            hand_vars.setdefault("Hand_Loaded", "Bool")
            hand_vars.setdefault("PickRetry", "Int")
            self._wire_pair_links(cell=cell, hand_doc=hand_doc, station_doc=station_doc)

            seq_name = f"{'Pick' if self.kind == 'pick' else 'Place'}_{st_id}"
            seq_base = _find_free_seq_base(hand_doc)
            hand_sub_steps, hand_locked = _build_hand_subflow_steps(
                kind=self.kind,
                base_step=seq_base,
                target_station=st_id,
                target_st_num=st_num,
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_hand=comp_hand,
                gripper_dev=gripper_dev,
                gripper_driver=gripper_driver,
            )
            hand_doc.setdefault("sequences", {})[seq_name] = seq_base
            existing_hand_steps = list(hand_doc.get("steps") or [])
            hand_doc["steps"] = [*existing_hand_steps, *hand_sub_steps]

            # Update drop monitor guard on Hand according to active end_effector
            drop_if = self._drop_guard_expr(eff_profile, gripper_dev, gripper_driver)
            hand_doc["guards"] = [
                {
                    "if": drop_if,
                    "alarm": {"component": comp_hand, "problem": "掉料报警"},
                }
            ]
            hand_doc.setdefault("flow_nodes", []).append(
                {
                    "id": hand_node_id,
                    "template": self.id,
                    "version": self.version,
                    "label": f"{st_label} · 执行侧",
                    "role": "hand",
                    "peer_station": st_id,
                    "peer_node_id": st_node_id,
                    "sequence": seq_name,
                    "step_range": [seq_base, seq_base + 70],
                    "locked_steps": hand_locked,
                    "profile": eff_profile,
                    "params": eff_params,
                    "hooks": eff_hooks,
                    "detached": False,
                }
            )
            _rebuild_hand_main_flow(hand_doc)
            out_files[f"stations/{hand_id}.yaml"] = yaml.safe_dump(hand_doc, allow_unicode=True, sort_keys=False)

        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        out_files[f"stations/{st_id}.yaml"] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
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
        sync_siblings: bool = True,
        _ws: Workspace | None = None,
        _validate: bool = True,
    ) -> dict[str, str]:
        ws = _ws or Workspace.from_files(files)
        if station_id not in ws.station_files:
            raise KeyError(f"工站 {station_id} 不存在")

        out_files = dict(files)
        cell = yaml.safe_load(out_files["cell.yaml"])
        st_path = ws.station_files[station_id]
        st_doc = yaml.safe_load(out_files[st_path])
        nodes = list(st_doc.get("flow_nodes") or [])
        node_idx = next((i for i, n in enumerate(nodes) if n.get("id") == node_id), None)
        if node_idx is None:
            raise KeyError(f"流程节点 {node_id} 不存在")
        target = dict(nodes[node_idx])
        if target.get("detached"):
            raise ValueError(f"流程节点 {target.get('label') or node_id} 已拆解为普通步骤，请直接微调单步")

        eff_profile = _merge_profile(target.get("profile") or self.default_profile(), profile)
        eff_params = _merge_params(target.get("params") or self.default_params(), params)
        eff_hooks = _merge_hooks(target.get("hooks") or self.default_hooks(), hooks)
        if label and label.strip():
            target["label"] = label.strip()

        def _update_physical_station(sid: str, p_doc: dict[str, Any], f_node: dict[str, Any]) -> None:
            p_key = str(p_doc["station"])
            s_num = int(p_doc["number"])
            multi = len(ws.stations) > 1
            paired = f_node.get("role") != "standalone" and bool(f_node.get("peer_station"))
            s_lo, s_hi = f_node.get("step_range") or [0, 70]
            attached_mode = int(s_lo) >= 100

            if attached_mode:
                devs = dict(p_doc.get("devices") or {})
                insts = list(p_doc.get("instances") or [])
                if not eff_profile.get("has_fixture"):
                    devs.pop("Fixture", None)
                    for inst in insts:
                        if isinstance(inst, dict):
                            (inst.get("io") or {}).pop("Fixture", None)
                            (inst.get("devices") or {}).pop("Fixture", None)
                if eff_profile.get("part_sensor") != "dual":
                    devs.pop("PartEmpty", None)
                    for inst in insts:
                        if isinstance(inst, dict):
                            (inst.get("io") or {}).pop("PartEmpty", None)
                            (inst.get("devices") or {}).pop("PartEmpty", None)
                p_doc["devices"] = devs
                present_dev, comp_s, comp_f = self._provision_station_devices_into(
                    cell=cell,
                    station_doc=p_doc,
                    st_id=p_key,
                    st_num=s_num,
                    multi_station=multi,
                    profile=eff_profile,
                )
            else:
                old_devs = dict(p_doc.get("devices") or {})
                saved_meta: dict[str, dict[str, Any]] = {}
                for managed in ("PartPresent", "PartEmpty", "Fixture"):
                    old_d = old_devs.pop(managed, None)
                    if isinstance(old_d, dict):
                        saved_meta[managed] = copy.deepcopy(old_d)
                new_devs, comp_s, comp_f = self._provision_station_devices(
                    cell=cell,
                    st_id=sid,
                    st_num=s_num,
                    multi_station=multi,
                    profile=eff_profile,
                )
                for mname, mspec in new_devs.items():
                    old_d = saved_meta.get(mname)
                    if old_d:
                        for k in ("device_id", "location", "component", "label", "params"):
                            if old_d.get(k):
                                mspec[k] = copy.deepcopy(old_d[k])
                p_doc["devices"] = {**old_devs, **new_devs}
                present_dev = "PartPresent"

            inst_ids = [str(inst["id"]) for inst in (p_doc.get("instances") or []) if isinstance(inst, dict) and inst.get("id")]
            prefixes = {sid, p_key, *inst_ids}
            if eff_profile.get("part_sensor") != "dual":
                sigs = cell.get("signals") or {}
                for k in list(sigs.keys()):
                    if any(k.startswith(f"{px}_PartEmpty") for px in prefixes):
                        sigs.pop(k, None)
            if not eff_profile.get("has_fixture"):
                sigs = cell.get("signals") or {}
                for k in list(sigs.keys()):
                    if any(k.startswith(f"{px}_Fix_") for px in prefixes):
                        sigs.pop(k, None)

            new_steps, new_guards, new_locked = _build_station_side_steps(
                kind=self.kind,
                st_id=p_key,
                paired=paired,
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_sensor=comp_s,
                comp_fixture=comp_f,
                base_step=int(s_lo),
                include_fault_step=not attached_mode,
                return_step=0 if attached_mode else None,
                present_dev=present_dev,
            )
            orig_steps = list(p_doc.get("steps") or [])
            if attached_mode:
                preserved = [s for s in orig_steps if not (s_lo <= int(s.get("step", -1)) <= s_hi)]
                preserve_user_step_splices(orig_steps, new_steps, preserved)
                p_doc["steps"] = sorted([*preserved, *new_steps], key=lambda x: int(x["step"]))
                if eff_profile.get("part_sensor") != "dual":
                    cleaned_guards = [
                        g for g in (p_doc.get("guards") or [])
                        if isinstance(g, dict) and "PartEmpty." not in str(g.get("if") or "")
                    ]
                    if cleaned_guards:
                        p_doc["guards"] = cleaned_guards
                    else:
                        p_doc.pop("guards", None)
                self._merge_guards(p_doc, new_guards)
            else:
                preserved = [s for s in orig_steps if not (s_lo <= int(s.get("step", -1)) <= s_hi) and int(s.get("step", -1)) != 999]
                preserve_user_step_splices(orig_steps, new_steps, preserved)
                fault = next((s for s in new_steps if s["step"] == 999), None)
                main_new = [s for s in new_steps if s["step"] != 999]
                p_doc["steps"] = sorted([*preserved, *main_new, *([fault] if fault else [])], key=lambda x: int(x["step"]))
                p_doc["guards"] = new_guards
            f_node["locked_steps"] = new_locked
            f_node["profile"] = eff_profile
            f_node["params"] = eff_params
            f_node["hooks"] = eff_hooks
            if not attached_mode and label and label.strip() and f_node.get("role") != "hand":
                p_doc["name"] = label.strip()
                cell["stations"][s_num] = label.strip()

        def _update_hand_node(h_sid: str, h_doc: dict[str, Any], f_node: dict[str, Any]) -> None:
            h_key = str(h_doc["station"])
            h_num = int(h_doc["number"])
            multi = len(ws.stations) > 1
            is_pure_hand = self._is_pure_template_hand(h_doc)
            comp_hand, gripper_dev, gripper_driver = self._provision_hand_devices(
                cell=cell,
                hand_doc=h_doc,
                hand_id=h_key,
                hand_num=h_num,
                multi_station=multi,
                profile=eff_profile,
            )
            if is_pure_hand and eff_profile.get("controller") == "robot_job":
                devs = dict(h_doc.get("devices") or {})
                if "ServoZ" in devs:
                    devs.pop("ServoZ", None)
                    h_doc["devices"] = devs
                for inst in h_doc.get("instances") or []:
                    if isinstance(inst, dict):
                        (inst.get("io") or {}).pop("ServoZ", None)
                        (inst.get("devices") or {}).pop("ServoZ", None)
            h_doc.setdefault("vars", {}).setdefault("PickRetry", "Int")
            seq_name = str(f_node.get("sequence") or "")
            s_lo, s_hi = f_node.get("step_range") or [100, 170]
            peer_inst = seq_name.split("_", 1)[1] if "_" in seq_name else str(f_node.get("peer_station") or "")
            peer_num = int(ws.stations[peer_inst].number) if peer_inst in ws.stations else 1
            _remove_hand_subflow(h_doc, f_node)
            h_doc.setdefault("sequences", {})[seq_name] = s_lo
            sub_steps, sub_locked = _build_hand_subflow_steps(
                kind=self.kind,
                base_step=s_lo,
                target_station=peer_inst,
                target_st_num=peer_num,
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_hand=comp_hand,
                gripper_dev=gripper_dev,
                gripper_driver=gripper_driver,
            )
            h_doc["steps"] = sorted([*(h_doc.get("steps") or []), *sub_steps], key=lambda item: int(item["step"]))
            drop_if = self._drop_guard_expr(eff_profile, gripper_dev, gripper_driver)
            if is_pure_hand:
                h_doc["guards"] = [{"if": drop_if, "alarm": {"component": comp_hand, "problem": "掉料报警"}}]
                _rebuild_hand_main_flow(h_doc)
            else:
                self._merge_guards(h_doc, [{"if": drop_if, "alarm": {"component": comp_hand, "problem": "掉料报警"}}])
            f_node["locked_steps"] = sub_locked
            f_node["profile"] = eff_profile
            f_node["params"] = eff_params
            f_node["hooks"] = eff_hooks

        if target.get("role") == "hand":
            _update_hand_node(station_id, st_doc, target)
            nodes[node_idx] = target
            st_doc["flow_nodes"] = nodes
            out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)

            peer_sid = str(target.get("peer_station") or "")
            peer_nid = str(target.get("peer_node_id") or "")
            if sync_peer and peer_sid and peer_sid in ws.station_files:
                peer_path = ws.station_files[peer_sid]
                peer_doc = yaml.safe_load(out_files[peer_path])
                peer_nodes = list(peer_doc.get("flow_nodes") or [])
                p_idx = next((i for i, n in enumerate(peer_nodes) if n.get("id") == peer_nid), None)
                if p_idx is not None and not peer_nodes[p_idx].get("detached"):
                    p_node = dict(peer_nodes[p_idx])
                    _update_physical_station(peer_sid, peer_doc, p_node)
                    peer_nodes[p_idx] = p_node
                    peer_doc["flow_nodes"] = peer_nodes
                    out_files[peer_path] = yaml.safe_dump(peer_doc, allow_unicode=True, sort_keys=False)
        else:
            _update_physical_station(station_id, st_doc, target)
            nodes[node_idx] = target
            st_doc["flow_nodes"] = nodes
            out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)

            peer_sid = str(target.get("peer_station") or "")
            peer_nid = str(target.get("peer_node_id") or "")
            if sync_peer and peer_sid and peer_sid in ws.station_files:
                peer_path = ws.station_files[peer_sid]
                peer_doc = yaml.safe_load(out_files[peer_path])
                peer_nodes = list(peer_doc.get("flow_nodes") or [])
                updated_peer = False
                for p_idx, pn in enumerate(peer_nodes):
                    if isinstance(pn, dict) and not pn.get("detached") and (pn.get("id") == peer_nid or pn.get("peer_node_id") == target.get("id")):
                        p_node = dict(pn)
                        _update_hand_node(peer_sid, peer_doc, p_node)
                        peer_nodes[p_idx] = p_node
                        updated_peer = True
                if updated_peer:
                    peer_doc["flow_nodes"] = peer_nodes
                    out_files[peer_path] = yaml.safe_dump(peer_doc, allow_unicode=True, sort_keys=False)

        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)

        if sync_siblings and profile and target.get("role") != "hand":
            cur_doc = yaml.safe_load(out_files[st_path]) or {}
            siblings = [
                n
                for n in (cur_doc.get("flow_nodes") or [])
                if isinstance(n, dict)
                and not n.get("detached")
                and n.get("id") != node_id
                and n.get("template") in {"std.pick_pair", "std.place_pair"}
            ]
            for sib in siblings:
                sib_tpl = STANDARD_PICK_TEMPLATE if sib["template"] == "std.pick_pair" else STANDARD_PLACE_TEMPLATE
                out_files = sib_tpl.rebuild_station(
                    out_files,
                    station_id=station_id,
                    node_id=str(sib["id"]),
                    profile=profile,
                    params=None,
                    hooks=None,
                    label=None,
                    sync_peer=sync_peer,
                    sync_siblings=False,
                    _ws=ws,
                    _validate=False,
                )

        if _validate:
            Workspace.from_files(out_files)
        return out_files


STANDARD_PICK_TEMPLATE = _PickPlaceTemplateBase("pick")
STANDARD_PLACE_TEMPLATE = _PickPlaceTemplateBase("place")


def register_pick_place_templates() -> None:
    registry.register(STANDARD_PICK_TEMPLATE)
    registry.register(STANDARD_PLACE_TEMPLATE)
