"""Authentication routes for Atlas OS API.

POST   /v1/auth/login              — exchange username+password for JWTs (rate-limited)
POST   /v1/auth/refresh            — refresh via refresh_token or active Bearer JWT
POST   /v1/auth/logout             — revoke current JWT
GET    /v1/auth/me                 — return current user info
POST   /v1/auth/users              — create user (admin only)
POST   /v1/auth/pair/start         — generate 6-digit PIN on kiosk (admin or localhost)
POST   /v1/auth/pair/complete      — exchange 6-digit PIN for Role.USER device token
GET    /v1/auth/devices            — list paired LAN devices (admin only)
DELETE /v1/auth/devices/{id}       — revoke paired LAN device (admin only)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from atlas.auth.manager import RateLimitExceededError
from atlas.auth.middleware import get_current_user, require_admin
from atlas.auth.models import LoginRequest, RefreshRequest, Role, TokenResponse, User

router = APIRouter(prefix="/auth", tags=["auth"])


class PairStartRequest(BaseModel):
    device_hint: str = ""


class PairCompleteRequest(BaseModel):
    pin: str
    device_name: str = "lan-client"


def _client_ip(request: Request) -> str:
    return getattr(getattr(request, "client", None), "host", "") or ""


@router.post("/login", response_model=TokenResponse)
async def login(request: Request, body: LoginRequest) -> TokenResponse:
    """Authenticate with username and password. Returns JWT access + refresh tokens."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service not initialised",
        )

    try:
        token = auth_mgr.authenticate(body, client_ip=_client_ip(request))
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    if token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token


@router.post("/logout")
async def logout(
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, str]:
    """Revoke the current JWT immediately."""
    authorization = request.headers.get("Authorization", "")
    token = authorization[7:] if authorization.startswith("Bearer ") else ""

    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr and token:
        auth_mgr.revoke_token(token)

    return {"detail": f"User '{user.username}' logged out successfully"}


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    request: Request,
    body: RefreshRequest | None = None,
) -> TokenResponse:
    """Issue a new token pair using a refresh_token or valid Bearer access JWT."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service not initialised",
        )

    if body and body.refresh_token:
        resp = auth_mgr.refresh_with_token(body.refresh_token)
        if resp is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired refresh token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return resp

    user = get_current_user(request)
    record = auth_mgr._users.get(user.username)
    if record is None or not record.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return auth_mgr._issue_token(record)


@router.get("/me", response_model=dict)
async def me(user: User = Depends(get_current_user)) -> dict[str, Any]:
    """Return the currently authenticated user's info."""
    return {
        "username": user.username,
        "role": user.role.value,
        "is_active": user.is_active,
    }


@router.post("/users")
async def create_user(
    request: Request,
    body: dict[str, Any],
    admin: User = Depends(require_admin),
) -> dict[str, str]:
    """Create a new user (admin only)."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(status_code=503, detail="Auth service unavailable")

    username = str(body.get("username", ""))
    password = str(body.get("password", ""))
    role_str = str(body.get("role", "user"))

    if not username or not password:
        raise HTTPException(status_code=400, detail="username and password required")

    try:
        role = Role(role_str)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role_str}") from exc

    try:
        new_user = auth_mgr.create_user(username, password, role)
        return {"username": new_user.username, "role": new_user.role.value}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/pair/start")
async def pair_start(
    request: Request,
    body: PairStartRequest | None = None,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """Generate a single-use 6-digit pairing PIN (admin only)."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(status_code=503, detail="Auth service unavailable")
    challenge = auth_mgr.start_pairing(body.device_hint if body else "")
    return {
        "challenge_id": challenge.challenge_id,
        "pin": challenge.pin,
        "expires_at": challenge.expires_at,
        "ttl_seconds": int(challenge.expires_at - challenge.created_at),
    }


@router.post("/pair/complete", response_model=TokenResponse)
async def pair_complete(request: Request, body: PairCompleteRequest) -> TokenResponse:
    """Exchange a valid kiosk 6-digit PIN for a bounded Role.USER device token."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(status_code=503, detail="Auth service unavailable")

    atlas_app = getattr(request.app.state, "atlas_app", None)
    api_cfg = getattr(getattr(atlas_app, "config", None), "api", None)
    pairing_days = getattr(api_cfg, "pairing_token_days", 30)
    max_days = getattr(api_cfg, "pairing_max_days", 90)

    try:
        res = auth_mgr.complete_pairing(
            body.pin,
            body.device_name,
            client_ip=_client_ip(request),
            pairing_days=pairing_days,
            max_days=max_days,
        )
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    if res is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired pairing PIN",
        )
    _device, token = res
    return token


@router.get("/devices")
async def list_paired_devices(
    request: Request,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """List paired LAN client devices and expiry status (admin only)."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(status_code=503, detail="Auth service unavailable")
    devices = auth_mgr.list_paired_devices()
    return {"count": len(devices), "devices": devices}


@router.delete("/devices/{device_id}")
async def revoke_paired_device(
    device_id: str,
    request: Request,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """Revoke a paired LAN device token immediately (admin only)."""
    auth_mgr = getattr(request.app.state, "local_auth_manager", None)
    if auth_mgr is None:
        raise HTTPException(status_code=503, detail="Auth service unavailable")
    if not auth_mgr.revoke_paired_device(device_id):
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
    return {"success": True, "device_id": device_id}
