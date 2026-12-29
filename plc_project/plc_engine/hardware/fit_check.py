"""Deterministic Hardware Fit Gate (H001 ~ H007) for openControl."""
from __future__ import annotations

import re
from typing import Any

from plc_engine.af.station.schema_models import SpecError, find_io_overlaps, parse_io_address

from .catalog import get_controller

_SIEMENS_ADDR_RE = re.compile(r"^%[IQ](?:\d+\.\d+|[BWD]\d+)$", re.IGNORECASE)
_CODESYS_ADDR_RE = re.compile(r"^%[IQ][XBWD]\d+(?:\.\d+)?$", re.IGNORECASE)
_TIME_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(us|ms|s|m|h)", re.IGNORECASE)
_F_CPU_CHANNEL_TYPES = frozenset({"F_DI", "F_DO", "PROFISAFE"})


def _parse_interval_ms(raw: str) -> float | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.upper().startswith("T#"):
        body = text[2:]
        matches = list(_TIME_TOKEN_RE.finditer(body))
        if not matches or "".join(m.group(0) for m in matches).lower() != body.lower():
            return None
        scale = {"us": 0.001, "ms": 1.0, "s": 1000.0, "m": 60000.0, "h": 3600000.0}
        return sum(float(m.group(1)) * scale[m.group(2).lower()] for m in matches)
    try:
        return float(text)
    except ValueError:
        return None


