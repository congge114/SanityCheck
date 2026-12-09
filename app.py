from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from api.routes import AppServices, router as api_router
from api.ws import router as ws_router
from core.config import ConfigIOError
from core.paths import get_data_dir, get_static_dir
from core.version import APP_VERSION
from probe.codex_runner import CodexRunner
from probe.network import NetworkProbe

# Windows registries may omit .webp or corrupt .js/.css MIME mappings for StaticFiles.
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")


def create_app(
    data_dir: Path | None = None, codex_runner: CodexRunner | None = None, network_probe: NetworkProbe | None = None,
) -> FastAPI:
    services = AppServices(get_data_dir(data_dir), codex_runner, network_probe)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await services.initialize()
        try:
            yield
        finally:
            await services.close()

    app = FastAPI(title="SanityCheck", version=APP_VERSION, lifespan=lifespan)
    app.state.services = services

    @app.exception_handler(ConfigIOError)
    async def config_io_error_handler(_: Request, exc: ConfigIOError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc), "config_path": str(exc.path)},
            headers={"Cache-Control": "no-store"},
        )
    app.include_router(api_router)
    app.include_router(ws_router)

    static_dir = get_static_dir()
    index = static_dir / "index.html"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", include_in_schema=False)
    async def home() -> Response:
        if index.is_file():
            return FileResponse(index)
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>SanityCheck</title>'
            '<main><h1>SanityCheck</h1><p>本地诊断服务已就绪。</p><a href="/docs">API 文档</a></main></html>'
        )

    @app.get("/companion", include_in_schema=False)
    async def companion() -> Response:
        page = static_dir / "companion.html"
        if page.is_file():
            return FileResponse(page)
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>SanityCheck Companion</title>'
            '<main><h1>SanityCheck 桌面伴侣</h1><p>桌面伴侣页面暂不可用。</p><a href="/">主面板</a></main></html>'
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        icon = static_dir / "favicon.png"
        if icon.is_file():
            return FileResponse(icon, media_type="image/png")
        return Response(status_code=204)

    return app
