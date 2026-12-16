"""Core H2S/S2H paired Pick & Place (00-70) extensible flow templates."""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

from plc_engine.af.station.spec import SCL_RESERVED, Workspace

from .base import (
    CapabilityOption,
    HookSlotSpec,
    NameMatchRule,
    ParamField,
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


def _ensure_component(
    cell: dict[str, Any],
    name: str,
    st_num: int,
) -> str:
    components = cell.setdefault("components", {})
    if name in components:
        return name
    used_nums = {
        int(c["number"])
        for c in components.values()
        if isinstance(c, dict) and c.get("station") == st_num and c.get("number") is not None
    }
    next_no = (max(used_nums) if used_nums else 0) + 1
    components[name] = {"station": st_num, "number": next_no}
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
    """When workspace expands to multiple stations, ensure every Q signal declares owner_station."""
    for sig in (cell.get("signals") or {}).values():
        if isinstance(sig, dict) and sig.get("dir") == "Q" and not sig.get("owner_station"):
            st_num = sig.get("station")
            if isinstance(st_num, int) and st_num in station_owners:
                sig["owner_station"] = station_owners[st_num]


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


def _find_free_seq_base(station_doc: dict[str, Any]) -> int:
    used = {int(s["step"]) for s in station_doc.get("steps") or [] if isinstance(s, dict) and isinstance(s.get("step"), int)}
    base = 100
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
                    out[k] = int(v)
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[int]]:
    is_pick = kind == "pick"
    has_fixture = bool(profile.get("has_fixture"))
    dual_sensor = profile.get("part_sensor") == "dual"
    req_sig = "H2S_Req_Pick" if is_pick else "H2S_Req_Place"
    ack_sig = "S2H_Ack_Pick" if is_pick else "S2H_Ack_Place"
    prefix = "Port." if paired else ""

    def p(name: str) -> str:
        return f"{prefix}{name}"

    present_true = "PartPresent.Active"
    empty_true = "PartEmpty.Active" if dual_sensor else "NOT PartPresent.Active"
    empty_check = "PartEmpty.Active AND NOT PartPresent.Active" if dual_sensor else "NOT PartPresent.Active"
    present_check = "PartPresent.Active AND NOT PartEmpty.Active" if dual_sensor else "PartPresent.Active"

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
        "step": 0,
        "name": "00 待机自检" if is_pick else "00 空位自检",
        "requirement": f"{'物料到位并停稳' if is_pick else '确认工位无残料且空位有效'}，维持 S2H_Ready=1，收到 {req_sig}=1 进入 Step 10",
        "do": [
            {"set": p("S2H_Ready"), "value": True},
            {"set": p("S2H_Part_Present"), "value": is_pick},
            {"set": p("S2H_Part_Empty"), "value": not is_pick},
        ],
        "when": s0_when,
        "wait": s0_wait,
        "next": 10,
    }

    # Step 10: 接收请求与解锁治具
    s10_do: list[dict[str, Any]] = []
    if has_fixture:
        s10_do.append({"call": "Fixture.B"})
    step10: dict[str, Any] = {
        "step": 10,
        "name": "10 接收请求与解锁治具" if has_fixture else "10 接收请求与锁定流转",
        "requirement": (
            f"检测到 {req_sig}=1 且 H2S_Op_Done=0；驱动定位治具解锁到位，锁定工位输送线静止"
            if has_fixture
            else f"检测到 {req_sig}=1 且 H2S_Op_Done=0；锁定工位输送线静止（无定位治具）"
        ),
        **({"do": s10_do} if s10_do else {}),
        "wait": "Fixture.AtB" if has_fixture else "TRUE",
        "next": 20,
        "timeout_ms": int(params["t_req_ms"]),
        "on_timeout": _alarm_entry(comp_fixture or comp_sensor, "动作超时"),
    }

    # Step 20: 许可应答 (LOCKED)
    step20: dict[str, Any] = {
        "step": 20,
        "name": "20 许可应答",
        "requirement": f"治具解锁且物料静止后，置位 {ack_sig}=1，锁定工位所有移动机构",
        "do": [{"set": p(ack_sig), "value": True}],
        "wait": p(ack_sig),
        "next": 30,
        "timeout_ms": int(params["t_ack_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "状态不一致"),
    }

    # Step 30: 干涉区被占用监控 (LOCKED)
    step30: dict[str, Any] = {
        "step": 30,
        "name": "30 干涉区占用监控",
        "requirement": f"检测到 H2S_Zone_Clear=0，进入干涉区占用监控态，保持 {ack_sig}=1",
        "wait": f"NOT {p('H2S_Zone_Clear')}" if paired else "TRUE",
        "next": 40,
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
        "step": 40,
        "name": "40 抓取保持等待" if is_pick else "40 落位接收确认",
        "requirement": s40_req,
        "wait": s40_wait,
        "next": 50,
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
        "step": 50,
        "name": s50_name,
        "requirement": s50_req,
        "do": s50_do,
        "wait": s50_wait,
        "next": 60,
        "timeout_ms": int(params["t_exit_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "状态不一致"),
    }

    # Step 60: 撤出干涉区与完成复核 / 授权锁紧 (LOCKED SAFETY SKELETON)
    s60_then: list[dict[str, Any]] = [{"set": p(ack_sig), "value": False}]
    if not is_pick and has_fixture:
        s60_then.append({"call": "Fixture.A"})
    step60: dict[str, Any] = {
        "step": 60,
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
        "next": 70,
        "timeout_ms": int(params["t_clear_ms"]),
        "on_timeout": _alarm_entry(comp_sensor, "动作超时"),
    }

    # Step 70: 握手清零 (LOCKED)
    step70_wait = f"NOT {p('H2S_Op_Done')}" if paired else "TRUE"
    if not is_pick and has_fixture:
        step70_wait = f"{step70_wait} AND Fixture.AtA" if paired else "Fixture.AtA"
    step70: dict[str, Any] = {
        "step": 70,
        "name": "70 握手清零与归档",
        "requirement": post_note or ("确认 H2S_Op_Done=0，本次取料交互归档，返回 Step 00" if is_pick else "确认 H2S_Op_Done=0，启动工位后续加工或出料流转"),
        "wait": step70_wait,
        "next": 0,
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
                "if": "PartPresent.Active AND PartEmpty.Active",
                "alarm": {"component": comp_sensor, "problem": "传感器互斥异常"},
            }
        )

    steps = [step00, step10, step20, step30, step40, step50, step60, step70, fault999]
    locked = [20, 30, 50, 60, 70]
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
    if is_pick:
        if end_effector == "vacuum":
            s40_do.append({"call": "VacValve.Work"})
            s40_wait = "VacValve.AtWork"
        else:
            s40_do.append({"call": "Gripper.A"})
            s40_wait = "Gripper.AtA"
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
            s40_do.append({"call": "Gripper.B"})
            s40_wait = f"Gripper.AtB AND NOT Hand_Loaded AND {present_port}"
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
        step45_do.append({"call": "VacValve.Home" if end_effector == "vacuum" else "Gripper.B"})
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
    main_steps: list[dict[str, Any]] = []
    if seq_names:
        main_steps.append(
            {
                "step": 0,
                "name": "待机与调度分发",
                "requirement": "初始化所有 H2S 干涉区净空=1 与握手清零，等待启动执行取放子流程",
                "do": init_do,
                "wait": "Host.Start",
                "next": 10,
            }
        )
        for idx, seq_name in enumerate(seq_names):
            step_no = (idx + 1) * 10
            next_no = (idx + 2) * 10 if idx + 1 < len(seq_names) else 0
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
        self.description = (
            "内置 00~70 步执行器(H2S)与工位(S2H)双向互锁握手、干涉区占用/撤出防撞校验与携料掉料守卫。"
            if is_pick
            else "内置 00~70 步带料自检、干涉区落位防撞、破真空吹气、防带回核验与撤出后授权锁紧逻辑。"
        )
        self.roles = ("pair", "attach_hand", "station_only")
        self.capabilities = PICK_PLACE_CAPABILITIES
        self.params = PICK_PARAMS if is_pick else PLACE_PARAMS
        self.hooks = PICK_HOOKS if is_pick else PLACE_HOOKS
        self.match_rules = NameMatchRule(
            keywords=(
                ("取料", "抓取", "上料取", "pick", "吸料", "供料取")
                if is_pick
                else ("放料", "落料", "下料放", "place", "装料", "入位放")
            ),
            weight=1.0,
            regex=(r"(?:取|抓|吸)料(?:位|站|单元|工位)?" if is_pick else r"(?:放|落)料(?:位|站|单元|工位)?"),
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
        if any(k in low for k in ("机器人", "机械臂", "机械手", "kuka", "abb", "fanuc", "robot")):
            profile["controller"] = "robot_job"
        if any(k in low for k in ("无治具", "纯停放", "自由放置")):
            profile["has_fixture"] = False
        elif any(k in low for k in ("治具", "夹紧", "定位缸", "定位", "fixture")):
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

    def _provision_station_devices(
        self,
        *,
        cell: dict[str, Any],
        st_id: str,
        st_num: int,
        multi_station: bool,
        profile: dict[str, Any],
    ) -> tuple[dict[str, Any], str, str | None]:
        owner = st_id if multi_station else None
        devices: dict[str, Any] = {}
        used_sigs = set((cell.get("signals") or {}).keys())

        comp_sensor = _ensure_component(cell, f"{st_id}_物料检测", st_num)
        part_in = _safe_ident(f"{st_id}_PartPresent_In", st_id, used_sigs)
        _ensure_signal(
            cell,
            part_in,
            dir_="I",
            st_num=st_num,
            component=comp_sensor,
            label=f"{st_id} 物料到位传感",
            owner_station=None,
        )
        devices["PartPresent"] = {
            "driver": "digital_sensor",
            "label": "物料到位检测",
            "component": comp_sensor,
            "io": {"i_bRaw": part_in},
        }

        if profile.get("part_sensor") == "dual":
            comp_empty = _ensure_component(cell, f"{st_id}_空位检测", st_num)
            empty_in = _safe_ident(f"{st_id}_PartEmpty_In", st_id, used_sigs)
            _ensure_signal(
                cell,
                empty_in,
                dir_="I",
                st_num=st_num,
                component=comp_empty,
                label=f"{st_id} 工位空位传感",
                owner_station=None,
            )
            devices["PartEmpty"] = {
                "driver": "digital_sensor",
                "label": "空位到位检测",
                "component": comp_empty,
                "io": {"i_bRaw": empty_in},
            }

        comp_fixture: str | None = None
        if profile.get("has_fixture"):
            comp_fixture = _ensure_component(cell, f"{st_id}_定位治具", st_num)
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
                "label": "定位夹紧治具",
                "component": comp_fixture,
                "io": {"i_bAtA": fix_ata, "i_bAtB": fix_atb, "o_qA": fix_qa, "o_qB": fix_qb},
            }
        return devices, comp_sensor, comp_fixture

    def _provision_hand_devices(
        self,
        *,
        cell: dict[str, Any],
        hand_doc: dict[str, Any],
        hand_id: str,
        hand_num: int,
        multi_station: bool,
        profile: dict[str, Any],
    ) -> str:
        owner = hand_id if multi_station else None
        devices = dict(hand_doc.get("devices") or {})
        used_sigs = set((cell.get("signals") or {}).keys())
        comp_hand = _ensure_component(cell, f"{hand_id}_末端执行", hand_num)

        if profile.get("controller") == "robot_job":
            if "Robot" not in devices:
                devices["Robot"] = {
                    "driver": "robot_job",
                    "label": "搬运机器人",
                    "component": comp_hand,
                    "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"},
                }
        else:
            if "ServoZ" not in devices:
                s_ready = _safe_ident(f"{hand_id}_Servo_Ready", hand_id, used_sigs)
                s_homed = _safe_ident(f"{hand_id}_Servo_Homed", hand_id, used_sigs)
                s_inpos = _safe_ident(f"{hand_id}_Servo_InPos", hand_id, used_sigs)
                s_en = _safe_ident(f"{hand_id}_Servo_Enable", hand_id, used_sigs)
                s_home = _safe_ident(f"{hand_id}_Servo_Home", hand_id, used_sigs)
                s_abs = _safe_ident(f"{hand_id}_Servo_MoveAbs", hand_id, used_sigs)
                _ensure_signal(cell, s_ready, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服就绪", owner_station=None)
                _ensure_signal(cell, s_homed, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服回原完成", owner_station=None)
                _ensure_signal(cell, s_inpos, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服定位到位", owner_station=None)
                _ensure_signal(cell, s_en, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服使能", owner_station=owner)
                _ensure_signal(cell, s_home, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服回原", owner_station=owner)
                _ensure_signal(cell, s_abs, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 伺服定位启动", owner_station=owner)
                devices["ServoZ"] = {
                    "driver": "servo_axis",
                    "label": "移栽伺服轴",
                    "component": comp_hand,
                    "io": {
                        "i_bHwReady": s_ready,
                        "i_bHwHomed": s_homed,
                        "i_bHwInPos": s_inpos,
                        "o_qEnable": s_en,
                        "o_qHome": s_home,
                        "o_qMoveAbs": s_abs,
                    },
                }

        if profile.get("end_effector") == "vacuum":
            if "VacValve" not in devices:
                v_w = _safe_ident(f"{hand_id}_Vac_WorkPos", hand_id, used_sigs)
                v_h = _safe_ident(f"{hand_id}_Vac_HomePos", hand_id, used_sigs)
                v_q = _safe_ident(f"{hand_id}_Vac_Out", hand_id, used_sigs)
                _ensure_signal(cell, v_w, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 负压真空到位", owner_station=None)
                _ensure_signal(cell, v_h, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 真空释放位", owner_station=None)
                _ensure_signal(cell, v_q, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 真空吸盘电磁阀", owner_station=owner)
                devices["VacValve"] = {
                    "driver": "valve_1sol",
                    "label": "真空吸盘阀",
                    "component": comp_hand,
                    "io": {"i_bAtWork": v_w, "i_bAtHome": v_h, "o_qWork": v_q},
                }
            if "BlowValve" not in devices:
                b_w = _safe_ident(f"{hand_id}_Blow_WorkPos", hand_id, used_sigs)
                b_h = _safe_ident(f"{hand_id}_Blow_HomePos", hand_id, used_sigs)
                b_q = _safe_ident(f"{hand_id}_Blow_Out", hand_id, used_sigs)
                _ensure_signal(cell, b_w, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 破真空吹气反馈", owner_station=None)
                _ensure_signal(cell, b_h, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 吹气关断反馈", owner_station=None)
                _ensure_signal(cell, b_q, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 正压破真空吹气阀", owner_station=owner)
                devices["BlowValve"] = {
                    "driver": "valve_1sol",
                    "label": "破真空吹气阀",
                    "component": comp_hand,
                    "io": {"i_bAtWork": b_w, "i_bAtHome": b_h, "o_qWork": b_q},
                }
        else:
            if "Gripper" not in devices:
                g_a = _safe_ident(f"{hand_id}_Grip_AtA", hand_id, used_sigs)
                g_b = _safe_ident(f"{hand_id}_Grip_AtB", hand_id, used_sigs)
                g_qa = _safe_ident(f"{hand_id}_Grip_CmdA", hand_id, used_sigs)
                g_qb = _safe_ident(f"{hand_id}_Grip_CmdB", hand_id, used_sigs)
                _ensure_signal(cell, g_a, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 夹爪闭合到位", owner_station=None)
                _ensure_signal(cell, g_b, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 夹爪张开到位", owner_station=None)
                _ensure_signal(cell, g_qa, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 夹爪闭合阀", owner_station=owner)
                _ensure_signal(cell, g_qb, dir_="Q", st_num=hand_num, component=comp_hand, label=f"{hand_id} 夹爪张开阀", owner_station=owner)
                devices["Gripper"] = {
                    "driver": "actuator_2pos",
                    "label": "末端气动夹爪",
                    "component": comp_hand,
                    "io": {"i_bAtA": g_a, "i_bAtB": g_b, "o_qA": g_qa, "o_qB": g_qb},
                }

        if profile.get("force_guard") and "ForceOk" not in devices:
            f_in = _safe_ident(f"{hand_id}_ForceOk_In", hand_id, used_sigs)
            _ensure_signal(cell, f_in, dir_="I", st_num=hand_num, component=comp_hand, label=f"{hand_id} 接触力安全窗口", owner_station=None)
            devices["ForceOk"] = {
                "driver": "digital_sensor",
                "label": "接触力防撞检测",
                "component": comp_hand,
                "io": {"i_bRaw": f_in},
            }

        hand_doc["devices"] = devices
        return comp_hand

    def _wire_pair_links(
        self,
        *,
        cell: dict[str, Any],
        hand_doc: dict[str, Any],
        station_doc: dict[str, Any],
    ) -> None:
        is_pick = self.kind == "pick"
        st_id = station_doc["station"]
        hand_id = hand_doc["station"]
        req_base = "H2S_Req_Pick" if is_pick else "H2S_Req_Place"
        ack_base = "S2H_Ack_Pick" if is_pick else "S2H_Ack_Place"
        req_hand = f"H2S_{st_id}_{'Req_Pick' if is_pick else 'Req_Place'}"
        ack_hand = f"S2H_{st_id}_{'Ack_Pick' if is_pick else 'Ack_Place'}"
        rel_name = f"H2S_{st_id}_{'Pick' if is_pick else 'Place'}"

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
        req_link_id = f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Req"
        ack_link_id = f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Ack"
        links[f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Zone"] = {
            "source": f"{hand_id}.H2S_{st_id}_Zone_Clear",
            "target": f"{st_id}.H2S_Zone_Clear",
            "relation": rel_name,
            "role": "interlock",
        }
        links[req_link_id] = {
            "source": f"{hand_id}.{req_hand}",
            "target": f"{st_id}.{req_base}",
            "relation": rel_name,
            "role": "request",
        }
        links[f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Done"] = {
            "source": f"{hand_id}.H2S_{st_id}_Op_Done",
            "target": f"{st_id}.H2S_Op_Done",
            "relation": rel_name,
            "role": "request",
        }
        links[f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Ready"] = {
            "source": f"{st_id}.S2H_Ready",
            "target": f"{hand_id}.S2H_{st_id}_Ready",
            "relation": rel_name,
            "role": "data",
        }
        links[f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Present"] = {
            "source": f"{st_id}.S2H_Part_Present",
            "target": f"{hand_id}.S2H_{st_id}_Part_Present",
            "relation": rel_name,
            "role": "data",
        }
        links[f"L_{st_id}_{'Pick' if is_pick else 'Place'}_Empty"] = {
            "source": f"{st_id}.S2H_Part_Empty",
            "target": f"{hand_id}.S2H_{st_id}_Part_Empty",
            "relation": rel_name,
            "role": "data",
        }
        links[ack_link_id] = {
            "source": f"{st_id}.{ack_base}",
            "target": f"{hand_id}.{ack_hand}",
            "relation": rel_name,
            "role": "ack",
        }

        cell.setdefault("handshakes", {})[f"HS_{st_id}_{'Pick' if is_pick else 'Place'}"] = {
            "relation": rel_name,
            "request": req_link_id,
            "ack": ack_link_id,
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
    ) -> dict[str, str]:
        out_files = dict(files)
        if not out_files or "af-driver-registry.yaml" not in out_files:
            out_files["af-driver-registry.yaml"] = _default_registry_text()

        cell = yaml.safe_load(out_files["cell.yaml"]) if "cell.yaml" in out_files else _base_cell(project_name)
        problems = cell.setdefault("problems", {})
        for k, v in COMMON_PROBLEMS.items():
            problems.setdefault(k, v)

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
            comp_hand = self._provision_hand_devices(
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
            )
            hand_doc.setdefault("sequences", {})[seq_name] = seq_base
            existing_hand_steps = list(hand_doc.get("steps") or [])
            hand_doc["steps"] = [*existing_hand_steps, *hand_sub_steps]

            # Update drop monitor guard on Hand according to active end_effector
            drop_if = (
                "Hand_Loaded AND NOT VacValve.AtWork"
                if eff_profile.get("end_effector") == "vacuum"
                else "Hand_Loaded AND Gripper.AtB"
            )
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
    ) -> dict[str, str]:
        ws = Workspace.from_files(files)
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
            s_num = int(p_doc["number"])
            multi = len(ws.stations) > 1
            paired = f_node.get("role") != "standalone" and bool(f_node.get("peer_station"))
            old_devs = dict(p_doc.get("devices") or {})
            for managed in ("PartPresent", "PartEmpty", "Fixture"):
                old_devs.pop(managed, None)
            new_devs, comp_s, comp_f = self._provision_station_devices(
                cell=cell,
                st_id=sid,
                st_num=s_num,
                multi_station=multi,
                profile=eff_profile,
            )
            p_doc["devices"] = {**old_devs, **new_devs}
            if eff_profile.get("part_sensor") != "dual":
                # Drop orphaned PartEmpty signal if switching dual -> single
                sigs = cell.get("signals") or {}
                for k in list(sigs.keys()):
                    if k.startswith(f"{sid}_PartEmpty"):
                        sigs.pop(k, None)
            if not eff_profile.get("has_fixture"):
                sigs = cell.get("signals") or {}
                for k in list(sigs.keys()):
                    if k.startswith(f"{sid}_Fix_"):
                        sigs.pop(k, None)

            new_steps, new_guards, new_locked = _build_station_side_steps(
                kind=self.kind,
                st_id=sid,
                paired=paired,
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_sensor=comp_s,
                comp_fixture=comp_f,
            )
            s_lo, s_hi = f_node.get("step_range") or [0, 70]
            preserved = [s for s in (p_doc.get("steps") or []) if not (s_lo <= int(s.get("step", -1)) <= s_hi) and int(s.get("step", -1)) != 999]
            fault = next((s for s in new_steps if s["step"] == 999), None)
            main_new = [s for s in new_steps if s["step"] != 999]
            p_doc["steps"] = sorted([*preserved, *main_new, *([fault] if fault else [])], key=lambda x: int(x["step"]))
            p_doc["guards"] = new_guards
            f_node["locked_steps"] = new_locked
            f_node["profile"] = eff_profile
            f_node["params"] = eff_params
            f_node["hooks"] = eff_hooks
            if label and label.strip() and f_node.get("role") != "hand":
                p_doc["name"] = label.strip()
                cell["stations"][s_num] = label.strip()

        def _update_hand_node(h_sid: str, h_doc: dict[str, Any], f_node: dict[str, Any]) -> None:
            h_num = int(h_doc["number"])
            multi = len(ws.stations) > 1
            comp_hand = self._provision_hand_devices(
                cell=cell,
                hand_doc=h_doc,
                hand_id=h_sid,
                hand_num=h_num,
                multi_station=multi,
                profile=eff_profile,
            )
            if eff_profile.get("controller") == "robot_job":
                # Keep non-template devices clean; only drop auto-created ServoZ if unbound
                devs = dict(h_doc.get("devices") or {})
                if "ServoZ" in devs:
                    devs.pop("ServoZ", None)
                    h_doc["devices"] = devs
            h_doc.setdefault("vars", {}).setdefault("PickRetry", "Int")
            seq_name = str(f_node.get("sequence") or "")
            s_lo, s_hi = f_node.get("step_range") or [100, 170]
            peer_sid = str(f_node.get("peer_station") or "")
            peer_num = int(ws.stations[peer_sid].number) if peer_sid in ws.stations else 1
            _remove_hand_subflow(h_doc, f_node)
            h_doc.setdefault("sequences", {})[seq_name] = s_lo
            sub_steps, sub_locked = _build_hand_subflow_steps(
                kind=self.kind,
                base_step=s_lo,
                target_station=peer_sid,
                target_st_num=peer_num,
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comp_hand=comp_hand,
            )
            h_doc["steps"] = [*(h_doc.get("steps") or []), *sub_steps]
            drop_if = (
                "Hand_Loaded AND NOT VacValve.AtWork"
                if eff_profile.get("end_effector") == "vacuum"
                else "Hand_Loaded AND Gripper.AtB"
            )
            h_doc["guards"] = [{"if": drop_if, "alarm": {"component": comp_hand, "problem": "掉料报警"}}]
            _rebuild_hand_main_flow(h_doc)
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
                p_idx = next((i for i, n in enumerate(peer_nodes) if n.get("id") == peer_nid), None)
                if p_idx is not None and not peer_nodes[p_idx].get("detached"):
                    p_node = dict(peer_nodes[p_idx])
                    _update_hand_node(peer_sid, peer_doc, p_node)
                    peer_nodes[p_idx] = p_node
                    peer_doc["flow_nodes"] = peer_nodes
                    out_files[peer_path] = yaml.safe_dump(peer_doc, allow_unicode=True, sort_keys=False)

        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        Workspace.from_files(out_files)
        return out_files


STANDARD_PICK_TEMPLATE = _PickPlaceTemplateBase("pick")
STANDARD_PLACE_TEMPLATE = _PickPlaceTemplateBase("place")


def register_pick_place_templates() -> None:
    registry.register(STANDARD_PICK_TEMPLATE)
    registry.register(STANDARD_PLACE_TEMPLATE)
