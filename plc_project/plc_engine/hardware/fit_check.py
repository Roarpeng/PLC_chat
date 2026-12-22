"""Deterministic Hardware Fit Gate (H001 ~ H007) for openControl."""
from __future__ import annotations

import re
from typing import Any

from .catalog import get_controller

_SIEMENS_ADDR_RE = re.compile(r"^%[IQ](?:\d+\.\d+|[BWD]\d+)$", re.IGNORECASE)
_CODESYS_ADDR_RE = re.compile(r"^%[IQ][XBWD]\d+(?:\.\d+)?$", re.IGNORECASE)


def _check_addr_syntax(addr: str, syntax: str) -> bool:
    if syntax == "codesys_iec":
        return bool(_CODESYS_ADDR_RE.fullmatch(addr)) or bool(_SIEMENS_ADDR_RE.fullmatch(addr))
    return bool(_SIEMENS_ADDR_RE.fullmatch(addr))


def check_hardware_fit(ir: Any, profile: dict[str, Any]) -> dict[str, Any]:
    """Validate a vendor-neutral AfProjectIR against a selected Hardware Profile."""
    findings: list[dict[str, str]] = []

    def add(code: str, severity: str, message: str) -> None:
        findings.append({"code": code, "severity": severity, "message": message})

    model_id = str(profile.get("controller_model_id") or "")
    ctrl = get_controller(model_id)
    if ctrl is None:
        add("H001_CONTROLLER_UNKNOWN", "error", f"控制器型号不在目录中: {model_id or '(未选择)'}")
        return {"passed": False, "controller": None, "usage": {}, "findings": findings}

    # H002: Safety channel isolation (mandatory non-empty binding)
    safety_channels = [
        ch for ch in (profile.get("safety_channels") or [])
        if isinstance(ch, dict) and str(ch.get("physical_address") or "").strip()
    ]
    if not safety_channels:
        add("H002_SAFETY_CHANNEL_UNBOUND", "error", "急停/安全回路尚未在独立安全通道栏位绑定（如 HARDWIRED_SAFETY_RELAY 或 F_DI）")
    else:
        for ch in safety_channels:
            ch_type = str(ch.get("channel_type") or "")
            if ch_type == "F_DI" and not ctrl["supports_safety_f_cpu"]:
                add(
                    "H002_SAFETY_F_CPU_REQUIRED",
                    "error",
                    f"所选控制器 {ctrl['display_name']} 不支持 F_DI 安全模块，请改用 F-CPU 或硬线安全继电器反馈。",
                )

    # Count DI/DO signals & verify address uniqueness / syntax
    di_count = sum(1 for s in ir.signals if s.direction == "I")
    do_count = sum(1 for s in ir.signals if s.direction == "Q")
    axes_count = sum(1 for st in ir.stations for d in st.devices if d.driver == "servo_axis")
    unbound_count = sum(1 for s in ir.signals if not (s.address or "").strip())

    seen_addr: dict[str, str] = {}
    for sig in ir.signals:
        addr = (sig.address or "").strip()
        if not addr:
            continue
        norm = addr.upper()
        if norm in seen_addr:
            add("H004_IO_ADDRESS_CONFLICT", "error", f"物理地址冲突：{addr} 同时绑定给 {seen_addr[norm]} 与 {sig.name}")
        else:
            seen_addr[norm] = sig.name
        if not _check_addr_syntax(addr, ctrl["address_syntax"]):
            add("H005_IO_FORMAT_MISMATCH", "error", f"地址 {addr}（{sig.name}）不符合 {ctrl['vendor']} 地址规范")
        elif ctrl["address_syntax"] == "codesys_iec" and _SIEMENS_ADDR_RE.fullmatch(addr) and not _CODESYS_ADDR_RE.fullmatch(addr):
            add("H005_IO_CONVERT_NOTICE", "info", f"地址 {addr}（{sig.name}）将在 CODESYS 导出时自动规范化为 IEC 位地址（如 %IX/%QX）")

    if unbound_count > 0:
        add("H003_SIGNALS_UNBOUND", "warn", f"尚有 {unbound_count} 个逻辑信号未绑定物理地址（可先导出 L1 骨架，实机前补齐）")

    if di_count > ctrl["max_di"]:
        add("H006_DI_CAPACITY_EXCEEDED", "error", f"DI 点数超出上限：{di_count} > {ctrl['max_di']}")
    if do_count > ctrl["max_do"]:
        add("H006_DO_CAPACITY_EXCEEDED", "error", f"DO 点数超出上限：{do_count} > {ctrl['max_do']}")
    if axes_count > ctrl["max_axes"]:
        add("H006_AXES_CAPACITY_EXCEEDED", "error", f"伺服轴数超出上限：{axes_count} > {ctrl['max_axes']}")

    has_robot = any(d.driver == "robot_job" for st in ir.stations for d in st.devices)
    if has_robot and ctrl["target_family"] == "codesys":
        add("H007_ROBOT_COMM_NOTE", "info", "检测到 robot_job，CODESYS L1 将生成标准 UDT_RobotCmd/Sts 接口结构，现场需映射 EtherCAT/PROFINET 报文。")

    passed = all(item["severity"] != "error" for item in findings)
    return {
        "passed": passed,
        "controller": ctrl,
        "target_family": ctrl["target_family"],
        "delivery_level": ctrl["delivery_level"],
        "usage": {
            "di": di_count,
            "max_di": ctrl["max_di"],
            "do": do_count,
            "max_do": ctrl["max_do"],
            "axes": axes_count,
            "max_axes": ctrl["max_axes"],
            "unbound": unbound_count,
        },
        "findings": findings,
    }
