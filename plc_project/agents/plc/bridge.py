"""AutoBridgeClient and BridgeError — unified HTTP / in-process ASGI bridge for openControl."""
from __future__ import annotations

import json
import os
from typing import Any, Literal, Self

import httpx

HEALTH_PROBE_TIMEOUT_S = 0.35
_VALID_MODES = frozenset({"auto", "http", "direct"})
_SAFETY_CODES = frozenset({
    "SAFETY_CRITICAL",
    "SAFETY_CONFIRMATION_REQUIRED",
    "CONFIRM_REQUIRED",
})


class BridgeError(Exception):
    """Structured error raised by AutoBridgeClient and CLI helpers."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        code: str = "",
        diagnostics: list[dict[str, Any]] | None = None,
        detail: Any = None,
        hint: str = "",
    ) -> None:
        super().__init__(message)
        self.message: str = str(message)
        self.status_code: int = int(status_code)
        self.code: str = str(code or "")
        self.diagnostics: list[dict[str, Any]] = list(diagnostics) if diagnostics else []
        self.detail: Any = detail
        self.hint: str = str(hint or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "status_code": self.status_code,
            "code": self.code,
            "diagnostics": list(self.diagnostics),
            "detail": self.detail,
            "hint": self.hint,
        }


def is_safety_critical_error(err: BridgeError) -> bool:
    """Return True when a BridgeError represents a SAFETY_CRITICAL confirmation gate."""
    if err.code.upper() in _SAFETY_CODES:
        return True
    for diag in err.diagnostics:
        if isinstance(diag, dict) and str(diag.get("code") or "").upper() in _SAFETY_CODES:
            return True
    if isinstance(err.detail, dict):
        if str(err.detail.get("code") or "").upper() in _SAFETY_CODES:
            return True
        if str(err.detail.get("risk_level") or "").upper() == "SAFETY_CRITICAL":
            return True
    msg_upper = err.message.upper()
    return "SAFETY_CRITICAL" in msg_upper or "SAFETY_CONFIRMATION_REQUIRED" in msg_upper


def exit_code_for_error(err: BridgeError) -> int:
    """Map BridgeError to semantic CLI exit codes (2=spec/gate, 3=safety, 4=env/transport)."""
    if is_safety_critical_error(err):
        return 3
    upper_code = err.code.upper()
    if upper_code in {
        "TRANSPORT_UNREACHABLE",
        "INVALID_CONFIG",
        "ENV_ERROR",
        "MCP_UNAVAILABLE",
        "UNAUTHORIZED",
        "AUTH_MISCONFIGURED",
        "FORBIDDEN",
        "LLM_REQUIRED",
    }:
        return 4
    if err.status_code in {401, 403} and upper_code != "AI_CODEGEN_FORBIDDEN":
        return 4
    if err.status_code in {500, 502, 503, 504}:
        return 4
    return 2


def _normalize_diagnostics(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(dict(item))
        else:
            out.append({"message": str(item)})
    return out


def _build_http_error(status_code: int, content: bytes, url: str = "") -> BridgeError:
    text = content.decode("utf-8", errors="replace") if content else ""
    body: Any = None
    try:
        body = json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        body = None

    message = f"HTTP {status_code}"
    code = ""
    diagnostics: list[dict[str, Any]] = []
    detail: Any = body if body is not None else text
    hint = ""

    if isinstance(body, dict):
        if "detail" in body:
            raw_detail = body["detail"]
            detail = raw_detail
            if isinstance(raw_detail, dict):
                diagnostics = _normalize_diagnostics(raw_detail.get("diagnostics"))
                code = str(raw_detail.get("code") or body.get("code") or "")
                hint = str(raw_detail.get("hint") or body.get("hint") or "")
                if raw_detail.get("state") == "conflict" and not code:
                    code = "conflict"
                message = str(
                    raw_detail.get("message")
                    or raw_detail.get("error")
                    or raw_detail.get("detail")
                    or ("Proposal conflict with current version" if code == "conflict" else f"HTTP {status_code}")
                )
            elif isinstance(raw_detail, list):
                diagnostics = _normalize_diagnostics(raw_detail)
                code = str(body.get("code") or body.get("error") or "validation_error")
                message = "; ".join(
                    str(d.get("msg") or d.get("message") or d) for d in diagnostics
                ) or f"HTTP {status_code}"
            else:
                message = str(raw_detail or f"HTTP {status_code}")
                code = str(body.get("code") or body.get("error") or "")
                diagnostics = _normalize_diagnostics(body.get("diagnostics"))
                hint = str(body.get("hint") or "")
        elif isinstance(body.get("error"), dict):
            err_obj = body["error"]
            detail = err_obj
            diagnostics = _normalize_diagnostics(err_obj.get("diagnostics"))
            code = str(err_obj.get("code") or body.get("code") or "")
            hint = str(err_obj.get("hint") or "")
            message = str(err_obj.get("message") or err_obj.get("error") or f"HTTP {status_code}")
        else:
            diagnostics = _normalize_diagnostics(body.get("diagnostics"))
            code = str(body.get("code") or body.get("error") or "")
            hint = str(body.get("hint") or "")
            message = str(body.get("message") or body.get("error") or text or f"HTTP {status_code}")
    elif text.strip():
        message = text.strip()

    if not code and diagnostics:
        for item in diagnostics:
            if item.get("code"):
                code = str(item["code"])
                break

    if not code:
        fallback_codes = {
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            409: "conflict",
            422: "validation_error",
            503: "service_unavailable",
        }
        code = fallback_codes.get(status_code, f"http_{status_code}")

    err = BridgeError(
        message,
        status_code=status_code,
        code=code,
        diagnostics=diagnostics,
        detail=detail,
        hint=hint,
    )
    if not err.hint and is_safety_critical_error(err):
        err.hint = "Safety-critical confirmation required; re-run with --confirm-safety-critical after review."
    elif not err.hint and status_code == 401:
        err.hint = f"Provide a valid API key via --api-key or OPENCONTROL_API_KEY ({url})."
    return err


class AutoBridgeClient:
    """Dual-mode client supporting live Gateway HTTP and in-process FastAPI direct ASGI."""

    def __init__(
        self,
        *,
        mode: Literal["auto", "http", "direct"] = "auto",
        gateway_url: str = "",
        api_key: str = "",
        timeout_s: float = 60.0,
    ) -> None:
        raw_mode = (mode or "auto").strip().lower()
        if raw_mode == "auto":
            env_mode = os.getenv("OPENCONTROL_MODE", "").strip().lower()
            if env_mode:
                raw_mode = env_mode
        if raw_mode not in _VALID_MODES:
            raise BridgeError(
                f"Invalid bridge mode: {raw_mode!r}",
                status_code=0,
                code="INVALID_CONFIG",
                hint="Set OPENCONTROL_MODE or --mode to auto, http, or direct.",
            )
        self._mode: Literal["auto", "http", "direct"] = raw_mode  # type: ignore[assignment]
        resolved_url = (gateway_url or os.getenv("OPENCONTROL_GATEWAY_URL", "") or "http://127.0.0.1:8000").strip()
        self.gateway_url: str = resolved_url.rstrip("/")
        self.api_key: str = (api_key or os.getenv("OPENCONTROL_API_KEY", "")).strip()
        self.timeout_s: float = float(timeout_s)
        self._resolved_mode: Literal["http", "direct"] | None = None
        self._http_client: httpx.Client | None = None
        self._direct_client: Any = None

    def _headers(self) -> dict[str, str]:
        if self.api_key:
            return {"x-api-key": self.api_key}
        return {}

    def _probe_health(self) -> bool:
        try:
            with httpx.Client(timeout=HEALTH_PROBE_TIMEOUT_S) as probe:
                resp = probe.get(f"{self.gateway_url}/health", headers=self._headers())
            if resp.status_code != 200:
                return False
            body = resp.json()
            return isinstance(body, dict) and (body.get("ok") is True or body.get("status") == "ok")
        except Exception:  # noqa: BLE001
            return False

    def _ensure_mode(self) -> Literal["http", "direct"]:
        if self._resolved_mode is not None:
            return self._resolved_mode
        if self._mode == "http":
            self._resolved_mode = "http"
        elif self._mode == "direct":
            self._resolved_mode = "direct"
        else:
            self._resolved_mode = "http" if self._probe_health() else "direct"
        return self._resolved_mode

    @property
    def active_mode(self) -> Literal["http", "direct"]:
        return self._ensure_mode()

    def _get_http_client(self) -> httpx.Client:
        if self._http_client is None:
            self._http_client = httpx.Client(timeout=self.timeout_s)
        return self._http_client

    def _get_direct_client(self) -> Any:
        if self._direct_client is None:
            from fastapi.testclient import TestClient

            from gateway.app.main import create_app

            self._direct_client = TestClient(create_app())
        return self._direct_client

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None
        if self._direct_client is not None:
            close_fn = getattr(self._direct_client, "close", None)
            if callable(close_fn):
                close_fn()
            self._direct_client = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _dispatch(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        data: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        clean_path = path if path.startswith("/") else f"/{path}"
        active = self._ensure_mode()
        kwargs: dict[str, Any] = {}
        headers = self._headers()
        if headers:
            kwargs["headers"] = headers
        if params is not None:
            kwargs["params"] = params
        if json_body is not None:
            kwargs["json"] = json_body
        if files is not None:
            kwargs["files"] = files
        if data is not None:
            kwargs["data"] = data

        if active == "http":
            url = f"{self.gateway_url}{clean_path}"
            try:
                resp = self._get_http_client().request(method.upper(), url, **kwargs)
            except httpx.HTTPError as exc:
                raise BridgeError(
                    f"Gateway unreachable at {self.gateway_url}: {exc}",
                    status_code=503,
                    code="TRANSPORT_UNREACHABLE",
                    detail=str(exc),
                    hint="Start the gateway service or retry with --mode direct.",
                ) from exc
        else:
            client = self._get_direct_client()
            resp = client.request(method.upper(), clean_path, **kwargs)

        resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
        return int(resp.status_code), resp_headers, bytes(resp.content)

    def request_raw(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> tuple[int, dict[str, str], bytes]:
        status_code, headers, content = self._dispatch(
            method,
            path,
            params=params,
            json_body=json_body,
        )
        if status_code >= 400:
            raise _build_http_error(status_code, content, path)
        return status_code, headers, content

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        status_code, _headers, content = self._dispatch(
            method,
            path,
            params=params,
            json_body=json_body,
            files=files,
            data=data,
        )
        if status_code >= 400:
            raise _build_http_error(status_code, content, path)

        if not content:
            return {}

        text = content.decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BridgeError(
                f"Invalid JSON response from {path}: {exc}",
                status_code=status_code,
                code="INVALID_RESPONSE",
                detail=text[:500],
            ) from exc

        if isinstance(payload, dict) and "ok" in payload:
            if payload.get("ok") is False:
                err_obj = payload.get("error") or payload.get("data") or payload
                if isinstance(err_obj, dict):
                    raise BridgeError(
                        str(err_obj.get("message") or err_obj.get("error") or "Gateway operation failed"),
                        status_code=status_code,
                        code=str(err_obj.get("code") or "GATEWAY_ERROR"),
                        diagnostics=_normalize_diagnostics(err_obj.get("diagnostics")),
                        detail=err_obj,
                        hint=str(err_obj.get("hint") or ""),
                    )
                raise BridgeError(
                    str(err_obj),
                    status_code=status_code,
                    code="GATEWAY_ERROR",
                    detail=payload,
                )
            if "data" in payload:
                inner = payload["data"]
                if inner is None:
                    return {}
                return inner  # type: ignore[return-value]
        return payload  # type: ignore[return-value]
