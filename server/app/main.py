"""Application assembly: REST API + MCP server + (later) the Genie web app, as one ASGI app."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager

from pathlib import Path

import anyio
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import security
from .api import router as api_router
from .db import Database
from .genie import routes as genie_routes
from .mcp_server import build_mcp
from .seed import seed_if_empty


def create_app(database: Database | None = None, *, llm=None, mcp_url: str | None = None):
    database = database or Database()
    mcp = build_mcp(database)
    mcp_app = mcp.streamable_http_app()  # also creates mcp.session_manager

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        database.create_all()
        with database.session() as db:
            seed_if_empty(db)
        async with mcp.session_manager.run():
            yield

    api = FastAPI(title="Twiggy", version="0.1.0", lifespan=lifespan)
    api.state.database = database
    api.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
        expose_headers=["mcp-session-id"],
    )

    @api.exception_handler(Exception)
    async def _unhandled(_req: Request, exc: Exception):
        return JSONResponse({"error": {"code": "INTERNAL", "message": "Something went wrong."}}, status_code=500)

    @api.exception_handler(RequestValidationError)
    async def _invalid(_req: Request, exc: RequestValidationError):
        issues = [{"field": ".".join(str(x) for x in e["loc"]), "problem": e["msg"]} for e in exc.errors()]
        return JSONResponse({"error": {"code": "INVALID_INPUT", "message": "Invalid request.", "detail": issues}}, status_code=422)

    @api.exception_handler(StarletteHTTPException)
    async def _http(_req: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"error": {"code": "HTTP_ERROR", "message": str(exc.detail)}}
        return JSONResponse(detail, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @api.get("/health")
    def health():
        return {"ok": True}

    api.include_router(api_router)
    api.include_router(genie_routes.router)
    genie_routes.attach(api, llm=llm, mcp_url=mcp_url or os.getenv("MCP_URL") or f"http://127.0.0.1:{os.getenv('PORT', '8787')}/mcp")

    web_dir = Path(__file__).resolve().parent.parent / "web"
    if web_dir.exists():
        api.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    async def mcp_gate(scope, receive, send):
        """Reject unauthenticated MCP calls before they reach the MCP server."""
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        parts = headers.get("authorization", "").split()
        raw = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else None

        def check() -> bool:
            with database.session() as db:
                return security.user_for_token(db, raw) is not None

        if scope["method"] == "OPTIONS" or await anyio.to_thread.run_sync(check):
            await mcp_app(scope, receive, send)
            return
        body = json.dumps({"error": {"code": "UNAUTHORIZED", "message": "A valid bearer token is required."}}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"www-authenticate", b'Bearer realm="twiggy"'),
            (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def root(scope, receive, send):
        if scope["type"] == "http" and (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
            await mcp_gate(scope, receive, send)
        else:
            await api(scope, receive, send)

    root.api = api  # type: ignore[attr-defined]
    root.database = database  # type: ignore[attr-defined]
    return root
