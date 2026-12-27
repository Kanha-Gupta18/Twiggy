"""ASGI entrypoint: one process serves the Commerce REST API, the MCP server (/mcp) and the Genie web app.

Run locally:   uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import chat, routes
from app.config import WEB_DIR, settings
from app.db import init_db
from app.mcp_server import BearerAuthMiddleware, mcp
from app.seed import seed_if_empty
from app.services.errors import CommerceError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# Build the MCP Streamable HTTP app first: this also creates mcp.session_manager.
mcp_http_app = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    seed_if_empty()
    async with mcp.session_manager.run():  # sub-app lifespans don't run when mounted, so run it here
        yield


app = FastAPI(title="Twiggy Commerce API + MCP + Genie", version="1.0.0", lifespan=lifespan)


@app.exception_handler(CommerceError)
async def commerce_error_handler(_: Request, exc: CommerceError):
    return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict()})


@app.get("/healthz", tags=["meta"])
def healthz():
    return {"ok": True, "mcp": "/mcp", "model": settings.LLM_MODEL, "llm_configured": bool(settings.LLM_API_KEY)}


app.include_router(routes.router)
app.include_router(chat.router)

# Genie web app (static, no build step)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


# MCP endpoint: the mounted app owns the route "/mcp". Mounted last so it never shadows API routes.
app.mount("/", mcp_http_app)

# Outermost first: CORS (browser-based MCP Inspector) then bearer auth for /mcp.
app.add_middleware(BearerAuthMiddleware, path_prefix="/mcp")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
    expose_headers=["mcp-session-id", "mcp-protocol-version"],
)
