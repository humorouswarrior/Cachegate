"""Cachegate: an OpenAI-compatible LLM gateway with semantic caching on Redis."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Settings, get_settings
from .deps import APIError
from .routes import admin, chat, demo
from .state import build_state
from .usage import ALL, FLOAT_FIELDS, INT_FIELDS

STATIC = Path(__file__).parent / "static"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if settings.admin_api_key == "dev-admin-key":
        logging.getLogger("cachegate").warning("ADMIN_API_KEY is the default dev value; set it before deploying")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.gw = await build_state(settings)
        yield
        await app.state.gw.close()

    app = FastAPI(
        title="Cachegate",
        version=__version__,
        description="OpenAI-compatible LLM gateway with multi-tenant keys, rate limiting, "
        "usage metering and semantic caching on Redis.",
        lifespan=lifespan,
    )

    @app.exception_handler(APIError)
    async def _api_error(_: Request, exc: APIError):
        return JSONResponse(
            {"error": {"message": exc.detail, "type": exc.type, "code": exc.code}},
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
        msg = f"{loc}: {first.get('msg', 'invalid request')}" if loc else first.get("msg", "invalid request")
        return JSONResponse(
            {"error": {"message": msg, "type": "invalid_request_error", "code": "invalid_request"}},
            status_code=400,
        )

    app.include_router(chat.router)
    app.include_router(admin.router)
    app.include_router(demo.router)

    @app.get("/healthz", tags=["ops"])
    async def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["ops"])
    async def readyz(request: Request):
        try:
            await request.app.state.gw.redis.ping()
        except Exception as e:  # pragma: no cover - exercised manually
            return JSONResponse({"status": "unavailable", "error": str(e)}, status_code=503)
        return {"status": "ready"}

    @app.get("/metrics", tags=["ops"], response_class=PlainTextResponse)
    async def metrics(request: Request):
        """Prometheus exposition of today's global counters."""
        rows = await request.app.state.gw.usage.daily(ALL, 1)
        today = rows[-1]
        lines = []
        for f in INT_FIELDS + FLOAT_FIELDS:
            name = f"cachegate_{f}_today"
            lines += [f"# TYPE {name} gauge", f"{name} {today[f]}"]
        lines += ["# TYPE cachegate_cache_entries gauge", f"cachegate_cache_entries {await request.app.state.gw.cache.size()}"]
        return "\n".join(lines) + "\n"

    @app.get("/", include_in_schema=False)
    async def root():
        return RedirectResponse("/dashboard/")

    @app.get("/api/config", include_in_schema=False)
    async def public_config(request: Request):
        gw = request.app.state.gw
        return {
            "providers": gw.router.configured,
            "default_provider": settings.default_provider,
            "semantic_threshold": settings.effective_semantic_threshold,
            "embedding_backend": settings.embedding_backend,
            "models": [m["id"] for m in gw.router.models(settings.allowed_model_set)],
            "demo_signup": settings.demo_signup,
        }

    app.mount("/dashboard", StaticFiles(directory=STATIC, html=True), name="dashboard")
    return app


app = create_app()
