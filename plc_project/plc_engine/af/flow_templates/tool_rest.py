"""Standard Pure Tool-Rest / Pick-Place Station Gatekeeper Template (Zero Motion Control).

Enforces strict Pick/Place mutual exclusion, external Req/ToolID/Op_Done handshake,
optional protective cover / locking dock (closed in idle, open on valid request, close on finish),
optional hardware ToolID verification, and DInt SS_CC_PP ErrorID diagnostics.
"""
from __future__ import annotations

import copy
from typing import Any

import yaml

from plc_engine.af.station.spec import SpecError, Workspace

from .base import (
    CapabilityOption,
    HookSlotSpec,
    NameMatchRule,
    ParamField,
    preserve_user_step_splices,
)
from .pick_place import (
    COMMON_PROBLEMS,
    _alloc_station_id,
    _alloc_station_number,
    _base_cell,
    _clean_cond,
    _default_registry_text,
    _ensure_signal,
    _find_free_seq_base,
    _merge_hooks,
    _merge_params,
    _merge_profile,
    _safe_ident,
    _set_outputs_owner,
    _upsert_link,
)

# Standardized CC (component) & PP (problem) codes for DInt SS_CC_PP ErrorID:
# ErrorID = Station * 10000 + Component * 100 + Problem (0 means no error).
TOOL_REST_COMPONENTS: dict[str, int] = {
    "logic": 1,      # 01: 工位逻辑仲裁与接口握手
    "sensor": 2,     # 02: 工位在位/空位检测传感
    "tool_id": 3,    # 03: 工位 ToolID 编码识别
    "dock": 10,      # 10: 工位锁紧/防尘保护盖机构 (FB_AF_Dock)
}

TOOL_REST_PROBLEMS: dict[str, int] = {
    **COMMON_PROBLEMS,
    "请求互斥冲突": 21,
    "空位禁取": 22,
    "满位禁放": 23,
    "专属工位禁放": 24,
    "交接超时": 25,
    "交接异常中断": 26,
}


def format_tool_rest_error_id(station_no: int, component_no: int, problem_no: int) -> int:
    """Compute DInt decimal SS_CC_PP ErrorID = Station*10000 + Component*100 + Problem."""
    return int(station_no) * 10000 + int(component_no) * 100 + int(problem_no)


TOOL_REST_CAPABILITIES: tuple[CapabilityOption, ...] = (
    CapabilityOption(
        key="has_dock",
        label="工位锁紧/防尘盖 (Dock)",
        kind="bool",
        default=True,
        hint="待机默认常闭锁紧；收到合法取/放请求后开盖解锁，外部完成后再关盖锁紧；无机械机构请关闭",
    ),
    CapabilityOption(
        key="part_sensor",
        label="在位检测传感配置",
        kind="enum",
        default="single",
        options=(
            {"value": "single", "label": "单传感器（仅在位检测）"},
            {"value": "dual", "label": "双传感器（在位 + 空位互锁）"},
        ),
        hint="双传感模式自动增加在位/空位互斥矛盾校验与防掉料监控",
    ),
    CapabilityOption(
        key="has_tool_id",
        label="硬件 ToolID 编码识别",
        kind="bool",
        default=True,
        hint="启用 tool_id_pins 读取物理编码：取时核对实物一致，放后复核实测 ID 与请求一致",
    ),
    CapabilityOption(
        key="exclusive_slot",
        label="专属工具位校验",
        kind="bool",
        default=False,
        hint="开启后仅允许放入与「专属绑定 ToolID」一致的工具；关闭则允许通用混放",
    ),
)

TOOL_REST_PARAMS: tuple[ParamField, ...] = (
    ParamField("bound_tool_id", "专属绑定 ToolID", "int", 0, min=0, max=999, step=1, hint="0 表示通用工位；>0 且开启专属校验时仅允许放该 ID"),
    ParamField("init_tool_id", "上电默认工具 ID", "int", 0, min=0, max=999, step=1, hint="无硬件识别时若上电即带有工具，可设初始登记 ID"),
    ParamField("debounce_ms", "在位传感防抖", "int", 100, unit="ms", min=10, max=5000, step=10),
    ParamField("t_dock_ms", "开盖/锁紧超时", "int", 3000, unit="ms", min=200, max=30000, step=100),
    ParamField("t_handover_ms", "外部取放交接超时", "int", 10000, unit="ms", min=500, max=60000, step=500),
    ParamField("t_settle_ms", "落位/离位稳定延时", "int", 150, unit="ms", min=20, max=5000, step=10),
)

TOOL_REST_HOOKS: tuple[HookSlotSpec, ...] = (
    HookSlotSpec(
        key="on_pre_arbitrate",
        label="准入仲裁附加允许条件（S05）",
        step_no=5,
        description="附加在取/放准入判定上的额外联锁条件（如安全门已关、工作模式允许）",
        fields=({"key": "extra_wait", "label": "附加允许条件表达式", "type": "str", "placeholder": "例：NOT Host.Cancel"},),
    ),
    HookSlotSpec(
        key="on_pick_custom",
        label="取分支工艺说明（S20）",
        step_no=20,
        description="记录外部执行器取走工具时的特殊说明",
        fields=({"key": "note", "label": "取料备注", "type": "str", "placeholder": "例：仅允许机器人低速垂直拔出"},),
    ),
    HookSlotSpec(
        key="on_place_custom",
        label="放分支工艺说明（S60）",
        step_no=60,
        description="记录外部执行器放入工具时的特殊说明",
        fields=({"key": "note", "label": "放料备注", "type": "str", "placeholder": "例：放入定位销孔后释放快换"},),
    ),
)


def _ensure_numbered_component(
    cell: dict[str, Any],
    name: str,
    st_num: int,
    *,
    preferred_no: int,
    multi_instance: bool = False,
) -> tuple[str, int]:
    components = cell.setdefault("components", {})
    existing = components.get(name)
    if isinstance(existing, dict) and existing.get("number") is not None:
        return name, int(existing["number"])
    target_station: int | str = "self" if multi_instance else st_num
    used_nums = {
        int(c["number"])
        for c in components.values()
        if isinstance(c, dict) and c.get("station") == target_station and c.get("number") is not None
    }
    comp_no = preferred_no if preferred_no not in used_nums else ((max(used_nums) if used_nums else 0) + 1)
    components[name] = {"station": target_station, "number": comp_no}
    return name, comp_no


