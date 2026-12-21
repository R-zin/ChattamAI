"""FastAPI application entrypoint.

Boots the RAG system on startup and exposes the compliance API.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings

from app.routes import auth as auth_routes
from app.routes import rag as rag_routes
from app.routes import amendments as amendment_routes
from app.routes import rag_v2 as rag_v2_routes
from app.routes import applications as application_routes

_DIST_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.rag.system import RAGSystem

    # Build the system eagerly so readiness is known at startup.
    app.state.rag = RAGSystem()

    # Create auth/DB tables on startup. Best-effort: a missing/unreachable DB is
    # logged and never breaks the RAG boot (the RAG path does not use the DB).
    from app.services.database_init import init_db_safe

    init_db_safe()

    # Seed KBR docs and build the index in the background if it is empty.
    from app.bootstrap import start_background_ingest

    start_background_ingest(app.state.rag)

    # Periodically check official sources for new KBR amendments (staged for review).
    from app.amendments.scheduler import (
        start_amendment_scheduler,
        stop_amendment_scheduler,
    )

    start_amendment_scheduler(app)

    yield

    stop_amendment_scheduler()


app = FastAPI(
    title="ChattamAI — Kerala Building Rules Compliance RAG",
    description=(
        "Upload building plans and compare them against the Kerala Building "
        "Rules using a LangGraph-orchestrated RAG pipeline."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

cors_setting = get_settings().cors_origins
origins = [o.strip() for o in cors_setting.split(",") if o.strip()]
if not origins:
    origins = ["*"]

allow_creds = origins != ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=allow_creds,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Enforce defense-in-depth HTTP security headers (OWASP Security Misconfiguration)."""
    response = await call_next(request)
    headers = response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["X-XSS-Protection"] = "1; mode=block"
    headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.scheme == "https":
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    # Strict Content-Security-Policy supporting Google OAuth and Swagger Docs CDN
    csp_directives = [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://accounts.google.com https://apis.google.com https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net",
        "font-src 'self' https://fonts.gstatic.com data:",
        "img-src 'self' data: https: blob:",
        "connect-src 'self' https://accounts.google.com https://oauth2.googleapis.com https://www.googleapis.com https://integrate.api.nvidia.com",
        "frame-src 'self' https://accounts.google.com",
        "object-src 'none'",
        "base-uri 'self'",
    ]
    headers["Content-Security-Policy"] = "; ".join(csp_directives)
    return response


_RATE_LIMIT_BUCKETS: dict = defaultdict(list)
_SENSITIVE_PREFIXES = (
    "/auth/login",
    "/auth/register",
    "/auth/google",
    "/auth/totp",
    "/api/check",
    "/api/ingest",
    "/api/amendments",
    "/api/rules",
    "/api/v2",
)
_RATE_LIMIT_MAX_KEYS = 5000


def reset_rate_limits() -> None:
    """Clear in-memory rate-limiting buckets (useful for tests and maintenance)."""
    _RATE_LIMIT_BUCKETS.clear()


def client_ip_for(request: Request, trusted_proxies: int) -> str:
    """Best-effort client IP that a caller cannot spoof.

    ``X-Forwarded-For`` is ``client, proxy1, ..., proxyN`` where each proxy
    appends the address it received the request from. Only the last
    ``trusted_proxies`` entries were written by infrastructure we trust, so the
    client is the entry that many positions from the right; anything left of it
    is attacker-controlled. With no trusted proxies the header is ignored.
    """
    peer = request.client.host if request.client else "127.0.0.1"
    if trusted_proxies <= 0:
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    if len(hops) < trusted_proxies:
        return peer
    return hops[-trusted_proxies]


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if any(path.startswith(p) for p in _SENSITIVE_PREFIXES):
        client_ip = client_ip_for(request, get_settings().trusted_proxy_count)
        now = time.time()
        window = 60.0
        max_requests = get_settings().rate_limit_per_minute

        # Prevent unbounded memory growth if accessed from many distinct IPs
        if len(_RATE_LIMIT_BUCKETS) > _RATE_LIMIT_MAX_KEYS:
            stale_ips = [
                ip
                for ip, timestamps in _RATE_LIMIT_BUCKETS.items()
                if not timestamps or now - timestamps[-1] >= window
            ]
            for ip in stale_ips:
                _RATE_LIMIT_BUCKETS.pop(ip, None)

        history = _RATE_LIMIT_BUCKETS[client_ip]
        # Keep only timestamps within window
        history = [t for t in history if now - t < window]
        if len(history) >= max_requests:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please slow down."},
            )
        history.append(now)
        _RATE_LIMIT_BUCKETS[client_ip] = history

    return await call_next(request)


app.include_router(rag_routes.router)
app.include_router(rag_v2_routes.router)
app.include_router(application_routes.router)
app.include_router(amendment_routes.router)
app.include_router(auth_routes.auth_router)

# Mount frontend assets if the built frontend distribution exists
if (_DIST_DIR / "assets").exists():
    app.mount(
        "/assets", StaticFiles(directory=str(_DIST_DIR / "assets")), name="assets"
    )


@app.get("/")
def root(request: Request):
    accept = request.headers.get("accept", "")
    index_file = _DIST_DIR / "index.html"
    if "text/html" in accept and index_file.exists():
        return FileResponse(str(index_file))
    return {
        "service": "ChattamAI RAG",
        "docs": "/docs",
        "endpoints": {
            "health": "/api/health",
            "ingest": "/api/ingest",
            "check": "/api/check",
        },
    }


_API_PREFIXES = ("api", "auth")


def _is_api_path(full_path: str) -> bool:
    first = full_path.strip("/").split("/", 1)[0]
    return first in _API_PREFIXES


@app.get("/{full_path:path}")
def spa_fallback(request: Request, full_path: str):
    # Unknown API paths must be a JSON 404, never the SPA shell with a 200: API
    # clients and health probes would otherwise mistake HTML for a valid reply.
    if _is_api_path(full_path):
        raise HTTPException(status_code=404, detail="Not found")
    # Serve static root files if present and strictly contained within _DIST_DIR
    try:
        resolved_dist = _DIST_DIR.resolve()
        target = (_DIST_DIR / full_path).resolve()
        if target.is_relative_to(resolved_dist) and target.is_file():
            return FileResponse(str(target))
    except (ValueError, RuntimeError):
        pass
    # Otherwise fallback to index.html for SPA client-side routing
    index_file = _DIST_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="Not found")
