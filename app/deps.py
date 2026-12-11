from __future__ import annotations

import hmac

from fastapi import Depends, Header, HTTPException, Request

from .state import AppState
from .tenants import AuthContext


class APIError(HTTPException):
    """An error rendered in the OpenAI error envelope."""

    def __init__(self, status: int, message: str, type_: str, code: str | None = None, headers=None):
        super().__init__(status_code=status, detail=message, headers=headers)
        self.type = type_
        self.code = code


def get_state(request: Request) -> AppState:
    return request.app.state.gw


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def require_tenant(
    state: AppState = Depends(get_state),
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> AuthContext:
    raw = _bearer(authorization) or x_api_key
    if not raw:
        raise APIError(401, "Missing API key. Send 'Authorization: Bearer cg_...'.", "authentication_error", "missing_api_key")
    ctx = await state.tenants.authenticate(raw)
    if ctx is None:
        raise APIError(401, "Invalid or revoked API key.", "authentication_error", "invalid_api_key")
    return ctx


async def require_admin(
    state: AppState = Depends(get_state),
    authorization: str | None = Header(default=None),
    x_admin_key: str | None = Header(default=None),
) -> None:
    raw = x_admin_key or _bearer(authorization) or ""
    if not hmac.compare_digest(raw.encode(), state.settings.admin_api_key.encode()):
        raise APIError(401, "Admin key required.", "authentication_error", "invalid_admin_key")
