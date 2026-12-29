"""FastAPI router for multi-provider LLM configuration, model discovery, and connectivity tests."""
from __future__ import annotations

import hmac
import ipaddress
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from gateway.app.config import get_settings
from gateway.app.services.plc import llm_providers

router = APIRouter(prefix="/api/v1/plc/llm", tags=["opencontrol-llm"])

_LOOPBACK_HOSTS = frozenset({"", "127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1"})


def _is_loopback_client(host: str) -> bool:
    norm = (host or "").strip().lower().strip("[]")
    if norm in _LOOPBACK_HOSTS:
        return True
    try:
        ip_obj = ipaddress.ip_address(norm)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        return ip_obj.is_loopback
    except ValueError:
        return False


def require_llm_config_access(request: Request) -> None:
    """Permit loopback clients unconditionally; require valid x-api-key for non-loopback callers."""
    client_host = (request.client.host if request.client else "") or ""
    if _is_loopback_client(client_host):
        return
    expected = get_settings().dev_api_key.strip()
    candidate = (request.headers.get("x-api-key") or "").strip()
    if not candidate or not expected or not hmac.compare_digest(
        candidate.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            status_code=403,
            detail="LLM configuration endpoints require loopback access or a valid x-api-key",
        )


def _ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, RuntimeError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    raise exc


class ProviderCreateIn(BaseModel):
    id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=120)
    preset_id: str = Field(default="custom_openai", max_length=64)
    protocol: Literal["openai_compatible", "anthropic", "gemini", "ollama"] = "openai_compatible"
    base_url: str = Field(default="", max_length=512)
    model: str = Field(default="", max_length=256)
    secret_mode: Literal["keychain", "env_var", "none"] = "keychain"
    api_key: str | None = Field(default=None, max_length=2048)
    api_key_env: str = Field(default="", max_length=128)
    allow_lan: bool = False
    is_active: bool = False
    role_bindings: list[str] | dict[str, Any] | None = None
    discovered_models: list[str] = Field(default_factory=list)


class ProviderUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    preset_id: str | None = Field(default=None, max_length=64)
    protocol: Literal["openai_compatible", "anthropic", "gemini", "ollama"] | None = None
    base_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=256)
    secret_mode: Literal["keychain", "env_var", "none"] | None = None
    api_key: str | None = Field(default=None, max_length=2048)
    api_key_env: str | None = Field(default=None, max_length=128)
    clear_secret: bool = False
    allow_lan: bool | None = None
    is_active: bool | None = None
    role_bindings: list[str] | dict[str, Any] | None = None
    discovered_models: list[str] | None = None


class ProviderActivateIn(BaseModel):
    role: Literal["default", "fast", "reasoning"] | None = None
    roles: list[Literal["default", "fast", "reasoning"]] | None = None
    role_bindings: list[Literal["default", "fast", "reasoning"]] | dict[str, str] | None = None


class DiscoverModelsIn(BaseModel):
    provider_id: str | None = Field(default=None, max_length=64)
    preset_id: str | None = Field(default=None, max_length=64)
    protocol: Literal["openai_compatible", "anthropic", "gemini", "ollama"] | None = None
    base_url: str | None = Field(default=None, max_length=512)
    secret_mode: Literal["keychain", "env_var", "none"] | None = None
    api_key: str | None = Field(default=None, max_length=2048)
    api_key_env: str | None = Field(default=None, max_length=128)
    allow_lan: bool | None = None


class TestProviderIn(BaseModel):
    provider_id: str | None = Field(default=None, max_length=64)
    preset_id: str | None = Field(default=None, max_length=64)
    protocol: Literal["openai_compatible", "anthropic", "gemini", "ollama"] | None = None
    base_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=256)
    secret_mode: Literal["keychain", "env_var", "none"] | None = None
    api_key: str | None = Field(default=None, max_length=2048)
    api_key_env: str | None = Field(default=None, max_length=128)
    allow_lan: bool | None = None
    check_json_mode: bool = True


@router.get("/presets")
def get_llm_presets() -> dict[str, Any]:
    return _ok({"presets": llm_providers.list_presets()})


@router.get("/providers", dependencies=[Depends(require_llm_config_access)])
def get_llm_providers() -> dict[str, Any]:
    return _ok(llm_providers.list_providers())


@router.post("/providers", dependencies=[Depends(require_llm_config_access)])
def create_llm_provider(body: ProviderCreateIn) -> dict[str, Any]:
    try:
        created = llm_providers.create_provider(body.model_dump())
        return _ok({"provider": created, **llm_providers.list_providers()})
    except (KeyError, ValueError) as exc:
        _raise_http(exc)


@router.put("/providers/{provider_id}", dependencies=[Depends(require_llm_config_access)])
def update_llm_provider(provider_id: str, body: ProviderUpdateIn) -> dict[str, Any]:
    try:
        updated = llm_providers.update_provider(provider_id, body.model_dump(exclude_unset=True))
        return _ok({"provider": updated, **llm_providers.list_providers()})
    except (KeyError, ValueError) as exc:
        _raise_http(exc)


@router.delete("/providers/{provider_id}", dependencies=[Depends(require_llm_config_access)])
def delete_llm_provider(provider_id: str) -> dict[str, Any]:
    try:
        deleted = llm_providers.delete_provider(provider_id)
        return _ok({**deleted, **llm_providers.list_providers()})
    except (KeyError, ValueError) as exc:
        _raise_http(exc)


@router.post("/providers/{provider_id}/activate", dependencies=[Depends(require_llm_config_access)])
def activate_llm_provider(
    provider_id: str,
    body: ProviderActivateIn | None = None,
) -> dict[str, Any]:
    try:
        opts = body or ProviderActivateIn()
        activated = llm_providers.activate_provider(
            provider_id,
            role=opts.role,
            roles=opts.roles,
            role_bindings=opts.role_bindings,
        )
        return _ok({"provider": activated, **llm_providers.list_providers()})
    except (KeyError, ValueError) as exc:
        _raise_http(exc)


@router.post("/providers/discover-models", dependencies=[Depends(require_llm_config_access)])
def discover_llm_models(body: DiscoverModelsIn) -> dict[str, Any]:
    try:
        return _ok(llm_providers.discover_models(body.model_dump(exclude_unset=True)))
    except (KeyError, ValueError, RuntimeError) as exc:
        _raise_http(exc)


@router.post("/providers/test", dependencies=[Depends(require_llm_config_access)])
def test_llm_provider(body: TestProviderIn) -> dict[str, Any]:
    try:
        return _ok(llm_providers.test_provider_connection(body.model_dump(exclude_unset=True)))
    except (KeyError, ValueError) as exc:
        _raise_http(exc)
