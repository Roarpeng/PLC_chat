"""Pre-download live PLC drift detection via DIAG_DB.sBuildIdentity and block hashes."""
from __future__ import annotations

from typing import Any

from gateway.app.services.plc.opcua_monitor import OpcUaSession, OpcUaUnavailable


def evaluate_live_drift(
    *,
    expected_identity: str,
    live_identity: str | None,
    live_heartbeat: int | None = None,
    reachable: bool = True,
    error: str = "",
    expected_block_hashes: dict[str, str] | None = None,
    live_block_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compare live PLC identity & optional block hashes against the expected build baseline."""
    changed_blocks: list[str] = []
    extra_live_blocks: list[str] = []
    missing_live_blocks: list[str] = []

    if expected_block_hashes is not None and live_block_hashes is not None:
        exp_keys = set(expected_block_hashes)
        live_keys = set(live_block_hashes)
        missing_live_blocks = sorted(exp_keys - live_keys)
        extra_live_blocks = sorted(live_keys - exp_keys)
        changed_blocks = sorted(
            name
            for name in (exp_keys & live_keys)
            if expected_block_hashes[name] != live_block_hashes[name]
        )

    has_block_diff = bool(changed_blocks or extra_live_blocks or missing_live_blocks)
    normalized_live = str(live_identity).strip() if live_identity is not None else ""
    identity_match = bool(expected_identity and normalized_live and normalized_live == expected_identity)

    if not reachable:
        status = "unreachable"
        drifted = True
        requires_force_confirm = True
        summary = f"无法连接目标控制器以核对现场程序漂移：{error or '连接失败'}"
    elif not normalized_live:
        status = "unmanaged_plc"
        drifted = True
        requires_force_confirm = True
        summary = (
            "真机未读到 DIAG_DB.sBuildIdentity（可能正在运行非 openControl 或手工修改的程序），"
            "下载前请人工核对并确认覆盖。"
        )
    elif not identity_match or has_block_diff:
        status = "drifted"
        drifted = True
        requires_force_confirm = True
        reasons: list[str] = []
        if not identity_match:
            reasons.append(
                f"sBuildIdentity 不一致（预期 {expected_identity[:12]}...，现场 {normalized_live[:12]}...）"
            )
        if has_block_diff:
            reasons.append(
                f"程序块哈希差异（变更 {len(changed_blocks)} / 新增 {len(extra_live_blocks)} / 缺失 {len(missing_live_blocks)}）"
            )
        summary = "检测到现场程序漂移：" + "；".join(reasons) + "。"
    else:
        status = "clean"
        drifted = False
        requires_force_confirm = False
        summary = "现场程序指纹与本次交付基线一致，未发现漂移。"

    return {
        "status": status,
        "reachable": reachable,
        "drifted": drifted,
        "requires_force_confirm": requires_force_confirm,
        "identity_match": identity_match,
        "expected_identity": expected_identity,
        "live_identity": normalized_live,
        "live_heartbeat": live_heartbeat,
        "changed_blocks": changed_blocks,
        "extra_live_blocks": extra_live_blocks,
        "missing_live_blocks": missing_live_blocks,
        "summary": summary,
        "error": error,
    }


async def probe_live_plc_drift(
    endpoint: str,
    expected_identity: str,
    *,
    address_style: str = "siemens_s7",
    namespace: int | None = None,
    application_name: str = "Application",
    device_prefix: str = "",
    username: str = "",
    password: str = "",
    identity_path: str = '"DIAG_DB".sBuildIdentity',
    heartbeat_path: str = '"DIAG_DB".diHeartbeat',
    expected_block_hashes: dict[str, str] | None = None,
    live_block_hashes: dict[str, str] | None = None,
    session_factory: Any = OpcUaSession,
) -> dict[str, Any]:
    """Read-only OPC UA probe reading live DIAG_DB.sBuildIdentity + diHeartbeat before download."""
    if not endpoint:
        return evaluate_live_drift(
            expected_identity=expected_identity,
            live_identity=None,
            reachable=False,
            error="缺少 OPC UA 端点地址",
            expected_block_hashes=expected_block_hashes,
            live_block_hashes=live_block_hashes,
        )

    session = session_factory(
        endpoint=endpoint,
        namespace=namespace,
        address_style=address_style,
        application_name=application_name,
        device_prefix=device_prefix,
        username=username,
        password=password,
    )
    if hasattr(session, "keep_alive"):
        session.keep_alive = False
    try:
        await session.connect()
        vals = await session.read([identity_path, heartbeat_path])
        id_val = vals.get(identity_path)
        hb_val = vals.get(heartbeat_path)
        live_identity = str(id_val.value) if (id_val is not None and id_val.good and id_val.value is not None) else ""
        live_heartbeat = (
            int(hb_val.value)
            if (hb_val is not None and hb_val.good and isinstance(hb_val.value, (int, float)))
            else None
        )
        return evaluate_live_drift(
            expected_identity=expected_identity,
            live_identity=live_identity or None,
            live_heartbeat=live_heartbeat,
            reachable=True,
            expected_block_hashes=expected_block_hashes,
            live_block_hashes=live_block_hashes,
        )
    except OpcUaUnavailable as exc:
        return evaluate_live_drift(
            expected_identity=expected_identity,
            live_identity=None,
            reachable=False,
            error=str(exc),
            expected_block_hashes=expected_block_hashes,
            live_block_hashes=live_block_hashes,
        )
    except Exception as exc:  # noqa: BLE001
        return evaluate_live_drift(
            expected_identity=expected_identity,
            live_identity=None,
            reachable=False,
            error=str(exc) or type(exc).__name__,
            expected_block_hashes=expected_block_hashes,
            live_block_hashes=live_block_hashes,
        )
    finally:
        try:
            await session.close()
        except Exception:  # noqa: BLE001,S110
            pass
