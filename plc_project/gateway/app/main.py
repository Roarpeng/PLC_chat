"""openControl Gateway application factory.

Standalone FastAPI service for openControl blueprint authoring, AF compilation,
Siemens TIA V19 & standard CODESYS V3.5 export, and read-only runtime debugging.
"""

from __future__ import annotations

import hmac
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from agents.plc.mcp_server import build_streamable_http_app, create_mcp_server
from gateway.app.config import _DEFAULT_DEV_API_KEY, _DEFAULT_JWT_SECRET, get_settings
from gateway.app.routers import llm_config, opencontrol_extensions, runtime_debug, station_workspace
from opencontrol_shared import configure_logging


class _McpMountApp:
    """ASGI adapter delegating `/mcp` and `/mcp/` cleanly to Streamable HTTP."""

    def __init__(self, asgi_app: ASGIApp) -> None:
        self.app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if path in {"/mcp/", "", "/"}:
                scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await self.app(scope, receive, send)


class ApiKeyAuthMiddleware:
    """ASGI middleware enforcing API-key auth on HTTP and WebSocket connections when active."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        auth_active = settings.auth_api_keys_enabled and (not settings.is_dev or settings.require_auth)
        if not auth_active:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if scope_type == "http" and path.rstrip("/") == "/health":
            await self.app(scope, receive, send)
            return
        if scope_type == "http" and scope.get("method", "").upper() == "OPTIONS":
            await self.app(scope, receive, send)
            return

        expected = settings.dev_api_key
        if not settings.is_dev and (
            expected == _DEFAULT_DEV_API_KEY
            or not expected.strip()
            or settings.jwt_secret == _DEFAULT_JWT_SECRET
            or not settings.jwt_secret.strip()
        ):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": "Server auth misconfigured"})
                return
            resp = JSONResponse(
                status_code=500,
                content={"error": "auth_misconfigured", "detail": "Default credentials are forbidden outside dev"},
            )
            await resp(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        candidate = ""
        if b"x-api-key" in headers:
            candidate = headers[b"x-api-key"].decode("latin-1").strip()
        elif b"authorization" in headers:
            auth_val = headers[b"authorization"].decode("latin-1").strip()
            if auth_val.lower().startswith("bearer "):
                candidate = auth_val[7:].strip()

        if not candidate and scope_type == "websocket":
            qs = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
            api_keys = qs.get("api_key") or []
            if api_keys:
                candidate = api_keys[0].strip()

        if not candidate or not expected or not hmac.compare_digest(
            candidate.encode("utf-8"), expected.encode("utf-8")
        ):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": "Unauthorized"})
                return
            resp = JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "detail": "Invalid or missing API key"},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger("plc.gateway")
    logger.info("PLC Gateway started in env=%s", settings.env)
    mcp_server = getattr(app.state, "mcp_server", None)
    mcp_mount = getattr(app.state, "mcp_mount", None)
    if (
        mcp_server is not None
        and mcp_mount is not None
        and getattr(mcp_server.session_manager, "_has_started", False)
    ):
        mcp_mount.app = build_streamable_http_app(mcp_server, streamable_http_path="/mcp")
    try:
        if mcp_server is not None:
            async with mcp_server.session_manager.run():
                yield
        else:
            yield
    finally:
        try:
            from gateway.app.services.plc import runtime_debug as runtime_svc

            await runtime_svc.disconnect()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to close OPC UA session on shutdown: %s", exc)
        try:
            from gateway.app.services.plc import openness_session

            openness_session.stop_session()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to stop resident Openness process on shutdown: %s", exc)
        logger.info("PLC Gateway stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="openControl Gateway",
        version="0.1.0",
        description="openControl — Vendor-neutral AF Blueprint, Siemens TIA V19 & Standard CODESYS V3.5 Export API",
        lifespan=lifespan,
    )

    _ai_codegen_forbidden_paths = {
        "/api/v1/plc/canvas/chat-ops",
        "/api/v1/plc/canvas/fix-loop",
    }

    @app.middleware("http")
    async def block_legacy_ai_codegen(request: Request, call_next):
        if (
            not get_settings().allow_legacy_ai_codegen
            and request.method.upper() == "POST"
            and request.url.path.rstrip("/") in _ai_codegen_forbidden_paths
        ):
            return JSONResponse(
                status_code=403,
                content={
                    "error": "ai_codegen_forbidden",
                    "detail": "严禁 AI 直接生成或修改 PLC 代码；请通过蓝图工作台修改蓝图后由确定性编译器生成。",
                },
            )
        return await call_next(request)

    app.add_middleware(ApiKeyAuthMiddleware)

    cors_origins = settings.cors_origin_list or ["http://127.0.0.1:5173", "http://localhost:5173"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials="*" not in cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID", "Mcp-Session-Id"],
    )

    app.include_router(runtime_debug.router)
    app.include_router(station_workspace.router)
    app.include_router(opencontrol_extensions.router)
    app.include_router(llm_config.router)

    mcp_server = create_mcp_server(mode="direct")
    mcp_http_app = build_streamable_http_app(mcp_server, streamable_http_path="/mcp")
    mcp_mount = _McpMountApp(mcp_http_app)
    app.state.mcp_server = mcp_server
    app.state.mcp_mount = mcp_mount
    app.router.routes.append(Route("/mcp", endpoint=mcp_mount))
    app.router.routes.append(Route("/mcp/", endpoint=mcp_mount))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "plc-gateway"}

    @app.get("/")
    async def root() -> dict[str, str]:
        return {
            "service": "plc-gateway",
            "docs": "/docs",
            "plc_api": "/api/v1/plc/jobs",
        }

    return app


app = create_app()


def run() -> None:
    """Console entrypoint: plc-gateway."""
    import uvicorn

    settings = get_settings()
    host = os.getenv("GATEWAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    uvicorn.run(
        "gateway.app.main:app",
        host=host,
        port=8000,
        reload=settings.is_dev,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
