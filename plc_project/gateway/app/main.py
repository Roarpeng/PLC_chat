"""openControl Gateway application factory.

Standalone FastAPI service for openControl blueprint authoring, AF compilation,
Siemens TIA V19 & standard CODESYS V3.5 export, and read-only runtime debugging.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from gateway.app.config import get_settings
from gateway.app.routers import opencontrol_extensions, runtime_debug, station_workspace
from opencontrol_shared import configure_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger("plc.gateway")
    logger.info("PLC Gateway started in env=%s", settings.env)
    try:
        yield
    finally:
        logger.info("PLC Gateway stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="openControl Gateway",
        version="0.1.0",
        description="openControl — Vendor-neutral AF Blueprint, Siemens TIA V19 & Standard CODESYS V3.5 Export API",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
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

    app.include_router(runtime_debug.router)
    app.include_router(station_workspace.router)
    app.include_router(opencontrol_extensions.router)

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
    uvicorn.run(
        "gateway.app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.is_dev,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    run()
