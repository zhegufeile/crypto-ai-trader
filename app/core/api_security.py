"""Protect the dashboard and trading API when exposed outside development."""

import base64
import hmac

from fastapi import Request
from fastapi.responses import JSONResponse

from app.config import get_settings


async def require_api_auth(request: Request, call_next):
    settings = get_settings()
    if request.url.path in {"/health", "/health/ready"}:
        return await call_next(request)
    if settings.env != "prod" and settings.use_simulation:
        return await call_next(request)
    expected = settings.admin_api_token
    if not expected:
        return JSONResponse({"detail": "ADMIN_API_TOKEN must be configured"}, status_code=503)
    header = request.headers.get("authorization", "")
    supplied = ""
    if header.startswith("Bearer "):
        supplied = header[7:]
    elif header.startswith("Basic "):
        try:
            username, supplied = base64.b64decode(header[6:], validate=True).decode().split(":", 1)
            if username != "admin":
                supplied = ""
        except (ValueError, UnicodeDecodeError):
            supplied = ""
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        return JSONResponse({"detail": "authentication required"}, status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Trader", charset="UTF-8"'})
    return await call_next(request)
