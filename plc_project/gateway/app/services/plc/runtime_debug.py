"""调试闭环的编排：仿真 → 下载 → OPC UA 监控 → 蓝图状态。

一条链上的三段各自有明确的责任：
* 桥接程序（TiaOpenness.Server serve）持有 PLCSIM 实例、执行下载、改 CPU 地址和 OPC UA 开关；
* 这里持有唯一一条 OPC UA 会话和当前项目的监控映射，把实时值求值成蓝图状态；
* 下载必须由人触发：调用方要把 confirm 显式置真，AI 侧不得代调（产品决策 2026-12-05）。

监控只读：本模块没有任何写 PLC 变量的入口。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import delivery_check as delivery
from gateway.app.services.plc import live_drift as drift_svc
from gateway.app.services.plc import openness_session as session
from gateway.app.services.plc import runtime_expressions as rex
from gateway.app.services.plc.opcua_monitor import OpcUaSession, OpcUaUnavailable

logger = logging.getLogger("researchos.gateway.runtime")

_lock = asyncio.Lock()
_state_lock = threading.RLock()
_current: dict[str, Any] = {}
_session: OpcUaSession | None = None
# 最近一次下载返回的 OPC UA 端点：单适配器（本机绑定）下实例没有映射网卡，地址就是工程里 CPU 的地址。
_last_download_endpoint = ""


def validate_opcua_endpoint(endpoint: str) -> str:
    ep = (endpoint or "").strip()
    parsed = urlparse(ep)
    if parsed.scheme.lower() != "opc.tcp" or not parsed.hostname:
        raise ValueError(f"非法的 OPC UA 端点地址（仅支持 opc.tcp://host[:port]）: {endpoint!r}")
    return ep


# ---------------------------------------------------------------- 桥接：仿真与下载

_UNAVAILABLE = "session unavailable"


def _norm(result: dict[str, Any]) -> dict[str, Any]:
    """桥接不可用时换成能照着修的说明（关了开关 / 起不来），其余结果原样返回。"""
    if isinstance(result, dict) and result.get("error") == _UNAVAILABLE:
        closed = not session.runtime_debug_enabled()
        message = (
            "调试闭环已关闭（RESEARCHOS_TIA_RUNTIME=0）"
            if closed
            else "常驻桥接不可用：TiaOpenness.Server serve 没能启动（TIA Openness 未安装或可执行文件缺失）"
        )
        return {
            **result,
            "fallback": None,
            "error": {"code": "runtime_unavailable", "message": message},
        }
    return result


def plc_sim_status() -> dict[str, Any]:
    return _norm(session.plc_sim_status())


def bridge_status() -> dict[str, Any]:
    """常驻桥接的健康 + 仿真器状态（含环境诊断）。

    先问仿真器：这一步会按需把桥接拉起来（调试闭环唯一的入口），所以第一次调用可能要等几秒。
    """
    plcsim = plc_sim_status()
    return {"session": session.health(), "plcsim": plcsim}


def plc_sim_start(**kwargs: Any) -> dict[str, Any]:
    return _norm(session.plc_sim_start(**kwargs))


def plc_sim_operate(action: str, **kwargs: Any) -> dict[str, Any]:
    return _norm(session.plc_sim_operate(action, **kwargs))


def plc_sim_read(tag: str, data_type: str = "") -> dict[str, Any]:
    return _norm(session.plc_sim_read(tag, data_type=data_type))


class _StageError(Exception):
    """调试链在某一段走不下去；stage 与前端 downloadFailureText 的分段一致。"""

    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage
        self.message = message


@contextlib.contextmanager
def _open_build_project(project_path: str, plc_name: str = "") -> Iterator[None]:
    """打开原生构建产出的工程，用完即关。

    调试闭环不在会话里长期持有 .ap19：会话握着工程时，后续一次性 CLI 再打开同一个工程会被
    TIA 拒绝——这正是 services.toml 默认关闭常驻会话的原因。关工程不保存，所以下载期间的临时
    改动（仿真地址、OPC UA 开关）不会写回用户的工程。
    """
    with session.openness_operation_lock():
        # 这个开关关着时，普通调用方会退回一次性 CLI；调试闭环没有替代路径，必须走常驻会话。
        opened = _norm(session.ensure_project_open(project_path, plc_name=plc_name, required=True))
        if not opened.get("ok"):
            error = opened.get("error")
            detail = error.get("message") if isinstance(error, dict) else (str(error) if error else "")
            raise _StageError("open", detail or "TIA 工程打不开（Openness 不可用或被占用）")
        try:
            yield
        finally:
            session.close_project()


def online_config(project_path: str, plc_name: str = "") -> dict[str, Any]:
    try:
        with session.openness_operation_lock(), _open_build_project(project_path, plc_name):
            return session.online_config(project_path, plc_name=plc_name)
    except _StageError as exc:
        return {"ok": False, "stage": exc.stage, "message": exc.message}


def online_scan(project_path: str, plc_name: str = "") -> dict[str, Any]:
    try:
        with session.openness_operation_lock(), _open_build_project(project_path, plc_name):
            return session.online_scan(project_path, plc_name=plc_name)
    except _StageError as exc:
        return {"ok": False, "stage": exc.stage, "message": exc.message}


def _job_project(project_id: str, job_id: str) -> tuple[str, str]:
    """原生构建任务产出的 .ap19 路径与 PLC 名。"""
    record = bp.job(project_id, job_id)
    receipt = record.get("receipt") or {}
    project = str(receipt.get("project") or "")
    if not project:
        raise ValueError("该构建任务没有产出可下载的 TIA 工程")
    return project, ""


def simulation_address(status: dict[str, Any]) -> dict[str, str] | None:
    """仿真实例所在网卡子网内的地址；实例未启动或网卡读不到时返回 None。"""
    held = status.get("heldInstance") or {}
    adapter = held.get("mappedAdapter")
    for entry in status.get("netInterfaces") or []:
        if entry.get("name") == adapter and entry.get("suggestedInstanceIp"):
            return {
                "ip": str(entry["suggestedInstanceIp"]),
                "mask": str(entry.get("suggestedMask") or "255.255.255.0"),
            }
    return None


def _ticket_drift_snapshot(drift: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(drift.get("status") or ""),
        "reachable": bool(drift.get("reachable", False)),
        "drifted": bool(drift.get("drifted", False)),
        "requires_force_confirm": bool(drift.get("requires_force_confirm", False)),
        "identity_match": bool(drift.get("identity_match", False)),
        "expected_identity": str(drift.get("expected_identity") or ""),
        "live_identity": str(drift.get("live_identity") or ""),
        "changed_blocks": list(drift.get("changed_blocks") or []),
        "extra_live_blocks": list(drift.get("extra_live_blocks") or []),
        "missing_live_blocks": list(drift.get("missing_live_blocks") or []),
    }


def _resolve_device_drift_endpoint(
    project_id: str,
    job_id: str,
    drift_endpoint: str,
    options: dict[str, Any],
) -> str:
    explicit = (drift_endpoint or "").strip()
    if explicit:
        return validate_opcua_endpoint(explicit)
    binding_id = str(options.get("binding_id") or "")
    try:
        table = monitor_map(project_id, job_id, binding_id=binding_id)
        proof_ep = str((table.get("identity") or {}).get("endpoint") or "").strip()
        if proof_ep:
            return proof_ep
    except Exception:  # noqa: BLE001
        pass
    target_addr = str(options.get("target_address") or "").strip()
    if target_addr:
        return f"opc.tcp://{target_addr}:4840"
    with _state_lock:
        if _session is not None and _session.connected:
            return _session.endpoint
    return ""


async def prepare_delivery_check(
    project_id: str,
    job_id: str,
    target: str,
    options: dict[str, Any],
    *,
    acknowledge_drift: bool = False,
    drift_endpoint: str = "",
) -> dict[str, Any]:
    check_opts = dict(options)
    drift: dict[str, Any] | None = None
    if target == "device":
        probe_ep = await asyncio.to_thread(
            _resolve_device_drift_endpoint, project_id, job_id, drift_endpoint, check_opts
        )
        if probe_ep:
            drift = await check_pre_download_drift(
                project_id,
                job_id,
                endpoint=probe_ep,
                binding_id=str(check_opts.get("binding_id") or ""),
            )
            check_opts["live_drift"] = _ticket_drift_snapshot(drift)
            check_opts["drift_endpoint"] = probe_ep
        elif (drift_endpoint or "").strip():
            check_opts["drift_endpoint"] = validate_opcua_endpoint(drift_endpoint)
        check_opts["acknowledge_drift"] = bool(acknowledge_drift)
    report = await asyncio.to_thread(delivery.prepare, project_id, job_id, target, check_opts)
    if drift is not None:
        report["drift"] = drift
    return report


async def download(
    project_id: str,
    job_id: str,
    *,
    target: str = "plcsim",
    confirm: bool = False,
    ticket: str = "",
    acknowledge_drift: bool = False,
    drift_endpoint: str = "",
    live_block_hashes: dict[str, str] | None = None,
    **options: Any,
) -> dict[str, Any]:
    """下载到仿真或真机。confirm 不为真直接拒绝——下载只能由人触发。"""
    global _last_download_endpoint
    if not confirm:
        return {
            "ok": False,
            "code": "confirm_required",
            "message": "下载会改写 PLC，只能由人在界面上触发（confirm=true）",
        }
    delivery_options = dict(options)
    if target == "device":
        probe_ep = await asyncio.to_thread(
            _resolve_device_drift_endpoint, project_id, job_id, drift_endpoint, delivery_options
        )
        if probe_ep:
            drift = await check_pre_download_drift(
                project_id,
                job_id,
                endpoint=probe_ep,
                binding_id=str(delivery_options.get("binding_id") or ""),
                live_block_hashes=live_block_hashes,
            )
            if drift.get("drifted") and not acknowledge_drift:
                return {
                    "ok": False,
                    "code": "live_drift_detected",
                    "stage": "drift_check",
                    "drift": drift,
                    "message": drift.get("summary") or "检测到真机程序漂移",
                }
            delivery_options["live_drift"] = _ticket_drift_snapshot(drift)
            delivery_options["drift_endpoint"] = probe_ep
        elif (drift_endpoint or "").strip():
            delivery_options["drift_endpoint"] = validate_opcua_endpoint(drift_endpoint)
        delivery_options["acknowledge_drift"] = bool(acknowledge_drift)
    try:

        def _run_sync() -> dict[str, Any]:
            with bp._project_lock(project_id):
                checked = delivery.consume(project_id, job_id, target, delivery_options, ticket)
                return _dispatch(checked)

        def _dispatch(checked: dict) -> dict[str, Any]:
            project_path, plc_name = checked["project_path"], ""
            body: dict[str, Any] = {
                "target": target,
                "confirm": True,
                "plc_name": plc_name,
                **options,
            }
            for non_openness_key in ("instance_name", "acknowledge_drift", "drift_endpoint", "live_drift"):
                body.pop(non_openness_key, None)
            selected = options.get("instance_name", "")
            with session.openness_operation_lock():
                if target == "plcsim":
                    status = plc_sim_status()
                    held = status.get("heldInstance") if status.get("ok") else None
                    if selected and (not held or held.get("name") != selected):
                        return {
                            "ok": False,
                            "stage": "preflight",
                            "message": "仿真实例已更换，请重新核对",
                        }
                    # 没有实例，或实例被关机（Off，仍注册）→ 启动/重新上电。
                    if status.get("ok") and (
                        not held or str(held.get("state") or "").strip().lower() == "off"
                    ):
                        started = plc_sim_start()
                        status = plc_sim_status() if started.get("ok") else status
                        if not started.get("ok"):
                            return {"ok": False, "stage": "plcsim", "plcsim": started}
                    if selected and (status.get("heldInstance") or {}).get("name") != selected:
                        return {"ok": False, "stage": "preflight", "message": "仿真实例不一致"}
                    if body.get("simulation_address") is None:
                        suggested = simulation_address(status)
                        if suggested:
                            body["simulation_address"] = suggested
                    body.setdefault("enable_opc_ua", True)
                with _open_build_project(project_path, plc_name):
                    compiled = _norm(
                        session.compile_plc(project_path, plc_name=plc_name, required=True)
                    )
                    if not compiled.get("ok"):
                        return {"ok": False, "stage": "compile", "compile": compiled}
                    return session.download(project_path, **body)

        result = await asyncio.to_thread(_run_sync)
        endpoint = result.get("opcUaEndpoint")
        if result.get("ok") and isinstance(endpoint, str) and endpoint:
            _last_download_endpoint = endpoint
        return result
    except _StageError as exc:
        return {"ok": False, "stage": exc.stage, "message": exc.message}


# ---------------------------------------------------------------- 映射与状态


def _binding_opcua_defaults(project_id: str, binding_id: str) -> dict[str, Any]:
    if not binding_id:
        return {}
    for item in bp.list_bindings(project_id):
        if item.get("binding_id") == binding_id:
            opcua = dict(item.get("opcua") or {})
            return {
                "binding_id": binding_id,
                "target": item.get("target") or "",
                "address_style": opcua.get("address_style")
                or ("codesys_symbol" if item.get("target") == "codesys" else "siemens_s7"),
                "namespace": opcua.get("namespace"),
                "application_name": opcua.get("application_name") or "Application",
                "endpoint": opcua.get("endpoint") or "",
            }
    return {}


def monitor_map(project_id: str, job_id: str = "", *, binding_id: str = "") -> dict[str, Any]:
    """项目当前版本的蓝图元素 ↔ 运行时变量表（生成器产出，确定性）。

    同时带上 sourceMap（每个 SCL 行 ↔ 蓝图步骤/字段）：诊断时从卡住的步骤直接翻到生成的块代码。
    """
    table = dict(bp.saved_monitor_map(project_id, job_id) if job_id else map_for_files(bp.read_project(project_id)["files"]))
    if binding_id:
        defaults = _binding_opcua_defaults(project_id, binding_id)
        if defaults:
            table["binding_id"] = binding_id
            table["addressStyle"] = defaults["address_style"]
    return table


async def check_pre_download_drift(
    project_id: str,
    job_id: str = "",
    *,
    endpoint: str = "",
    binding_id: str = "",
    live_block_hashes: dict[str, str] | None = None,
    session_factory: Any = OpcUaSession,
) -> dict[str, Any]:
    """Read-only pre-download check comparing DIAG_DB.sBuildIdentity and block hashes."""
    if endpoint.strip():
        validate_opcua_endpoint(endpoint)
    table = await (
        asyncio.to_thread(monitor_map, project_id, job_id, binding_id=binding_id)
        if binding_id
        else asyncio.to_thread(monitor_map, project_id, job_id)
    )
    proof = table.get("identity") or {}
    build_meta = table.get("build") or {}
    expected_identity = str(proof.get("expected") or build_meta.get("source_sha256") or "")

    expected_block_hashes: dict[str, str] | None = None
    manifest = table.get("manifest") if isinstance(table.get("manifest"), dict) else None
    if manifest and isinstance(manifest.get("files"), dict):
        expected_block_hashes = {
            str(k): str(v)
            for k, v in manifest["files"].items()
            if str(k).endswith((".scl", ".st"))
        }
    elif isinstance(table.get("blockHashes"), dict):
        expected_block_hashes = {
            str(k): str(v)
            for k, v in table["blockHashes"].items()
            if str(k).endswith((".scl", ".st"))
        }
    elif job_id:
        try:
            manifest_path = bp._native_output(project_id, job_id) / "workspace" / "generated" / "manifest.json"
            if manifest_path.is_file():
                disk_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(disk_manifest.get("files"), dict):
                    expected_block_hashes = {
                        str(k): str(v)
                        for k, v in disk_manifest["files"].items()
                        if str(k).endswith((".scl", ".st"))
                    }
        except Exception:  # noqa: BLE001
            pass

    defaults = await asyncio.to_thread(_binding_opcua_defaults, project_id, binding_id) if binding_id else {}
    with _state_lock:
        active_ep = _session.endpoint if _session is not None else ""
    target_endpoint = (
        endpoint.strip()
        or str(defaults.get("endpoint") or "")
        or str(proof.get("endpoint") or "")
        or active_ep
    )
    if target_endpoint:
        validate_opcua_endpoint(target_endpoint)
    address_style = str(defaults.get("address_style") or table.get("addressStyle") or "siemens_s7")
    namespace = defaults.get("namespace")
    app_name = str(defaults.get("application_name") or "Application")
    id_key = str(proof.get("key") or '"DIAG_DB".sBuildIdentity')
    hb_key = str(proof.get("heartbeat") or '"DIAG_DB".diHeartbeat')

    return await drift_svc.probe_live_plc_drift(
        target_endpoint,
        expected_identity,
        address_style=address_style,
        namespace=namespace,
        application_name=app_name,
        identity_path=id_key,
        heartbeat_path=hb_key,
        expected_block_hashes=expected_block_hashes,
        live_block_hashes=live_block_hashes,
        session_factory=session_factory,
    )


def map_for_files(files: dict[str, str]) -> dict[str, Any]:
    from plc_engine.af.station import monitor_map as _mm
    from plc_engine.af.station.emit import compile_workspace
    from plc_engine.af.station.source_map import build_source_map
    from plc_engine.af.station.spec import Workspace

    ws = Workspace.from_files(files)
    compiled = compile_workspace(ws)
    table = dict(compiled.monitor_map)
    table["sourceMap"] = build_source_map(ws, compiled.files)
    table["manifest"] = {"files": _mm.block_hashes(compiled.files)}
    return table


def _paths_of(table: dict[str, Any]) -> list[str]:
    """监控要读的全部变量：登记表里除命令/信号整表之外，状态计算会用到的都包含在内。"""
    return list(table["variables"])


def station_state(
    station: dict[str, Any], table: dict[str, Any], values: dict[str, Any], enums: dict[str, Any]
) -> dict[str, Any]:
    """一个工站的运行状态：步、模式/状态、等待条件、阻塞定位、命令输出。"""
    variables = table["variables"]

    def val(key: str | None) -> Any:
        return values.get(key) if key else None

    def entry(key: str | None, expected: str | None = None) -> dict[str, Any]:
        if not key:
            return {"variable": None}
        info = variables.get(key, {})
        item: dict[str, Any] = {
            "variable": key,
            "label": info.get("label"),
            "type": info.get("type"),
            "value": rex.json_value(val(key)),
            "known": key in values,
        }
        if info.get("provider"):
            item["provider"] = info["provider"]
        if info.get("deviceId"):
            item["deviceId"] = info["deviceId"]
        if info.get("location"):
            item["location"] = info["location"]
        if expected:
            item["expected"] = expected
        return item

    step_no = val(station["sequence"]["step"])
    step_state = val(station["sequence"]["stepState"])
    mode = val(station["unitState"]["mode"])
    state = val(station["unitState"]["state"])

    def named(kind: str, code: Any) -> dict[str, Any]:
        return {
            "code": rex.json_value(code),
            "name": enums.get(kind, {}).get(str(code)) if code is not None else None,
        }

    steps = []
    current = None
    for step in station["steps"]:
        wait = step.get("wait") or {}
        satisfied = rex.evaluate(wait["condition"], values) if "condition" in wait else None
        item = {
            "number": step["number"],
            "name": step.get("name") or f"步骤 {step['number']}",
            "current": step_no is not None and step["number"] == step_no,
            "waitSatisfied": None if satisfied is None else bool(satisfied),
            "hasNext": bool(wait.get("hasNext")),
            "handlers": [
                {
                    **{k: h.get(k) for k in ("goto", "call")},
                    "satisfied": None
                    if (v := rex.evaluate(h["condition"], values)) is None
                    else bool(v),
                }
                for h in step["handlers"]
            ],
            "timeoutMs": (step.get("timeout") or {}).get("ms"),
        }
        if item["current"]:
            current = (step, satisfied)
        steps.append(item)

    blocked_by: list[dict[str, Any]] = []
    blocked = False
    wait_unknown = False
    missing_variables: list[dict[str, Any]] = []
    if current is not None and step_state == 1:
        step, satisfied = current
        wait = step.get("wait") or {}
        if wait.get("hasNext"):
            if satisfied is False:
                blocked = True
                hints = rex.expected_hints(wait["condition"], values)
                blocked_by = [
                    entry(key, hints.get(key)) for key in rex.blocking(wait["condition"], values)
                ]
            elif satisfied is None and "condition" in wait:
                wait_unknown = True
                missing_variables = [
                    entry(key) for key in rex.leaves(wait["condition"]) if key not in values
                ]

    first_alarm = {
        name: rex.json_value(val(key)) for name, key in station.get("alarms", {}).items()
    }
    alarm_active = rex.json_value(val(station["report"]["alarmActive"]))
    fault = rex.json_value(val(station["diag"]["fault"]))
    resolved_alarm: dict[str, Any] | None = None
    if alarm_active or fault or first_alarm.get("active"):
        a_station = first_alarm.get("station")
        a_comp = first_alarm.get("component")
        a_prob = first_alarm.get("problem")
        a_extra = first_alarm.get("extra")
        alarm_table = station.get("alarmTable") or []
        locations = table.get("locations") or {}
        matched = next(
            (
                item
                for item in alarm_table
                if (
                    item.get("componentNo", item.get("component_no")) == a_comp
                    and item.get("problemNo", item.get("problem_no")) == a_prob
                    and (
                        a_station is None
                        or str(item.get("stationNo", item.get("station"))) == str(a_station)
                    )
                )
            ),
            None,
        ) or next(
            (
                item
                for item in alarm_table
                if (
                    item.get("componentNo", item.get("component_no")) == a_comp
                    and item.get("problemNo", item.get("problem_no")) == a_prob
                )
            ),
            None,
        )
        loc_from_table = locations.get(str(a_station)) if a_station is not None else None
        station_name = (
            loc_from_table
            or (matched.get("stationName") if matched else None)
            or station.get("name")
            or station["id"]
        )
        device_id = (matched.get("deviceId") or matched.get("device_id") or "") if matched else ""
        phys_loc = (
            (
                (matched.get("physicalLocation") or matched.get("physical_location") or "")
                if matched
                else ""
            )
            or loc_from_table
            or station.get("location")
            or ""
        )
        comp_label = (
            matched.get("component")
            if matched
            else (f"元件 {a_comp}" if a_comp is not None else "未知元件")
        )
        prob_label = (
            matched.get("problem")
            if matched
            else (f"问题 {a_prob}" if a_prob is not None else "故障")
        )
        step_ref = (
            matched.get("step")
            if matched and matched.get("step") is not None
            else rex.json_value(step_no)
        )
        loc_prefix = (
            f"[{device_id} @ {phys_loc}] "
            if device_id and phys_loc
            else (f"[{device_id}] " if device_id else (f"[{phys_loc}] " if phys_loc else ""))
        )
        step_text = (
            f"步 {step_ref}" if step_ref is not None else (matched.get("where") if matched else "")
        )
        summary = f"{loc_prefix}{station_name}{(' · ' + step_text) if step_text else ''} · {comp_label} / {prob_label}"
        resolved_alarm = {
            "active": True,
            "stationNo": a_station,
            "stationId": station["id"],
            "stationName": station_name,
            "step": step_ref,
            "where": matched.get("where") if matched else None,
            "componentNo": a_comp,
            "problemNo": a_prob,
            "component": comp_label,
            "problem": prob_label,
            "extra": a_extra,
            "device": matched.get("device") if matched else "",
            "deviceId": device_id,
            "driver": matched.get("driver") if matched else "",
            "physicalLocation": phys_loc,
            "reaction": matched.get("reaction") if matched else None,
            "summary": summary,
        }

    commands = {
        key: rex.json_value(val(key))
        for device in station["devices"].values()
        for instance in device["instances"]
        for key in instance["commands"].values()
    }
    return {
        "id": station["id"],
        "name": station["name"],
        "number": station.get("number"),
        "role": station.get("role", "station"),
        "location": station.get("location"),
        "unit": station["unit"],
        "step": {
            "number": rex.json_value(step_no),
            "name": rex.json_value(val(station["stepName"])),
            "state": rex.json_value(step_state),
        },
        "job": rex.json_value(val(station["sequence"]["job"])),
        "stepElapsedMs": rex.json_value(val(station["sequence"]["stepElapsed"])),
        "waitStableMs": rex.json_value(val(station["sequence"]["waitElapsed"])),
        "mode": named("mode", mode),
        "unitState": named("unitState", state),
        "previousState": named("unitState", val(station["unitState"]["previousState"])),
        "fault": fault,
        "blockCode": rex.json_value(val(station["diag"]["blockCode"])),
        "alarmActive": alarm_active,
        "firstAlarm": first_alarm,
        "resolvedAlarm": resolved_alarm,
        "blocked": blocked,
        "blockedBy": blocked_by,
        "waitUnknown": wait_unknown,
        "missingVariables": missing_variables,
        "steps": steps,
        "guards": [
            {
                **{k: g.get(k) for k in ("goto", "call")},
                "satisfied": None
                if (v := rex.evaluate(g["condition"], values)) is None
                else bool(v),
            }
            for g in station["guards"]
        ],
        "commands": commands,
    }


def snapshot() -> dict[str, Any]:
    """当前会话的蓝图状态快照：没连接或没映射时给出明确原因。"""
    with _state_lock:
        if _session is None or not _current:
            return {"ok": False, "connected": False, "reason": "not_connected"}
        table: dict[str, Any] = _current["map"]
        values = _session.values()
        from .runtime_evidence import timeline, verify

        proof = verify(_current, _session, values)
        stations = (
            [station_state(item, table, values, table["enums"]) for item in table["stations"]]
            if proof["verified"]
            else []
        )
        return {
            "ok": True,
            "connected": _session.connected,
            "session": _session.status(),
            "project": {"id": _current["project_id"], "endpoint": _session.endpoint},
            "enums": table["enums"],
            "stations": stations,
            "verification": proof,
            "timeline": timeline(_current, proof, stations),
            "values": {key: rex.json_value(value) for key, value in values.items()},
            "at": datetime.now().isoformat(timespec="milliseconds"),
        }


def default_endpoint() -> str:
    """没给地址时：仿真实例所在子网里的地址；单适配器（本机绑定）下实例用工程里 CPU 的地址，
    取最近一次下载返回的端点。两者都没有就返回空串，由界面要求填写。"""
    suggested = simulation_address(plc_sim_status())
    if suggested:
        return f"opc.tcp://{suggested['ip']}:4840"
    return _last_download_endpoint


def connect_failure_text(exc: Exception, endpoint: str) -> str:
    """把 OPC UA 连接失败翻译成能照着排查的一句话（asyncua 超时异常的 str 往往是空的）。"""
    detail = str(exc).strip() or type(exc).__name__
    text = f"OPC UA 连不上 {endpoint}：{detail}"
    timed_out = (
        isinstance(exc, (TimeoutError, asyncio.TimeoutError))
        or "timeout" in detail.lower()
        or "timed out" in detail.lower()
    )
    if timed_out:
        text += "。超时的常见原因：实例还没下载（没有 IP 地址）、PLCSIM 虚拟交换机绑定异常（见环境提示）、或 CPU 的 OPC UA 服务器没打开"
    return text


async def connect(
    project_id: str,
    endpoint: str,
    *,
    namespace: int | None = None,
    username: str = "",
    password: str = "",
    interval_ms: int = 1000,
    job_id: str = "",
    binding_id: str = "",
    address_style: str = "",
    application_name: str = "Application",
    device_prefix: str = "",
) -> dict[str, Any]:
    """建立（或替换）唯一一条监控会话，并订阅映射表里的全部变量。"""
    global _session
    endpoint = validate_opcua_endpoint(endpoint)
    table = await (
        asyncio.to_thread(monitor_map, project_id, job_id, binding_id=binding_id)
        if binding_id
        else asyncio.to_thread(monitor_map, project_id, job_id)
    )
    defaults = await asyncio.to_thread(_binding_opcua_defaults, project_id, binding_id) if binding_id else {}
    resolved_style = address_style or str(defaults.get("address_style") or table.get("addressStyle") or "siemens_s7")
    resolved_ns = namespace if namespace is not None else defaults.get("namespace")
    resolved_app = application_name if application_name != "Application" else str(defaults.get("application_name") or "Application")
    paths = _paths_of(table)
    async with _lock:
        new = OpcUaSession(
            endpoint=endpoint,
            namespace=resolved_ns,
            username=username,
            password=password,
            interval_ms=interval_ms,
            address_style=resolved_style,
            application_name=resolved_app,
            device_prefix=device_prefix,
        )
        try:
            info = await new.connect()
        except OpcUaUnavailable as exc:
            return {"ok": False, "code": "runtime_unavailable", "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 连接失败原样返回给界面
            await new.close()
            return {
                "ok": False,
                "code": "connect_failed",
                "message": connect_failure_text(exc, endpoint),
                "endpoint": endpoint,
            }
        with _state_lock:
            old = _session
            _session = new
            _current.clear()
            _current.update(
                project_id=project_id,
                map=table,
                endpoint=endpoint,
                job_id=job_id,
                interval_ms=interval_ms,
            )
        if old is not None:
            await old.close()
        subscription = await new.subscribe(paths)
        return {"ok": True, **info, "variables": len(paths), "subscription": subscription}


async def disconnect() -> dict[str, Any]:
    global _session
    async with _lock:
        with _state_lock:
            old, _session = _session, None
            _current.clear()
        if old is not None:
            await old.close()
        return {"ok": True, "connected": False}


def status() -> dict[str, Any]:
    with _state_lock:
        if _session is None:
            return {"ok": True, "connected": False, "project": None}
        return {"ok": True, **_session.status(), "project": {"id": _current.get("project_id")}}


async def read_values(nodes: list[str]) -> dict[str, Any]:
    """变量监视表的一次读取：任意合法符号路径（"DB".Member）。"""
    with _state_lock:
        sess = _session
    if sess is None or not sess.connected:
        return {"ok": False, "code": "not_connected", "values": {}}
    result = await sess.read(nodes)
    return {
        "ok": True,
        "values": {
            path: {
                "value": rex.json_value(item.value),
                "good": item.good,
                "timestamp": item.timestamp,
            }
            for path, item in result.items()
        },
    }