class StandardToolRestStationTemplate:
    """Pure station-side Tool Rest / Pick-Place Gatekeeper template (zero motion control)."""

    def __init__(self) -> None:
        self.id = "std.tool_rest_station"
        self.version = 1
        self.name = "标准取放 / 工具休息工位（纯工位仲裁）"
        self.short_badge = "STD-REST v1"
        self.category = "标准工位节点"
        self.description = (
            "不含任何外部运动控制，只管理本工位状态判定、取放严格互斥、ToolID 核验、"
            "可选待机常闭防尘盖/锁紧缸（请求开盖→完成后关盖）及 DInt SS_CC_PP ErrorID 诊断。"
        )
        self.catalog_visible = True
        self.is_custom = False
        self.base_template_id = ""
        self.roles = ("station_only", "attach_existing")
        self.capabilities = TOOL_REST_CAPABILITIES
        self.params = TOOL_REST_PARAMS
        self.hooks = TOOL_REST_HOOKS
        self.match_rules = NameMatchRule(
            keywords=(
                "工具休息工位",
                "工具取放工位",
                "休息工位",
                "工具休息",
                "休息位",
                "工具座",
                "刀库",
                "tool_rest",
                "tool_dock",
                "纯工位取放",
                "互斥取放",
            ),
            weight=1.08,
            regex=r"(?:工具休息|工具取放|休息)工?位|不带运动|零运动|纯工位|互斥取放",
            anti_keywords=("机器人", "机械手", "机械臂", "机器臂", "kuka", "abb", "fanuc", "真空", "吸盘", "伺服"),
        )

    def default_profile(self) -> dict[str, Any]:
        return {opt.key: opt.default for opt in self.capabilities}

    def default_params(self) -> dict[str, Any]:
        return {fld.key: fld.default for fld in self.params}

    def default_hooks(self) -> dict[str, dict[str, Any]]:
        return {slot.key: {} for slot in self.hooks}

    def infer_profile(self, text: str) -> dict[str, Any]:
        low = (text or "").lower()
        profile = self.default_profile()
        if any(k in low for k in ("无盖", "无保护", "无锁紧", "纯光电", "无气缸", "no_dock")):
            profile["has_dock"] = False
        elif any(k in low for k in ("防尘盖", "保护盖", "旋转气缸", "锁紧", "开盖", "dock")):
            profile["has_dock"] = True

        if any(k in low for k in ("双传感", "双检", "有无双", "dual")):
            profile["part_sensor"] = "dual"

        if any(k in low for k in ("无toolid", "无工具id", "无识别", "不识别", "no_tool_id")):
            profile["has_tool_id"] = False
        elif any(k in low for k in ("toolid", "工具id", "工具编号", "编码销", "rfid")):
            profile["has_tool_id"] = True

        if any(k in low for k in ("专属", "专用", "固定工具", "绑定工具")):
            profile["exclusive_slot"] = True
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

    def _provision_devices_and_ports(
        self,
        *,
        cell: dict[str, Any],
        station_doc: dict[str, Any],
        st_id: str,
        st_num: int,
        multi_station: bool,
        profile: dict[str, Any],
        params: dict[str, Any],
        used_dev_ids: set[str] | None = None,
    ) -> dict[str, tuple[str, int]]:
        instances = list(station_doc.get("instances") or [])
        multi_instance = len(instances) > 0
        devices = dict(station_doc.get("devices") or {})
        used_sigs = set((cell.get("signals") or {}).keys())
        dev_ids = used_dev_ids if used_dev_ids is not None else set()

        comp_logic = _ensure_numbered_component(
            cell, f"{st_id}_逻辑仲裁", st_num, preferred_no=TOOL_REST_COMPONENTS["logic"], multi_instance=multi_instance
        )
        comp_sensor = _ensure_numbered_component(
            cell, f"{st_id}_在位传感", st_num, preferred_no=TOOL_REST_COMPONENTS["sensor"], multi_instance=multi_instance
        )
        comp_toolid = _ensure_numbered_component(
            cell, f"{st_id}_ToolID识别", st_num, preferred_no=TOOL_REST_COMPONENTS["tool_id"], multi_instance=multi_instance
        )
        comp_dock = _ensure_numbered_component(
            cell, f"{st_id}_锁紧防尘盖", st_num, preferred_no=TOOL_REST_COMPONENTS["dock"], multi_instance=multi_instance
        )

        def _next_dev_id(iid: str, prefix: str) -> str:
            idx = 1
            while True:
                cand = f"{iid}-{prefix}{idx:02d}"
                if cand not in dev_ids:
                    dev_ids.add(cand)
                    return cand
                idx += 1

        managed_names = ("PartPresent", "PartEmpty", "Dock", "DockCloseSen", "ToolId")
        saved_devs: dict[str, dict[str, Any]] = {}
        saved_inst_devs: dict[str, dict[str, dict[str, Any]]] = {}
        for managed in managed_names:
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

        def _restore_dev_meta(dev_name: str, spec: dict[str, Any]) -> dict[str, Any]:
            old = saved_devs.get(dev_name)
            if not old:
                return spec
            for k in ("device_id", "location", "component", "label"):
                if old.get(k) and not spec.get(k):
                    spec[k] = copy.deepcopy(old[k])
                elif old.get(k) and k in ("device_id", "location"):
                    spec[k] = copy.deepcopy(old[k])
            if isinstance(old.get("params"), dict):
                merged_p = dict(old["params"])
                merged_p.update(dict(spec.get("params") or {}))
                spec["params"] = merged_p
            return spec

        def _restore_inst_meta(iid: str, dev_name: str, prefix: str, inst_loc: str, comp_name: str) -> dict[str, Any]:
            old_idv = saved_inst_devs.get(iid, {}).get(dev_name) or {}
            dev_id = str(old_idv.get("device_id") or "")
            if not dev_id:
                dev_id = _next_dev_id(iid, prefix)
            else:
                dev_ids.add(dev_id)
            return {
                "device_id": dev_id,
                "location": str(old_idv.get("location") or inst_loc),
                "component": str(old_idv.get("component") or comp_name),
            }

        debounce_ms = int(params.get("debounce_ms", 100))
        t_dock_ms = int(params.get("t_dock_ms", 3000))
        sensor_params = {"i_tOnDelay": f"T#{debounce_ms}ms", "i_tOffDelay": f"T#{debounce_ms}ms"}

        # 1. PartPresent sensor (always present)
        present_sig_by_inst: dict[str, str] = {}
        if multi_instance:
            devices["PartPresent"] = _restore_dev_meta("PartPresent", {
                "driver": "digital_sensor",
                "label": "工位在位检测",
                "component": comp_sensor[0],
                "params": sensor_params,
            })
            for inst in instances:
                iid, inum = str(inst["id"]), int(inst["number"])
                sig = _safe_ident(f"{iid}_PartPresent_In", iid, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_sensor[0], label=f"{iid} 工具在位传感", owner_station=None)
                present_sig_by_inst[iid] = sig
                inst.setdefault("io", {})["PartPresent"] = {"i_bRaw": sig}
                inst.setdefault("devices", {})["PartPresent"] = _restore_inst_meta(
                    iid, "PartPresent", "BG", str(inst.get("location") or inst.get("name") or iid), comp_sensor[0]
                )
        else:
            sig = _safe_ident(f"{st_id}_PartPresent_In", st_id, used_sigs)
            _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_sensor[0], label=f"{st_id} 工具在位传感", owner_station=None)
            present_sig_by_inst[st_id] = sig
            devices["PartPresent"] = _restore_dev_meta("PartPresent", {
                "driver": "digital_sensor",
                "label": "工位在位检测",
                "component": comp_sensor[0],
                "params": sensor_params,
                "io": {"i_bRaw": sig},
            })

        # 2. Optional PartEmpty sensor (dual mode)
        if profile.get("part_sensor", "single") == "dual":
            if multi_instance:
                devices["PartEmpty"] = _restore_dev_meta("PartEmpty", {
                    "driver": "digital_sensor",
                    "label": "工位空位检测",
                    "component": comp_sensor[0],
                    "params": sensor_params,
                })
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    sig = _safe_ident(f"{iid}_PartEmpty_In", iid, used_sigs)
                    _ensure_signal(cell, sig, dir_="I", st_num=inum, component=comp_sensor[0], label=f"{iid} 工具空位传感", owner_station=None)
                    inst.setdefault("io", {})["PartEmpty"] = {"i_bRaw": sig}
                    inst.setdefault("devices", {})["PartEmpty"] = _restore_inst_meta(
                        iid, "PartEmpty", "BG", str(inst.get("location") or inst.get("name") or iid), comp_sensor[0]
                    )
            else:
                sig = _safe_ident(f"{st_id}_PartEmpty_In", st_id, used_sigs)
                _ensure_signal(cell, sig, dir_="I", st_num=st_num, component=comp_sensor[0], label=f"{st_id} 工具空位传感", owner_station=None)
                devices["PartEmpty"] = _restore_dev_meta("PartEmpty", {
                    "driver": "digital_sensor",
                    "label": "工位空位检测",
                    "component": comp_sensor[0],
                    "params": sensor_params,
                    "io": {"i_bRaw": sig},
                })

        # 3. Optional Dock / protective cover / locking actuator (FB_AF_Dock) + close limit sensor
        if profile.get("has_dock", True):
            dock_params = {"i_bProtHasFeedback": True, "i_tTimeout": f"T#{t_dock_ms}ms"}
            if multi_instance:
                devices["Dock"] = _restore_dev_meta("Dock", {
                    "driver": "dock",
                    "label": "保护盖与锁紧机构",
                    "component": comp_dock[0],
                    "params": dock_params,
                })
                devices["DockCloseSen"] = _restore_dev_meta("DockCloseSen", {
                    "driver": "digital_sensor",
                    "label": "保护盖关盖锁紧到位",
                    "component": comp_dock[0],
                    "params": sensor_params,
                })
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    owner_inst = iid if (multi_station or len(instances) > 1) else None
                    s_open = _safe_ident(f"{iid}_Dock_AtOpen", iid, used_sigs)
                    s_close = _safe_ident(f"{iid}_Dock_AtClose", iid, used_sigs)
                    q_open = _safe_ident(f"{iid}_Dock_CmdOpen", iid, used_sigs)
                    q_close = _safe_ident(f"{iid}_Dock_CmdClose", iid, used_sigs)
                    _ensure_signal(cell, s_open, dir_="I", st_num=inum, component=comp_dock[0], label=f"{iid} 开盖/解锁到位", owner_station=None)
                    _ensure_signal(cell, s_close, dir_="I", st_num=inum, component=comp_dock[0], label=f"{iid} 关盖/锁紧到位", owner_station=None)
                    _ensure_signal(cell, q_open, dir_="Q", st_num=inum, component=comp_dock[0], label=f"{iid} 开盖/解锁阀", owner_station=owner_inst)
                    _ensure_signal(cell, q_close, dir_="Q", st_num=inum, component=comp_dock[0], label=f"{iid} 关盖/锁紧阀", owner_station=owner_inst)
                    pres_sig = present_sig_by_inst[iid]
                    inst.setdefault("io", {})["Dock"] = {
                        "i_bProtExtPos": s_open,
                        "i_bToolPosA": pres_sig,
                        "i_bToolPosB": pres_sig,
                        "o_qProtExt": q_open,
                        "o_qProtRet": q_close,
                    }
                    inst.setdefault("io", {})["DockCloseSen"] = {"i_bRaw": s_close}
                    inst.setdefault("devices", {})["Dock"] = _restore_inst_meta(
                        iid, "Dock", "DK", str(inst.get("location") or inst.get("name") or iid), comp_dock[0]
                    )
                    inst.setdefault("devices", {})["DockCloseSen"] = _restore_inst_meta(
                        iid, "DockCloseSen", "DC", str(inst.get("location") or inst.get("name") or iid), comp_dock[0]
                    )
            else:
                owner = st_id if multi_station else None
                s_open = _safe_ident(f"{st_id}_Dock_AtOpen", st_id, used_sigs)
                s_close = _safe_ident(f"{st_id}_Dock_AtClose", st_id, used_sigs)
                q_open = _safe_ident(f"{st_id}_Dock_CmdOpen", st_id, used_sigs)
                q_close = _safe_ident(f"{st_id}_Dock_CmdClose", st_id, used_sigs)
                _ensure_signal(cell, s_open, dir_="I", st_num=st_num, component=comp_dock[0], label=f"{st_id} 开盖/解锁到位", owner_station=None)
                _ensure_signal(cell, s_close, dir_="I", st_num=st_num, component=comp_dock[0], label=f"{st_id} 关盖/锁紧到位", owner_station=None)
                _ensure_signal(cell, q_open, dir_="Q", st_num=st_num, component=comp_dock[0], label=f"{st_id} 开盖/解锁阀", owner_station=owner)
                _ensure_signal(cell, q_close, dir_="Q", st_num=st_num, component=comp_dock[0], label=f"{st_id} 关盖/锁紧阀", owner_station=owner)
                pres_sig = present_sig_by_inst[st_id]
                devices["Dock"] = _restore_dev_meta("Dock", {
                    "driver": "dock",
                    "label": "保护盖与锁紧机构",
                    "component": comp_dock[0],
                    "params": dock_params,
                    "io": {
                        "i_bProtExtPos": s_open,
                        "i_bToolPosA": pres_sig,
                        "i_bToolPosB": pres_sig,
                        "o_qProtExt": q_open,
                        "o_qProtRet": q_close,
                    },
                })
                devices["DockCloseSen"] = _restore_dev_meta("DockCloseSen", {
                    "driver": "digital_sensor",
                    "label": "保护盖关盖锁紧到位",
                    "component": comp_dock[0],
                    "params": sensor_params,
                    "io": {"i_bRaw": s_close},
                })

        # 4. Optional hardware ToolID pins (FB_AF_ToolId)
        if profile.get("has_tool_id", True):
            if multi_instance:
                devices["ToolId"] = _restore_dev_meta("ToolId", {"driver": "tool_id_pins", "label": "工具ID编码识别", "component": comp_toolid[0]})
                for inst in instances:
                    iid, inum = str(inst["id"]), int(inst["number"])
                    p1 = _safe_ident(f"{iid}_ToolId_Pin1", iid, used_sigs)
                    p2 = _safe_ident(f"{iid}_ToolId_Pin2", iid, used_sigs)
                    pc = _safe_ident(f"{iid}_ToolId_Clamped", iid, used_sigs)
                    _ensure_signal(cell, p1, dir_="I", st_num=inum, component=comp_toolid[0], label=f"{iid} 工具ID位1", owner_station=None)
                    _ensure_signal(cell, p2, dir_="I", st_num=inum, component=comp_toolid[0], label=f"{iid} 工具ID位2", owner_station=None)
                    _ensure_signal(cell, pc, dir_="I", st_num=inum, component=comp_toolid[0], label=f"{iid} 工具ID选通", owner_station=None)
                    inst.setdefault("io", {})["ToolId"] = {"i_bPin1": p1, "i_bPin2": p2, "i_bClamped": pc}
                    inst.setdefault("devices", {})["ToolId"] = _restore_inst_meta(
                        iid, "ToolId", "ID", str(inst.get("location") or inst.get("name") or iid), comp_toolid[0]
                    )
            else:
                p1 = _safe_ident(f"{st_id}_ToolId_Pin1", st_id, used_sigs)
                p2 = _safe_ident(f"{st_id}_ToolId_Pin2", st_id, used_sigs)
                pc = _safe_ident(f"{st_id}_ToolId_Clamped", st_id, used_sigs)
                _ensure_signal(cell, p1, dir_="I", st_num=st_num, component=comp_toolid[0], label=f"{st_id} 工具ID位1", owner_station=None)
                _ensure_signal(cell, p2, dir_="I", st_num=st_num, component=comp_toolid[0], label=f"{st_id} 工具ID位2", owner_station=None)
                _ensure_signal(cell, pc, dir_="I", st_num=st_num, component=comp_toolid[0], label=f"{st_id} 工具ID选通", owner_station=None)
                devices["ToolId"] = _restore_dev_meta("ToolId", {
                    "driver": "tool_id_pins",
                    "label": "工具ID编码识别",
                    "component": comp_toolid[0],
                    "io": {"i_bPin1": p1, "i_bPin2": p2, "i_bClamped": pc},
                })

        station_doc["devices"] = devices

        # Station variables
        vars_dict = dict(station_doc.get("vars") or {})
        vars_dict["Pending_ToolID"] = "Int"
        vars_dict["Active_Mode"] = "Int"
        vars_dict["PendingTimeoutErrID"] = "DInt"
        vars_dict["ErrStationDInt"] = "DInt"
        vars_dict["ErrCompDInt"] = "DInt"
        vars_dict["ErrProbDInt"] = "DInt"
        station_doc["vars"] = vars_dict

        # Standardized External Ports (Zero Motion Control!)
        ports = dict(station_doc.get("ports") or {})
        std_ports = {
            "Req_Pick": {"direction": "in", "type": "Bool", "category": "command", "label": "外部取工具/物料请求"},
            "Req_Place": {"direction": "in", "type": "Bool", "category": "command", "label": "外部放工具/物料请求"},
            "Req_ToolID": {"direction": "in", "type": "Int", "category": "data", "label": "请求目标工具ID"},
            "Op_Done": {"direction": "in", "type": "Bool", "category": "feedback", "label": "外部取放完成且已撤离"},
            "Reset": {"direction": "in", "type": "Bool", "category": "command", "label": "工位外部故障复位"},
            "Allow_Pick": {"direction": "out", "type": "Bool", "category": "feedback", "label": "满足取条件允许取"},
            "Allow_Place": {"direction": "out", "type": "Bool", "category": "feedback", "label": "满足放条件允许放"},
            "Done": {"direction": "out", "type": "Bool", "category": "feedback", "label": "本周期工位收尾完成"},
            "Ready": {"direction": "out", "type": "Bool", "category": "feedback", "label": "工位空闲就绪"},
            "Present": {"direction": "out", "type": "Bool", "category": "feedback", "label": "当前工位在位状态"},
            "Current_ToolID": {"direction": "out", "type": "Int", "category": "data", "label": "当前工位工具ID"},
            "ErrorID": {"direction": "out", "type": "DInt", "category": "feedback", "label": "DInt三段故障码(SS_CC_PP)"},
        }
        for pname, pspec in std_ports.items():
            ports[pname] = pspec
        station_doc["ports"] = ports

        return {
            "logic": comp_logic,
            "sensor": comp_sensor,
            "tool_id": comp_toolid,
            "dock": comp_dock,
        }

    def _prune_removed_signals(self, cell: dict[str, Any], st_id: str, inst_ids: list[str], profile: dict[str, Any]) -> None:
        sigs = cell.get("signals") or {}
        prefixes = {st_id, *inst_ids}
        for k in list(sigs.keys()):
            if profile.get("part_sensor", "single") != "dual" and any(k.startswith(f"{px}_PartEmpty_") for px in prefixes):
                sigs.pop(k, None)
            if not profile.get("has_dock", True) and any(k.startswith(f"{px}_Dock_") for px in prefixes):
                sigs.pop(k, None)
            if not profile.get("has_tool_id", True) and any(k.startswith(f"{px}_ToolId_") for px in prefixes):
                sigs.pop(k, None)

    def _build_steps(
        self,
        *,
        profile: dict[str, Any],
        params: dict[str, Any],
        hooks: dict[str, dict[str, Any]],
        comps: dict[str, tuple[str, int]],
        st_num: int,
        multi_instance: bool,
        base_step: int = 0,
        include_fault: bool = True,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        has_dock = bool(profile.get("has_dock", True))
        dual_sensor = profile.get("part_sensor", "single") == "dual"
        has_tool_id = bool(profile.get("has_tool_id", True))
        exclusive_slot = bool(profile.get("exclusive_slot", False))

        bound_tool_id = int(params.get("bound_tool_id", 0) or 0)
        init_tool_id = int(params.get("init_tool_id", 0) or 0)
        debounce_ms = int(params.get("debounce_ms", 100))
        t_dock_ms = int(params.get("t_dock_ms", 3000))
        t_handover_ms = int(params.get("t_handover_ms", 10000))
        t_settle_ms = int(params.get("t_settle_ms", 150))

        comp_logic, no_logic = comps["logic"]
        comp_sensor, no_sensor = comps["sensor"]
        comp_toolid, no_toolid = comps["tool_id"]
        comp_dock, no_dock = comps["dock"]

        def _err_stmts(comp_no: int, problem_no: int) -> list[dict[str, Any]]:
            if multi_instance:
                return []
            return [{"set": "Port.ErrorID", "value": format_tool_rest_error_id(st_num, comp_no, problem_no)}]

        def _pending_err_val(comp_no: int, problem_no: int) -> int | str:
            if multi_instance:
                return 0
            return format_tool_rest_error_id(st_num, comp_no, problem_no)

        def _safe_outputs_do() -> list[dict[str, Any]]:
            return [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "Port.Allow_Place", "value": False},
                {"set": "Port.Ready", "value": False},
                {"set": "Port.Done", "value": False},
                {"set": "Active_Mode", "value": 0},
            ]

        def _fault_handler(if_expr: str, comp_name: str, comp_no: int, problem_name: str, problem_no: int) -> dict[str, Any]:
            return {
                "if": if_expr,
                "do": [*_safe_outputs_do(), *_err_stmts(comp_no, problem_no)],
                "alarm": {"component": comp_name, "problem": problem_name},
            }

        dual_conflict_expr = "(PartPresent.Active AND PartEmpty.Active) OR (NOT PartPresent.Active AND NOT PartEmpty.Active)"
        dual_consistent_expr = "((PartPresent.Active AND NOT PartEmpty.Active) OR (NOT PartPresent.Active AND PartEmpty.Active))"
        present_true = "PartPresent.Active AND NOT PartEmpty.Active" if dual_sensor else "PartPresent.Active"
        empty_true = "NOT PartPresent.Active AND PartEmpty.Active" if dual_sensor else "NOT PartPresent.Active"

        pre_extra = str((hooks.get("on_pre_arbitrate") or {}).get("extra_wait") or "")
        pick_note = str((hooks.get("on_pick_custom") or {}).get("note") or "")
        place_note = str((hooks.get("on_place_custom") or {}).get("note") or "")

        # Step +0: S00 自检与待机常闭闭锁 (LOCKED)
        s00_do: list[dict[str, Any]] = [
            *_safe_outputs_do(),
            {"set": "Pending_ToolID", "value": 0},
            {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_dock if has_dock else no_sensor, 1 if has_dock else 10)},
            {"set": "Port.ErrorID", "value": 0},
        ]
        if has_dock:
            s00_do.append({"call": "Dock.Close"})
        s00_wait_parts = ["Dock.Closed", "DockCloseSen.Active"] if has_dock else []
        if dual_sensor:
            s00_wait_parts.append(dual_consistent_expr)
        s00_wait = " AND ".join(s00_wait_parts) if s00_wait_parts else "TRUE"

        s00: dict[str, Any] = {
            "step": base_step + 0,
            "name": "工位自检与常闭待命",
            "requirement": "撤销允许输出，校验传感稳态" + ("并保持防尘盖/锁紧缸常闭" if has_dock else ""),
            "do": s00_do,
            "then": [{"set": "PendingTimeoutErrID", "value": 0}],
            "wait": s00_wait,
            "stable_ms": debounce_ms,
            "next": base_step + 5,
        }
        if has_dock or dual_sensor:
            s00["timeout_ms"] = t_dock_ms if has_dock else max(debounce_ms * 5, 2000)
            s00["on_timeout"] = {
                "alarm": {
                    "component": comp_dock if has_dock else comp_sensor,
                    "problem": "动作超时" if has_dock else "传感器互斥异常",
                }
            }

        # Step +5: S05 稳态监听与严格互斥仲裁 (LOCKED)
        s05_do: list[dict[str, Any]] = [
            {"set": "Port.Allow_Pick", "value": False},
            {"set": "Port.Allow_Place", "value": False},
            {"set": "Port.Done", "value": False},
            {"set": "Port.Ready", "value": True},
            {"set": "Active_Mode", "value": 0},
            {"if": "PartPresent.Active", "do": [{"set": "Port.Present", "value": True}]},
            {"if": "NOT PartPresent.Active", "do": [{"set": "Port.Present", "value": False}, {"set": "Port.Current_ToolID", "value": 0}]},
        ]
        if has_tool_id:
            s05_do.append({"if": "PartPresent.Active AND ToolId.Valid", "do": [{"set": "Port.Current_ToolID", "value": "ToolId.ToolNo"}]})
            s05_do.append({"if": "PartPresent.Active AND NOT ToolId.Valid", "do": [{"set": "Port.Current_ToolID", "value": 0}]})
        elif init_tool_id > 0 or bound_tool_id > 0:
            fallback_tid = init_tool_id if init_tool_id > 0 else bound_tool_id
            s05_do.append(
                {
                    "if": "PartPresent.Active AND (Port.Current_ToolID <= 0)",
                    "do": [{"set": "Port.Current_ToolID", "value": fallback_tid}],
                }
            )

        s05_when: list[dict[str, Any]] = []
        if dual_sensor:
            s05_when.append(_fault_handler(dual_conflict_expr, comp_sensor, no_sensor, "传感器互斥异常", 10))
        if has_dock:
            s05_when.append(_fault_handler("NOT Dock.Closed OR NOT DockCloseSen.Active", comp_dock, no_dock, "状态不一致", 2))

        # Re-sync Present / Current_ToolID if idle state changes cleanly before a request
        s05_when.append(
            {
                "if": "(Port.Present AND NOT PartPresent.Active) OR (NOT Port.Present AND PartPresent.Active)",
                "goto": base_step + 0,
            }
        )
        if has_tool_id:
            s05_when.append(
                {
                    "if": "PartPresent.Active AND ToolId.Valid AND (Port.Current_ToolID <> ToolId.ToolNo)",
                    "goto": base_step + 0,
                }
            )
            s05_when.append(
                {
                    "if": "PartPresent.Active AND NOT ToolId.Valid AND (Port.Current_ToolID <> 0)",
                    "do": [{"set": "Port.Current_ToolID", "value": 0}],
                    "goto": base_step + 0,
                }
            )

        # Strict Mutual Exclusion & Input Validation
        s05_when.append(_fault_handler("Port.Req_Pick AND Port.Req_Place", comp_logic, no_logic, "请求互斥冲突", 21))
        s05_when.append(_fault_handler("(Port.Req_Pick OR Port.Req_Place) AND (Port.Req_ToolID <= 0)", comp_logic, no_logic, "数据非法", 7))

        # Pick arbitration
        s05_when.append(_fault_handler("Port.Req_Pick AND NOT Port.Present", comp_logic, no_logic, "空位禁取", 22))
        s05_when.append(
            _fault_handler(
                "Port.Req_Pick AND Port.Present AND (Port.Current_ToolID <> Port.Req_ToolID)",
                comp_toolid,
                no_toolid,
                "识别不符",
                3,
            )
        )
        s05_when.append(
            {
                "if": _clean_cond("Port.Req_Pick AND Port.Present AND (Port.Current_ToolID = Port.Req_ToolID)", pre_extra),
                "do": [
                    {"set": "Port.Ready", "value": False},
                    {"set": "Active_Mode", "value": 1},
                    {"set": "Pending_ToolID", "value": "Port.Req_ToolID"},
                ],
                "goto": base_step + 10,
            }
        )

        # Place arbitration
        s05_when.append(_fault_handler("Port.Req_Place AND Port.Present", comp_logic, no_logic, "满位禁放", 23))
        if exclusive_slot:
            if bound_tool_id > 0:
                s05_when.append(
                    _fault_handler(
                        f"Port.Req_Place AND NOT Port.Present AND (Port.Req_ToolID <> {bound_tool_id})",
                        comp_logic,
                        no_logic,
                        "专属工位禁放",
                        24,
                    )
                )
            else:
                s05_when.append(
                    _fault_handler(
                        "Port.Req_Place AND NOT Port.Present",
                        comp_logic,
                        no_logic,
                        "专属工位禁放",
                        24,
                    )
                )
        s05_when.append(
            {
                "if": _clean_cond("Port.Req_Place AND NOT Port.Present", pre_extra),
                "do": [
                    {"set": "Port.Ready", "value": False},
                    {"set": "Active_Mode", "value": 2},
                    {"set": "Pending_ToolID", "value": "Port.Req_ToolID"},
                ],
                "goto": base_step + 50,
            }
        )

        s05: dict[str, Any] = {
            "step": base_step + 5,
            "name": "稳态就绪与取放互斥仲裁",
            "requirement": "校验 Req_Pick/Req_Place 互斥与 ToolID 合规性；不满足则双禁并输出对应 ErrorID",
            "do": s05_do,
            "when": s05_when,
        }

        # ---------------- PICK BRANCH: S10 -> S20 -> S30 -> S40 ----------------
        s10_do: list[dict[str, Any]] = [
            {"set": "Port.Allow_Pick", "value": False},
            {"set": "Port.Allow_Place", "value": False},
            {"set": "Port.Ready", "value": False},
            {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_dock, 1) if has_dock else 0},
        ]
        if has_dock:
            s10_do.append({"call": "Dock.Open"})
        s10: dict[str, Any] = {
            "step": base_step + 10,
            "name": "取前解锁开盖准备" if has_dock else "取条件确认直通",
            "requirement": "收到合法取请求后打开工位防尘盖/解锁定位" if has_dock else "无机械机构，确认取请求持续有效后直通",
            "do": s10_do,
            "when": [
                _fault_handler("Port.Req_Place", comp_logic, no_logic, "请求互斥冲突", 21),
                {"if": "NOT Port.Req_Pick", "do": _safe_outputs_do(), "goto": base_step + 0},
            ],
            "then": [{"set": "PendingTimeoutErrID", "value": 0}],
            "wait": "Dock.Opened" if has_dock else "TRUE",
            "next": base_step + 20,
        }
        if has_dock:
            s10["timeout_ms"] = t_dock_ms
            s10["on_timeout"] = {"alarm": {"component": comp_dock, "problem": "动作超时"}}

        s20_req = "置位 Allow_Pick=1 并锁定 Allow_Place=0，等待外部取走且 Op_Done=1"
        if pick_note:
            s20_req += f"；工艺备注：{pick_note}"
        s20: dict[str, Any] = {
            "step": base_step + 20,
            "name": "允许取输出与取走监督",
            "requirement": s20_req,
            "do": [
                {"set": "Port.Allow_Place", "value": False},
                {"set": "Port.Allow_Pick", "value": True},
                {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_logic, 25)},
            ],
            "when": [
                _fault_handler("Port.Req_Place", comp_logic, no_logic, "请求互斥冲突", 21),
                {"if": "NOT Port.Req_Pick AND PartPresent.Active", "do": _safe_outputs_do(), "goto": base_step + 0},
                _fault_handler("NOT Port.Req_Pick AND NOT PartPresent.Active", comp_logic, no_logic, "交接异常中断", 26),
            ],
            "then": [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "PendingTimeoutErrID", "value": 0},
            ],
            "wait": f"({empty_true}) AND Port.Op_Done",
            "stable_ms": t_settle_ms,
            "timeout_ms": t_handover_ms,
            "on_timeout": {"alarm": {"component": comp_logic, "problem": "交接超时"}},
            "next": base_step + 30,
        }

        s30_do: list[dict[str, Any]] = [
            {"set": "Port.Allow_Pick", "value": False},
            {"set": "Port.Allow_Place", "value": False},
            {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_dock if has_dock else no_sensor, 1 if has_dock else 2)},
        ]
        if has_dock:
            s30_do.append({"call": "Dock.Close"})
        s30_wait = f"Dock.Closed AND DockCloseSen.Active AND ({empty_true})" if has_dock else empty_true
        s30: dict[str, Any] = {
            "step": base_step + 30,
            "name": "取后关盖锁紧与空位复核" if has_dock else "取后空位复核",
            "requirement": "外部撤离后关盖锁紧并复核工位为空，清零 Current_ToolID" if has_dock else "复核工位已清空并清零 Current_ToolID",
            "do": s30_do,
            "when": [
                _fault_handler("Port.Req_Place", comp_logic, no_logic, "请求互斥冲突", 21),
                _fault_handler("PartPresent.Active", comp_sensor, no_sensor, "状态不一致", 2),
            ],
            "then": [
                {"set": "Port.Present", "value": False},
                {"set": "Port.Current_ToolID", "value": 0},
                {"set": "Port.Done", "value": True},
                {"set": "PendingTimeoutErrID", "value": 0},
            ],
            "wait": s30_wait,
            "timeout_ms": max(t_dock_ms, 2000),
            "on_timeout": {
                "alarm": {
                    "component": comp_dock if has_dock else comp_sensor,
                    "problem": "动作超时" if has_dock else "状态不一致",
                }
            },
            "next": base_step + 40,
        }

        s40: dict[str, Any] = {
            "step": base_step + 40,
            "name": "取周期完成等待撤回请求",
            "requirement": "输出 Done=1，等待外部撤销 Req_Pick 与 Op_Done 后返回常闭待机",
            "do": [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "Port.Allow_Place", "value": False},
            ],
            "when": [
                _fault_handler("Port.Req_Place", comp_logic, no_logic, "请求互斥冲突", 21),
            ],
            "then": [{"set": "Port.Done", "value": False}],
            "wait": "NOT Port.Req_Pick AND NOT Port.Op_Done",
            "next": base_step + 0,
        }

        # ---------------- PLACE BRANCH: S50 -> S60 -> S70 -> S80 ----------------
        s50_do: list[dict[str, Any]] = [
            {"set": "Port.Allow_Pick", "value": False},
            {"set": "Port.Allow_Place", "value": False},
            {"set": "Port.Ready", "value": False},
            {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_dock, 1) if has_dock else 0},
        ]
        if has_dock:
            s50_do.append({"call": "Dock.Open"})
        s50: dict[str, Any] = {
            "step": base_step + 50,
            "name": "放前解锁开盖准备" if has_dock else "放条件确认直通",
            "requirement": "收到合法放请求后打开工位防尘盖/解锁定位" if has_dock else "无机械机构，确认放请求持续有效后直通",
            "do": s50_do,
            "when": [
                _fault_handler("Port.Req_Pick", comp_logic, no_logic, "请求互斥冲突", 21),
                {"if": "NOT Port.Req_Place", "do": _safe_outputs_do(), "goto": base_step + 0},
            ],
            "then": [{"set": "PendingTimeoutErrID", "value": 0}],
            "wait": "Dock.Opened" if has_dock else "TRUE",
            "next": base_step + 60,
        }
        if has_dock:
            s50["timeout_ms"] = t_dock_ms
            s50["on_timeout"] = {"alarm": {"component": comp_dock, "problem": "动作超时"}}

        s60_req = "置位 Allow_Place=1 并锁定 Allow_Pick=0，等待外部放入且 Op_Done=1"
        if place_note:
            s60_req += f"；工艺备注：{place_note}"
        s60: dict[str, Any] = {
            "step": base_step + 60,
            "name": "允许放输出与放入监督",
            "requirement": s60_req,
            "do": [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "Port.Allow_Place", "value": True},
                {"set": "PendingTimeoutErrID", "value": _pending_err_val(no_logic, 25)},
            ],
            "when": [
                _fault_handler("Port.Req_Pick", comp_logic, no_logic, "请求互斥冲突", 21),
                {"if": "NOT Port.Req_Place AND NOT PartPresent.Active", "do": _safe_outputs_do(), "goto": base_step + 0},
                _fault_handler("NOT Port.Req_Place AND PartPresent.Active", comp_logic, no_logic, "交接异常中断", 26),
            ],
            "then": [
                {"set": "Port.Allow_Place", "value": False},
                {"set": "PendingTimeoutErrID", "value": 0},
            ],
            "wait": f"({present_true}) AND Port.Op_Done",
            "stable_ms": t_settle_ms,
            "timeout_ms": t_handover_ms,
            "on_timeout": {"alarm": {"component": comp_logic, "problem": "交接超时"}},
            "next": base_step + 70,
        }

        s70_do: list[dict[str, Any]] = [
            {"set": "Port.Allow_Pick", "value": False},
            {"set": "Port.Allow_Place", "value": False},
            {
                "set": "PendingTimeoutErrID",
                "value": _pending_err_val(no_dock if has_dock else (no_toolid if has_tool_id else no_sensor), 1 if has_dock else (3 if has_tool_id else 2)),
            },
        ]
        if has_dock:
            s70_do.append({"call": "Dock.Close"})
        s70_when: list[dict[str, Any]] = [
            _fault_handler("Port.Req_Pick", comp_logic, no_logic, "请求互斥冲突", 21),
            _fault_handler("NOT PartPresent.Active", comp_sensor, no_sensor, "掉料报警", 9),
        ]
        s70_wait_parts = [f"({present_true})"]
        if has_dock:
            s70_wait_parts.extend(["Dock.Closed", "DockCloseSen.Active"])
        if has_tool_id:
            s70_when.append(
                _fault_handler(
                    "ToolId.Valid AND (ToolId.ToolNo <> Pending_ToolID)",
                    comp_toolid,
                    no_toolid,
                    "识别不符",
                    3,
                )
            )
            s70_wait_parts.append("ToolId.Valid AND (ToolId.ToolNo = Pending_ToolID)")

        s70: dict[str, Any] = {
            "step": base_step + 70,
            "name": "放后关盖锁紧与ID复核" if (has_dock or has_tool_id) else "放后在位复核",
            "requirement": "关盖锁紧并复核在位及实测 ToolID 与请求一致，登记 Current_ToolID",
            "do": s70_do,
            "when": s70_when,
            "then": [
                {"set": "Port.Present", "value": True},
                {"set": "Port.Current_ToolID", "value": "Pending_ToolID"},
                {"set": "Port.Done", "value": True},
                {"set": "PendingTimeoutErrID", "value": 0},
            ],
            "wait": " AND ".join(s70_wait_parts),
            "timeout_ms": max(t_dock_ms, 2000),
            "on_timeout": {
                "alarm": {
                    "component": comp_dock if has_dock else (comp_toolid if has_tool_id else comp_sensor),
                    "problem": "动作超时" if has_dock else ("识别不符" if has_tool_id else "状态不一致"),
                }
            },
            "next": base_step + 80,
        }

        s80: dict[str, Any] = {
            "step": base_step + 80,
            "name": "放周期完成等待撤回请求",
            "requirement": "输出 Done=1，等待外部撤销 Req_Place 与 Op_Done 后返回常闭待机",
            "do": [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "Port.Allow_Place", "value": False},
            ],
            "when": [
                _fault_handler("Port.Req_Pick", comp_logic, no_logic, "请求互斥冲突", 21),
            ],
            "then": [{"set": "Port.Done", "value": False}],
            "wait": "NOT Port.Req_Place AND NOT Port.Op_Done",
            "next": base_step + 0,
        }

        steps = [s00, s05, s10, s20, s30, s40, s50, s60, s70, s80]
        if include_fault:
            s999: dict[str, Any] = {
                "step": 999,
                "name": "安全故障锁定与复位",
                "requirement": "强制清零 Allow_Pick/Allow_Place/Ready，按 DInt SS_CC_PP 输出 ErrorID，等复位后回待机自检",
                "do": [
                    *_safe_outputs_do(),
                    {
                        "if": "(Port.ErrorID = 0) AND (PendingTimeoutErrID > 0)",
                        "do": [{"set": "Port.ErrorID", "value": "PendingTimeoutErrID"}],
                    },
                ],
                "when": [
                    {
                        "if": "(Host.Reset OR Port.Reset) AND NOT Alarm.Active",
                        "do": [
                            {"set": "Port.ErrorID", "value": 0},
                            {"set": "PendingTimeoutErrID", "value": 0},
                        ],
                        "goto": 0,
                    },
                    {
                        "if": "Alarm.Active",
                        "do": [
                            {"set": "ErrStationDInt", "value": "Alarm.Station"},
                            {"set": "ErrCompDInt", "value": "Alarm.Component"},
                            {"set": "ErrProbDInt", "value": "Alarm.Problem"},
                            {"set": "Port.ErrorID", "value": "(ErrStationDInt * 10000) + (ErrCompDInt * 100) + ErrProbDInt"},
                        ],
                    },
                ],
            }
            steps.append(s999)

        locked = [base_step + 0, base_step + 5, base_step + 20, base_step + 30, base_step + 60, base_step + 70]
        if include_fault:
            locked.append(999)
        return steps, locked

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
        dummy_comps = {
            "logic": ("Logic", TOOL_REST_COMPONENTS["logic"]),
            "sensor": ("Sensor", TOOL_REST_COMPONENTS["sensor"]),
            "tool_id": ("ToolId", TOOL_REST_COMPONENTS["tool_id"]),
            "dock": ("Dock", TOOL_REST_COMPONENTS["dock"]),
        }
        steps, locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=self.default_hooks(),
            comps=dummy_comps,
            st_num=1,
            multi_instance=False,
        )
        station_io = (
            1
            + (1 if eff_profile.get("part_sensor", "single") == "dual" else 0)
            + (4 if eff_profile.get("has_dock", True) else 0)
            + (3 if eff_profile.get("has_tool_id", True) else 0)
        )
        return {
            "template_id": self.id,
            "template_name": self.name,
            "short_badge": self.short_badge,
            "version": self.version,
            "name": (name or "").strip() or "工具休息工位",
            "mode": "attach_existing" if mode == "attach_existing" else "station_only",
            "profile": eff_profile,
            "params": eff_params,
            "locked_steps": locked,
            "station_io_count": station_io,
            "hand_io_count": 0,
            "handshake_ports": 12,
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

    def _wire_tool_rest_interface(
        self,
        out_files: dict[str, str],
        cell: dict[str, Any],
        station_doc: dict[str, Any],
        target_instances: list[str],
        *,
        create_if_missing: bool = True,
        wire_steps: bool = False,
    ) -> bool:
        """Wire station external Req/ToolID/Op_Done/Allow/ErrorID ports to a process caller node."""
        if not target_instances:
            return False
        sched_path = ""
        sched_doc: dict[str, Any] | None = None
        used_ids: set[str] = set()
        for path, raw in sorted(out_files.items()):
            if not path.startswith("stations/") or not path.endswith(".yaml"):
                continue
            doc = yaml.safe_load(raw)
            if not isinstance(doc, dict):
                continue
            if doc.get("station"):
                used_ids.add(str(doc["station"]))
            if not sched_doc and doc.get("role") == "process":
                sched_path = path
                sched_doc = doc

        if sched_doc is None and not create_if_missing:
            return False

        used_nums = {int(n) for n in (cell.get("stations") or {}).keys()}
        created_sched = False
        if sched_doc is None:
            sched_id = "ST00" if "ST00" not in used_ids else _alloc_station_id("ST", 10, used_ids)
            sched_num = 0 if 0 not in used_nums else _alloc_station_number(10, used_nums)
            cell.setdefault("stations", {})[sched_num] = "单元调度与外部接口"
            sched_path = f"stations/{sched_id}.yaml"
            sched_doc = {
                "schema": "station/1",
                "station": sched_id,
                "number": sched_num,
                "name": "单元调度与外部接口",
                "region": "R1",
                "role": "process",
                "ports": {},
                "steps": [{"step": 0, "name": "调度待命", "when": []}],
                "initial_step": 0,
                "fault_step": 999,
            }
            created_sched = True
        else:
            sched_id = str(sched_doc["station"])

        st_ports = station_doc.get("ports") or {}
        sched_ports = sched_doc.setdefault("ports", {})
        links = cell.setdefault("links", {})
        linked_targets = {str(spec.get("target")) for spec in links.values() if isinstance(spec, dict) and spec.get("target")}

        port_roles = {
            "Req_Pick": "request",
            "Req_Place": "request",
            "Req_ToolID": "data",
            "Op_Done": "request",
            "Reset": "request",
            "Allow_Pick": "ack",
            "Allow_Place": "ack",
            "Done": "ack",
            "Ready": "ack",
            "Present": "data",
            "Current_ToolID": "data",
            "ErrorID": "data",
        }
        handshakes = cell.setdefault("handshakes", {})
        for inst_id in target_instances:
            rel = f"工具取放接口_{inst_id}"
            for pname, pspec in st_ports.items():
                if not isinstance(pspec, dict):
                    continue
                direction = str(pspec.get("direction") or "in")
                ptype = str(pspec.get("type") or "Bool")
                pcat = pspec.get("category")
                plabel = str(pspec.get("label") or pname)
                peer_port = f"{inst_id}_{pname}"
                role = port_roles.get(pname, "data")
                if direction == "in":
                    pspec.pop("optional", None)
                    target_ep = f"{inst_id}.{pname}"
                    if target_ep in linked_targets:
                        continue
                    sched_ports.setdefault(
                        peer_port,
                        {
                            "direction": "out",
                            "type": ptype,
                            **({"category": pcat} if pcat else {}),
                            "label": f"{inst_id} {plabel}",
                        },
                    )
                    _upsert_link(
                        links,
                        f"L_Rest_{inst_id}_{pname}",
                        source=f"{sched_id}.{peer_port}",
                        target=target_ep,
                        relation=rel,
                        role=role,
                    )
                else:
                    sched_ports.setdefault(
                        peer_port,
                        {
                            "direction": "in",
                            "type": ptype,
                            **({"category": pcat} if pcat else {}),
                            "label": f"{inst_id} {plabel}",
                        },
                    )
                    _upsert_link(
                        links,
                        f"L_Rest_{inst_id}_{pname}",
                        source=f"{inst_id}.{pname}",
                        target=f"{sched_id}.{peer_port}",
                        relation=rel,
                        role=role,
                    )
            if wire_steps:
                handshakes[f"HS_Rest_{inst_id}_Op"] = {
                    "relation": rel,
                    "request": f"L_Rest_{inst_id}_Op_Done",
                    "ack": f"L_Rest_{inst_id}_Done",
                }

        if wire_steps:
            cur_steps = list(sched_doc.get("steps") or [])
            used_nos = {int(s["step"]) for s in cur_steps if isinstance(s, dict) and "step" in s}
            if created_sched or (len(cur_steps) == 1 and cur_steps[0].get("wait") == "FALSE"):
                cur_steps = [{"step": 0, "name": "调度待命", "when": []}]
                used_nos = {0}
            s0 = next((s for s in cur_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
            if s0 is None:
                s0 = {"step": 0, "name": "调度待命", "when": []}
                cur_steps.insert(0, s0)
                used_nos.add(0)
            s0_when = list(s0.get("when") or [])
            s0_do = list(s0.get("do") or [])

            def _alloc_step(start: int) -> int:
                cand = start
                while cand in used_nos or cand == 999:
                    cand += 1
                used_nos.add(cand)
                return cand

            for idx_i, inst_id in enumerate(target_instances):
                base_n = 10 + idx_i * 20
                p_req = _alloc_step(base_n)
                p_done = _alloc_step(p_req + 1)
                p_clr = _alloc_step(p_done + 1)
                pl_req = _alloc_step(base_n + 10)
                pl_done = _alloc_step(pl_req + 1)
                pl_clr = _alloc_step(pl_done + 1)
                s0_do.extend([
                    {"set": f"Port.{inst_id}_Req_Pick", "value": False},
                    {"set": f"Port.{inst_id}_Req_Place", "value": False},
                    {"set": f"Port.{inst_id}_Op_Done", "value": False},
                ])
                s0_when.append({
                    "if": f"Host.Start AND Port.{inst_id}_Ready AND Port.{inst_id}_Present",
                    "goto": p_req,
                })
                s0_when.append({
                    "if": f"Host.Start AND Port.{inst_id}_Ready AND NOT Port.{inst_id}_Present",
                    "goto": pl_req,
                })
                cur_steps.extend([
                    {
                        "step": p_req,
                        "name": f"调度 {inst_id} 请求取工具",
                        "do": [
                            {"set": f"Port.{inst_id}_Req_ToolID", "value": 1},
                            {"set": f"Port.{inst_id}_Req_Place", "value": False},
                            {"set": f"Port.{inst_id}_Req_Pick", "value": True},
                        ],
                        "wait": f"Port.{inst_id}_Allow_Pick",
                        "next": p_done,
                    },
                    {
                        "step": p_done,
                        "name": f"调度 {inst_id} 通知取完成",
                        "do": [{"set": f"Port.{inst_id}_Op_Done", "value": True}],
                        "wait": f"Port.{inst_id}_Done",
                        "then": [
                            {"set": f"Port.{inst_id}_Req_Pick", "value": False},
                            {"set": f"Port.{inst_id}_Op_Done", "value": False},
                        ],
                        "next": p_clr,
                    },
                    {
                        "step": p_clr,
                        "name": f"调度 {inst_id} 等待取收尾清零",
                        "wait": f"NOT Port.{inst_id}_Done",
                        "next": 0,
                    },
                    {
                        "step": pl_req,
                        "name": f"调度 {inst_id} 请求放工具",
                        "do": [
                            {"set": f"Port.{inst_id}_Req_ToolID", "value": 1},
                            {"set": f"Port.{inst_id}_Req_Pick", "value": False},
                            {"set": f"Port.{inst_id}_Req_Place", "value": True},
                        ],
                        "wait": f"Port.{inst_id}_Allow_Place",
                        "next": pl_done,
                    },
                    {
                        "step": pl_done,
                        "name": f"调度 {inst_id} 通知放完成",
                        "do": [{"set": f"Port.{inst_id}_Op_Done", "value": True}],
                        "wait": f"Port.{inst_id}_Done",
                        "then": [
                            {"set": f"Port.{inst_id}_Req_Place", "value": False},
                            {"set": f"Port.{inst_id}_Op_Done", "value": False},
                        ],
                        "next": pl_clr,
                    },
                    {
                        "step": pl_clr,
                        "name": f"调度 {inst_id} 等待放收尾清零",
                        "wait": f"NOT Port.{inst_id}_Done",
                        "next": 0,
                    },
                ])
            s0["do"] = s0_do
            s0["when"] = s0_when
            if not any(isinstance(s, dict) and int(s.get("step", -1)) == 999 for s in cur_steps):
                cur_steps.append({
                    "step": 999,
                    "name": "安全故障与复位",
                    "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
                })
            sched_doc["steps"] = sorted(cur_steps, key=lambda item: int(item["step"]))

        out_files[sched_path] = yaml.safe_dump(sched_doc, allow_unicode=True, sort_keys=False)
        return True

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
        del hand_station  # Pure station template never drives hand/motion
        out_files = dict(files)
        if not out_files or "af-driver-registry.yaml" not in out_files:
            out_files["af-driver-registry.yaml"] = _default_registry_text()

        cell = yaml.safe_load(out_files["cell.yaml"]) if "cell.yaml" in out_files else _base_cell(project_name)
        problems = cell.setdefault("problems", {})
        for k, v in TOOL_REST_PROBLEMS.items():
            problems.setdefault(k, v)

        eff_profile = _merge_profile(self.default_profile(), profile)
        eff_params = _merge_params(self.default_params(), params)
        eff_hooks = _merge_hooks(self.default_hooks(), hooks)
        st_label = (name or "").strip() or "工具休息工位"

        if mode == "attach_existing":
            ws = Workspace.from_files(out_files)
            target_sid = station_id.strip()
            if not target_sid or target_sid not in ws.station_files:
                raise SpecError(f"工站 {target_sid or '(未指定)'} 不存在", code="dangling_ref")
            st_path = ws.station_files[target_sid]
            st_doc = yaml.safe_load(out_files[st_path])
            if st_doc.get("role") == "process":
                raise SpecError("调度节点不支持挂载工具休息/取放工位模板，请选择物理工位", code="invalid_request", station=target_sid)
            existing_nodes = list(st_doc.get("flow_nodes") or [])
            if any(isinstance(n, dict) and n.get("template") == self.id and not n.get("detached") for n in existing_nodes):
                raise SpecError(f"工站 {target_sid} 已挂载 {self.short_badge}", code="invalid_request", station=target_sid)

            st_key = str(st_doc["station"])
            st_num = int(st_doc["number"])
            multi_instance = bool(st_doc.get("instances"))
            comps = self._provision_devices_and_ports(
                cell=cell,
                station_doc=st_doc,
                st_id=st_key,
                st_num=st_num,
                multi_station=True,
                profile=eff_profile,
                params=eff_params,
            )
            base_step = _find_free_seq_base(st_doc)
            rest_steps, locked = self._build_steps(
                profile=eff_profile,
                params=eff_params,
                hooks=eff_hooks,
                comps=comps,
                st_num=st_num,
                multi_instance=multi_instance,
                base_step=base_step,
                include_fault=False,
            )
            cur_steps = list(st_doc.get("steps") or [])
            s0 = next((s for s in cur_steps if isinstance(s, dict) and int(s.get("step", -1)) == 0), None)
            if s0 is None:
                s0 = {"step": 0, "name": "待命分流", "when": []}
                cur_steps.insert(0, s0)
            s0.setdefault("when", []).append({"if": "Port.Req_Pick OR Port.Req_Place", "goto": base_step})
            # Ensure fault step (999) clears Rest outputs, computes ErrorID, and accepts Port.Reset
            fault_no = int(st_doc.get("fault_step", 999))
            s_fault = next((s for s in cur_steps if isinstance(s, dict) and int(s.get("step", -1)) == fault_no), None)
            safe_clear_do = [
                {"set": "Port.Allow_Pick", "value": False},
                {"set": "Port.Allow_Place", "value": False},
                {"set": "Port.Ready", "value": False},
                {"set": "Port.Done", "value": False},
                {"set": "Active_Mode", "value": 0},
                {
                    "if": "(Port.ErrorID = 0) AND (PendingTimeoutErrID > 0)",
                    "do": [{"set": "Port.ErrorID", "value": "PendingTimeoutErrID"}],
                },
            ]
            reset_when = {
                "if": "(Host.Reset OR Port.Reset) AND NOT Alarm.Active",
                "do": [
                    {"set": "Port.ErrorID", "value": 0},
                    {"set": "PendingTimeoutErrID", "value": 0},
                ],
                "goto": 0,
            }
            alarm_err_when = {
                "if": "Alarm.Active",
                "do": [
                    {"set": "ErrStationDInt", "value": "Alarm.Station"},
                    {"set": "ErrCompDInt", "value": "Alarm.Component"},
                    {"set": "ErrProbDInt", "value": "Alarm.Problem"},
                    {"set": "Port.ErrorID", "value": "(ErrStationDInt * 10000) + (ErrCompDInt * 100) + ErrProbDInt"},
                ],
            }
            if s_fault is not None:
                cur_do = list(s_fault.get("do") or [])
                for stmt in safe_clear_do:
                    if stmt not in cur_do:
                        cur_do.append(stmt)
                s_fault["do"] = cur_do
                existing_when = list(s_fault.get("when") or [])
                replaced_reset = False
                for idx_w, hw in enumerate(existing_when):
                    if isinstance(hw, dict) and hw.get("goto") == 0 and "Reset" in str(hw.get("if") or ""):
                        existing_when[idx_w] = reset_when
                        replaced_reset = True
                        break
                if not replaced_reset:
                    existing_when.insert(0, reset_when)
                if alarm_err_when not in existing_when:
                    existing_when.append(alarm_err_when)
                s_fault["when"] = existing_when
            if eff_profile.get("part_sensor", "single") == "dual":
                cur_guards = list(st_doc.get("guards") or [])
                dual_guard = {
                    "if": "PartPresent.Active AND PartEmpty.Active",
                    "do": [
                        {"set": "Port.Allow_Pick", "value": False},
                        {"set": "Port.Allow_Place", "value": False},
                        {"set": "Port.Ready", "value": False},
                        {"set": "Port.Done", "value": False},
                        {"set": "Active_Mode", "value": 0},
                        *([] if multi_instance else [{"set": "Port.ErrorID", "value": format_tool_rest_error_id(st_num, comps["sensor"][1], 10)}]),
                    ],
                    "alarm": {"component": comps["sensor"][0], "problem": "传感器互斥异常"},
                }
                if all(isinstance(g, dict) and g.get("if") != dual_guard["if"] for g in cur_guards):
                    cur_guards.append(dual_guard)
                st_doc["guards"] = cur_guards
            st_doc["steps"] = sorted([*cur_steps, *rest_steps], key=lambda item: int(item["step"]))
            existing_nodes.append(
                {
                    "id": f"fn_rest_{st_key}",
                    "template": self.id,
                    "version": self.version,
                    "label": st_label,
                    "role": "standalone",
                    "peer_station": "",
                    "peer_node_id": "",
                    "sequence": "",
                    "step_range": [base_step, base_step + 80],
                    "locked_steps": locked,
                    "profile": eff_profile,
                    "params": eff_params,
                    "hooks": eff_hooks,
                    "detached": False,
                }
            )
            st_doc["flow_nodes"] = existing_nodes
            inst_targets = [str(inst["id"]) for inst in (st_doc.get("instances") or []) if isinstance(inst, dict) and inst.get("id")] or [st_key]
            wired = self._wire_tool_rest_interface(
                out_files,
                cell,
                st_doc,
                inst_targets,
                create_if_missing=bool(wire_to_scheduler),
                wire_steps=bool(wire_to_scheduler),
            )
            if not wired:
                for pspec in (st_doc.get("ports") or {}).values():
                    if isinstance(pspec, dict) and pspec.get("direction") == "in":
                        pspec["optional"] = True
            out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
            station_owners: dict[int, str] = {}
            for p, raw_st in out_files.items():
                if not (p.startswith("stations/") and p.endswith(".yaml")):
                    continue
                sdoc = yaml.safe_load(raw_st) or {}
                if not isinstance(sdoc, dict):
                    continue
                if sdoc.get("instances"):
                    for inst in sdoc["instances"]:
                        if isinstance(inst, dict) and inst.get("id") and inst.get("number") is not None:
                            station_owners[int(inst["number"])] = str(inst["id"])
                elif sdoc.get("station") and sdoc.get("number") is not None:
                    station_owners[int(sdoc["number"])] = str(sdoc["station"])
            if len(station_owners) > 1:
                _set_outputs_owner(cell, station_owners)
            out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
            Workspace.from_files(out_files)
            return out_files

        count = max(1, min(8, int(instance_count or 1)))
        existing_ws = Workspace.from_files(out_files) if "cell.yaml" in out_files and any(k.startswith("stations/") for k in out_files) else None
        used_ids: set[str] = set(existing_ws.stations.keys()) | set(existing_ws.station_types.values()) if existing_ws else set()
        used_nums: set[int] = {int(n) for n in (cell.get("stations") or {}).keys()}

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
            multi_instance = False
            target_instances = [st_id]
        else:
            type_id = _alloc_station_id("T", 1, used_ids)
            used_ids.add(type_id)
            inst_entries = []
            target_instances = []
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
            multi_instance = True

        multi_station = True
        comps = self._provision_devices_and_ports(
            cell=cell,
            station_doc=station_doc,
            st_id=st_key,
            st_num=st_num,
            multi_station=multi_station,
            profile=eff_profile,
            params=eff_params,
        )
        steps, locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comps=comps,
            st_num=st_num,
            multi_instance=multi_instance,
            base_step=0,
            include_fault=True,
        )
        station_doc["steps"] = steps
        if eff_profile.get("part_sensor", "single") == "dual":
            station_doc["guards"] = [
                {
                    "if": "PartPresent.Active AND PartEmpty.Active",
                    "do": [
                        {"set": "Port.Allow_Pick", "value": False},
                        {"set": "Port.Allow_Place", "value": False},
                        {"set": "Port.Ready", "value": False},
                        {"set": "Port.Done", "value": False},
                        {"set": "Active_Mode", "value": 0},
                        *([] if multi_instance else [{"set": "Port.ErrorID", "value": format_tool_rest_error_id(st_num, comps["sensor"][1], 10)}]),
                    ],
                    "alarm": {"component": comps["sensor"][0], "problem": "传感器互斥异常"},
                }
            ]
        station_doc["flow_nodes"] = [
            {
                "id": f"fn_rest_{st_key}",
                "template": self.id,
                "version": self.version,
                "label": st_label,
                "role": "standalone",
                "peer_station": "",
                "peer_node_id": "",
                "sequence": "",
                "step_range": [0, 80],
                "locked_steps": locked,
                "profile": eff_profile,
                "params": eff_params,
                "hooks": eff_hooks,
                "detached": False,
            }
        ]
        if wire_to_scheduler:
            self._wire_tool_rest_interface(
                out_files,
                cell,
                station_doc,
                target_instances,
                create_if_missing=True,
                wire_steps=True,
            )
        else:
            for pspec in (station_doc.get("ports") or {}).values():
                if isinstance(pspec, dict) and pspec.get("direction") == "in":
                    pspec["optional"] = True
        station_owners: dict[int, str] = (
            {int(s.number): sid for sid, s in existing_ws.stations.items()} if existing_ws else {}
        )
        if multi_instance:
            for inst in station_doc.get("instances") or []:
                if isinstance(inst, dict) and inst.get("id") and inst.get("number") is not None:
                    station_owners[int(inst["number"])] = str(inst["id"])
        else:
            station_owners[int(st_num)] = st_key
        if len(station_owners) > 1:
            _set_outputs_owner(cell, station_owners)

        out_files[st_path] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)
        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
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
        del sync_peer
        ws = Workspace.from_files(files)
        if station_id not in ws.station_files:
            raise KeyError(f"工站 {station_id} 不存在")
        out_files = dict(files)
        cell = yaml.safe_load(out_files["cell.yaml"])
        problems = cell.setdefault("problems", {})
        for k, v in TOOL_REST_PROBLEMS.items():
            problems.setdefault(k, v)

        st_path = ws.station_files[station_id]
        st_doc = yaml.safe_load(out_files[st_path])
        flow_nodes = list(st_doc.get("flow_nodes") or [])
        node_idx = next(
            (i for i, n in enumerate(flow_nodes) if isinstance(n, dict) and (n.get("id") == node_id or not node_id)),
            None,
        )
        if node_idx is None:
            raise KeyError(f"流程节点 {node_id} 不存在")
        node = copy.deepcopy(flow_nodes[node_idx])
        if node.get("detached"):
            raise SpecError(f"流程节点 {node.get('label') or node_id} 已拆解为普通步骤，请直接微调步骤。", code="flow_node_detached", station=station_id)

        eff_profile = _merge_profile(node.get("profile") or self.default_profile(), profile)
        eff_params = _merge_params(node.get("params") or self.default_params(), params)
        eff_hooks = _merge_hooks(node.get("hooks") or self.default_hooks(), hooks)
        if label:
            node["label"] = label

        st_key = str(st_doc["station"])
        st_num = int(st_doc["number"])
        inst_ids = [str(inst["id"]) for inst in (st_doc.get("instances") or []) if isinstance(inst, dict) and inst.get("id")]
        multi_instance = len(inst_ids) > 0
        self._prune_removed_signals(cell, st_key, inst_ids, eff_profile)

        used_dev_ids = {
            str(d.get("device_id"))
            for sid, spath in ws.station_files.items()
            if sid != station_id and spath != st_path
            for d in ((yaml.safe_load(out_files[spath]) or {}).get("devices") or {}).values()
            if isinstance(d, dict) and d.get("device_id")
        }
        comps = self._provision_devices_and_ports(
            cell=cell,
            station_doc=st_doc,
            st_id=st_key,
            st_num=st_num,
            multi_station=len(ws.stations) > 1,
            profile=eff_profile,
            params=eff_params,
            used_dev_ids=used_dev_ids,
        )

        step_range = node.get("step_range") or [0, 80]
        base_step = int(step_range[0])
        include_fault = base_step == 0
        new_steps, locked = self._build_steps(
            profile=eff_profile,
            params=eff_params,
            hooks=eff_hooks,
            comps=comps,
            st_num=st_num,
            multi_instance=multi_instance,
            base_step=base_step,
            include_fault=include_fault,
        )

        lo, hi = base_step, int(step_range[1]) if len(step_range) > 1 else base_step + 80
        orig_steps = list(st_doc.get("steps") or [])
        kept_steps = [
            s for s in orig_steps
            if isinstance(s, dict) and not (lo <= int(s.get("step", -1)) <= hi) and not (include_fault and int(s.get("step", -1)) == 999)
        ]
        preserve_user_step_splices(orig_steps, new_steps, kept_steps)
        st_doc["steps"] = sorted([*kept_steps, *new_steps], key=lambda item: int(item["step"]))
        cur_guards = [
            g for g in (st_doc.get("guards") or [])
            if isinstance(g, dict) and g.get("if") != "PartPresent.Active AND PartEmpty.Active"
        ]
        if eff_profile.get("part_sensor", "single") == "dual":
            cur_guards.append(
                {
                    "if": "PartPresent.Active AND PartEmpty.Active",
                    "do": [
                        {"set": "Port.Allow_Pick", "value": False},
                        {"set": "Port.Allow_Place", "value": False},
                        {"set": "Port.Ready", "value": False},
                        {"set": "Port.Done", "value": False},
                        {"set": "Active_Mode", "value": 0},
                        *([] if multi_instance else [{"set": "Port.ErrorID", "value": format_tool_rest_error_id(st_num, comps["sensor"][1], 10)}]),
                    ],
                    "alarm": {"component": comps["sensor"][0], "problem": "传感器互斥异常"},
                }
            )
        if cur_guards:
            st_doc["guards"] = cur_guards
        else:
            st_doc.pop("guards", None)
        node["profile"] = eff_profile
        node["params"] = eff_params
        node["hooks"] = eff_hooks
        node["locked_steps"] = locked
        node["step_range"] = [base_step, base_step + 80]
        flow_nodes[node_idx] = node
        st_doc["flow_nodes"] = flow_nodes

        out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
        out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
        Workspace.from_files(out_files)
        return out_files


STANDARD_TOOL_REST_STATION_TEMPLATE = StandardToolRestStationTemplate()