def check_hardware_fit(ir: Any, profile: dict[str, Any]) -> dict[str, Any]:
    """Validate a vendor-neutral AfProjectIR (or bound Workspace) against a Hardware Profile."""
    binding_tasks: tuple[Any, ...] = tuple(getattr(ir, "_binding_tasks", ()) or ())
    if not binding_tasks:
        binding_tasks = tuple(((getattr(ir, "metadata", None) or {}).get("binding_tasks")) or ())
    if hasattr(ir, "cell") and hasattr(ir, "stations") and hasattr(ir, "read_text"):
        from plc_engine.ir import extract_af_ir

        ir = extract_af_ir(ir)
    findings: list[dict[str, str]] = []

    def add(code: str, severity: str, message: str) -> None:
        findings.append({"code": code, "severity": severity, "message": message})

    model_id = str(profile.get("controller_model_id") or "")
    ctrl = get_controller(model_id)
    if ctrl is None:
        add("H001_CONTROLLER_UNKNOWN", "error", f"控制器型号不在目录中: {model_id or '(未选择)'}")
        return {"passed": False, "controller": None, "usage": {}, "findings": findings}

    overlap_entries: list[tuple[str, str, str]] = []

    # H002: Safety channel isolation (all declared channels must be bound, valid, and CPU-compatible)
    raw_safety = profile.get("safety_channels")
    safety_channels = [ch for ch in (raw_safety or []) if isinstance(ch, dict)] if isinstance(raw_safety, list) else []
    if not safety_channels:
        add("H002_SAFETY_CHANNEL_UNBOUND", "error", "急停/安全回路尚未在独立安全通道栏位绑定（如 HARDWIRED_SAFETY_RELAY 或 F_DI）")
    else:
        for idx, ch in enumerate(safety_channels, 1):
            sig_label = str(ch.get("logical_signal") or f"safety_channel_{idx}").strip()
            ch_type = str(ch.get("channel_type") or "").strip().upper()
            addr = str(ch.get("physical_address") or "").strip()
            if (ch_type in _F_CPU_CHANNEL_TYPES or "PROFISAFE" in ch_type) and not ctrl["supports_safety_f_cpu"]:
                add(
                    "H002_SAFETY_F_CPU_REQUIRED",
                    "error",
                    f"所选控制器 {ctrl['display_name']} 不支持 {ch_type or 'F_DI'} 安全模块，请改用 F-CPU 或硬线安全继电器反馈。",
                )
            if not addr:
                add(
                    "H002_SAFETY_CHANNEL_UNBOUND",
                    "error",
                    f"安全通道 {sig_label} 尚未绑定物理地址（如 HARDWIRED_SAFETY_RELAY 或 F_DI）",
                )
                continue
            try:
                parsed = parse_io_address(addr, target_family=ctrl["target_family"])
            except SpecError as exc:
                add("H002_SAFETY_INVALID_ADDRESS", "error", f"安全通道 {sig_label} 地址非法：{exc}")
                continue
            expected_dir = "Q" if ch_type == "F_DO" else "I"
            if parsed["area"] != expected_dir:
                add(
                    "H002_SAFETY_DIRECTION_MISMATCH",
                    "error",
                    f"安全通道 {sig_label} ({ch_type or 'SAFETY'}) 需要 %{expected_dir} 地址，实际为 {addr}",
                )
            overlap_entries.append((f"safety:{sig_label}", expected_dir, addr))

    # Separate DI/DO (Bool) vs AI/AO (non-Bool) signals
    di_count = sum(1 for s in ir.signals if s.direction == "I" and (s.sig_type or "Bool") == "Bool")
    do_count = sum(1 for s in ir.signals if s.direction == "Q" and (s.sig_type or "Bool") == "Bool")
    ai_count = sum(1 for s in ir.signals if s.direction == "I" and (s.sig_type or "Bool") != "Bool")
    ao_count = sum(1 for s in ir.signals if s.direction == "Q" and (s.sig_type or "Bool") != "Bool")
    axes_count = (
        sum((d.count or 1) for st in ir.stations for d in st.devices if d.driver == "servo_axis")
        + len(getattr(ir, "motion_axes", ()) or ())
    )
    unbound_count = sum(1 for s in ir.signals if not (s.address or "").strip())

    # Estimate work memory footprint deterministically from IR
    stations = getattr(ir, "stations", ()) or ()
    step_count = sum(len(st.steps) for st in stations)
    device_instances = sum((d.count or 1) for st in stations for d in st.devices)
    pid_loops = getattr(ir, "pid_loops", ()) or ()
    motion_axes = getattr(ir, "motion_axes", ()) or ()
    estimated_memory_kb = round(
        8.0
        + len(stations) * 4.0
        + step_count * 0.5
        + device_instances * 1.0
        + len(ir.signals) * 0.1
        + len(pid_loops) * 2.0
        + len(motion_axes) * 4.0,
        2,
    )

    for sig in ir.signals:
        addr = (sig.address or "").strip()
        if not addr:
            continue
        try:
            parsed = parse_io_address(addr, target_family=ctrl["target_family"])
        except SpecError as exc:
            add("H005_IO_FORMAT_MISMATCH", "error", f"地址 {addr}（{sig.name}）不符合 {ctrl['vendor']} 地址规范：{exc}")
            continue
        if parsed["area"] != sig.direction:
            add(
                "H005_IO_DIRECTION_MISMATCH",
                "error",
                f"地址 {addr}（{sig.name}）方向为 %{parsed['area']}，与信号方向 {sig.direction} 不符",
            )
        elif ctrl["address_syntax"] == "codesys_iec" and _SIEMENS_ADDR_RE.fullmatch(addr) and not _CODESYS_ADDR_RE.fullmatch(addr):
            add("H005_IO_CONVERT_NOTICE", "info", f"地址 {addr}（{sig.name}）将在 CODESYS 导出时自动规范化为 IEC 位地址（如 %IX/%QX）")
        overlap_entries.append((sig.name, sig.direction, addr))

    for ov in find_io_overlaps(overlap_entries, target_family=ctrl["target_family"]):
        add("H004_IO_ADDRESS_CONFLICT", "error", ov["message"])

    if unbound_count > 0:
        add("H003_SIGNALS_UNBOUND", "warn", f"尚有 {unbound_count} 个逻辑信号未绑定物理地址（可先导出 L1 骨架，实机前补齐）")

    if di_count > ctrl["max_di"]:
        add("H006_DI_CAPACITY_EXCEEDED", "error", f"DI 点数超出上限：{di_count} > {ctrl['max_di']}")
    if do_count > ctrl["max_do"]:
        add("H006_DO_CAPACITY_EXCEEDED", "error", f"DO 点数超出上限：{do_count} > {ctrl['max_do']}")
    if ai_count > ctrl["max_ai"]:
        add("H006_AI_CAPACITY_EXCEEDED", "error", f"AI 点数超出上限：{ai_count} > {ctrl['max_ai']}")
    if ao_count > ctrl["max_ao"]:
        add("H006_AO_CAPACITY_EXCEEDED", "error", f"AO 点数超出上限：{ao_count} > {ctrl['max_ao']}")
    if axes_count > ctrl["max_axes"]:
        add("H006_AXES_CAPACITY_EXCEEDED", "error", f"伺服轴数超出上限：{axes_count} > {ctrl['max_axes']}")
    if estimated_memory_kb > ctrl["work_memory_kb"]:
        add(
            "H006_MEMORY_CAPACITY_EXCEEDED",
            "error",
            f"预估工作内存超出控制器上限：{estimated_memory_kb} KB > {ctrl['work_memory_kb']} KB",
        )

    min_cycle_ms = ctrl["min_cycle_ms"]
    checked_tasks: set[str] = set()
    for task in (*tuple(getattr(ir, "tasks", ()) or ()), *binding_tasks):
        t_name = str(getattr(task, "name", "") or "")
        if t_name:
            checked_tasks.add(t_name)
        t_type = str(getattr(task, "task_type", "") or getattr(task, "type", "") or "").lower()
        if t_type == "cyclic":
            t_interval = str(getattr(task, "interval", "") or "")
            interval_ms = _parse_interval_ms(t_interval)
            if interval_ms is not None and interval_ms < min_cycle_ms:
                add(
                    "H006_CYCLE_TIME_TOO_FAST",
                    "error",
                    f"任务 {t_name or 'Task'} 周期 {t_interval} ({interval_ms} ms) 小于控制器最小周期 {min_cycle_ms} ms",
                )
    for task in profile.get("tasks") or ():
        if not isinstance(task, dict):
            continue
        t_name = str(task.get("name") or "")
        if t_name and t_name in checked_tasks:
            continue
        t_type = str(task.get("type") or task.get("task_type") or "").lower()
        if t_type == "cyclic":
            t_interval = str(task.get("interval") or "")
            interval_ms = _parse_interval_ms(t_interval)
            if interval_ms is not None and interval_ms < min_cycle_ms:
                add(
                    "H006_CYCLE_TIME_TOO_FAST",
                    "error",
                    f"任务 {t_name or 'Task'} 周期 {t_interval} ({interval_ms} ms) 小于控制器最小周期 {min_cycle_ms} ms",
                )
    for loop in pid_loops:
        sample_ms = getattr(loop, "sample_ms", None)
        if isinstance(sample_ms, (int, float)) and sample_ms < min_cycle_ms:
            add(
                "H006_CYCLE_TIME_TOO_FAST",
                "error",
                f"PID 回路 {loop.loop_id} 采样周期 {sample_ms} ms 小于控制器最小周期 {min_cycle_ms} ms",
            )

    has_robot = any(d.driver == "robot_job" for st in ir.stations for d in st.devices)
    if has_robot and ctrl["target_family"] in {"codesys", "inovance", "twincat3"}:
        add("H007_ROBOT_COMM_NOTE", "info", "检测到 robot_job，目标 L1 将生成标准 UDT_RobotCmd/Sts 接口结构，现场需映射 EtherCAT/PROFINET 报文。")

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
            "ai": ai_count,
            "max_ai": ctrl["max_ai"],
            "ao": ao_count,
            "max_ao": ctrl["max_ao"],
            "axes": axes_count,
            "max_axes": ctrl["max_axes"],
            "work_memory_kb": estimated_memory_kb,
            "max_work_memory_kb": ctrl["work_memory_kb"],
            "unbound": unbound_count,
        },
        "findings": findings,
    }
