"""The control panel has no login, so it only answers local requests.

The Host check stops DNS rebinding; the Origin check stops another website in the
same browser from driving the controls.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import RequestResponseEndpoint

LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


def _is_local(netloc: str) -> bool:
    try:
        return urlsplit(f"//{netloc}").hostname in LOCAL_HOSTNAMES
    except ValueError:
        return False


def _is_public_mode() -> bool:
    return os.environ.get("VERIMESH_PUBLIC", "").lower() in {"1", "true", "yes"}


def rejection_reason(request: Request) -> str | None:
    host = request.headers.get("host", "")
    public = _is_public_mode()
    if not public and not _is_local(host):
        return "Host header is not a local address."
    origin = request.headers.get("origin")
    if request.method in SAFE_METHODS or origin is None:
        return None
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:
        netloc = ""
    if netloc == host and (public or _is_local(netloc)):
        return None
    return "Origin is not this control panel."


def install_security(app: FastAPI) -> None:
    @app.middleware("http")
    async def local_only(request: Request, call_next: RequestResponseEndpoint) -> Response:
        reason = rejection_reason(request)
        if reason:
            return JSONResponse({"error": "forbidden", "message": reason}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Cache-Control", "no-store")
        return response
