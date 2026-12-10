"""Terminal WebSocket route — hardened Atlas CLI embedded terminal (C-01).

Controls enforced:
- Toggleable via ``terminal.enabled`` (on by default per owner decision)
- Authenticated BEFORE ``accept()``; ``Role.ADMIN`` only (paired user tokens rejected)
- ``Origin`` validation against configured allow-list when present
- LAN connections require TLS (``wss://``) when ``terminal.require_tls_for_lan`` is set
  and an explicit ``terminal.allow_lan`` flag + password-reauthenticated one-time ticket
- Minimal allow-listed subprocess environment (strips all secrets & API keys)
- Single active session per admin user, idle timeout, max session lifetime, audit logs
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel

from atlas.api.auth import require_auth
from atlas.auth.middleware import require_admin
from atlas.auth.models import Role, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/terminal", tags=["terminal"])

_CMD = [sys.executable, "-m", "atlas"]
_IS_POSIX = platform.system() != "Windows"
_TICKET_TTL_SECONDS = 60

# One-time tickets: ticket -> (username, expires_at, is_lan)
_pending_tickets: dict[str, tuple[str, float, bool]] = {}
# Active WebSocket sessions per username (enforces max 1 concurrent session per user)
_active_users: set[str] = set()


class TerminalTicketRequest(BaseModel):
    """Request a one-time terminal WebSocket ticket (password required for LAN)."""

    password: str | None = None


def _is_loopback_host(host: str | None) -> bool:
    return host in {"127.0.0.1", "::1", "localhost"}


def _get_terminal_cfg(app_obj: Any) -> Any:
    cfg = getattr(app_obj, "config", None)
    return getattr(cfg, "terminal", None)


def _get_api_cfg(app_obj: Any) -> Any:
    cfg = getattr(app_obj, "config", None)
    return getattr(cfg, "api", None)


def _build_safe_env() -> dict[str, str]:
    """Build a minimal allow-listed environment (no secrets/API keys leaked)."""
    safe: dict[str, str] = {}
    for key in ("PATH", "HOME", "USERPROFILE", "LANG", "LC_ALL", "TERM", "SYSTEMROOT"):
        val = os.environ.get(key)
        if val is not None:
            safe[key] = val
    safe["PYTHONUNBUFFERED"] = "1"
    src_path = str(Path.cwd() / "src")
    existing_pp = os.environ.get("PYTHONPATH", "")
    safe["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pp}" if existing_pp else src_path
    return safe


def _origin_allowed(websocket: WebSocket, app_obj: Any) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    parsed = urlparse(origin)
    origin_base = f"{parsed.scheme}://{parsed.netloc}".lower()

    api_cfg = _get_api_cfg(app_obj)
    term_cfg = _get_terminal_cfg(app_obj)
    allowed: set[str] = {o.lower() for o in getattr(api_cfg, "cors_origins", [])}
    allowed.update(o.lower() for o in getattr(term_cfg, "allowed_origins", []))

    host_hdr = websocket.headers.get("host", "").lower()
    if host_hdr:
        allowed.add(f"http://{host_hdr}")
        allowed.add(f"https://{host_hdr}")
    return origin_base in allowed


@router.get("/ping")
async def terminal_ping(_auth: Any = Depends(require_auth)) -> dict[str, Any]:
    """Authenticated health-check for the terminal endpoint."""
    return {"status": "ok", "platform": platform.system()}


@router.get("/status")
async def terminal_status(
    request: Request,
    _admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """Return terminal feature flags and active session count (admin only)."""
    atlas_app = getattr(request.app.state, "atlas_app", None)
    term_cfg = _get_terminal_cfg(atlas_app)
    return {
        "enabled": bool(getattr(term_cfg, "enabled", True)),
        "allow_lan": bool(getattr(term_cfg, "allow_lan", True)),
        "active_sessions": len(_active_users),
    }


@router.post("/ticket")
async def create_terminal_ticket(
    request: Request,
    body: TerminalTicketRequest | None = None,
    admin: User = Depends(require_admin),
) -> dict[str, Any]:
    """Issue a short-lived one-time WebSocket ticket (admin only; re-auth required on LAN)."""
    atlas_app = getattr(request.app.state, "atlas_app", None)
    term_cfg = _get_terminal_cfg(atlas_app)
    if not getattr(term_cfg, "enabled", True):
        raise HTTPException(status_code=403, detail="Terminal is disabled")

    client_host = getattr(getattr(request, "client", None), "host", None)
    is_lan = not _is_loopback_host(client_host)
    if is_lan and not getattr(term_cfg, "allow_lan", True):
        raise HTTPException(status_code=403, detail="LAN terminal access is disabled")

    if is_lan and getattr(term_cfg, "require_reauth_for_lan", True):
        password = body.password if body else None
        auth_mgr = getattr(request.app.state, "local_auth_manager", None)
        if not password or auth_mgr is None or not auth_mgr.verify_password(admin.username, password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Admin password re-entry required for LAN terminal session",
            )

    now = time.time()
    for t in [k for k, v in _pending_tickets.items() if v[1] <= now]:
        _pending_tickets.pop(t, None)

    ticket = secrets.token_urlsafe(32)
    _pending_tickets[ticket] = (admin.username, now + _TICKET_TTL_SECONDS, is_lan)
    logger.warning("AUDIT terminal_ticket issued user=%s lan=%s ip=%s", admin.username, is_lan, client_host)
    return {"ticket": ticket, "expires_in": _TICKET_TTL_SECONDS}


def _authenticate_ws(websocket: WebSocket, is_lan: bool) -> User | None:
    """Authenticate WebSocket BEFORE accept() via ticket or admin Bearer JWT."""
    ticket = websocket.query_params.get("ticket")
    if ticket:
        rec = _pending_tickets.pop(ticket, None)
        if rec is not None:
            username, expires_at, _ = rec
            if time.time() <= expires_at:
                return User(username=username, role=Role.ADMIN)
        return None

    # For LAN connections, require ticket (which enforces password re-auth) when configured
    atlas_app = getattr(websocket.app.state, "atlas_app", None)
    term_cfg = _get_terminal_cfg(atlas_app)
    if is_lan and getattr(term_cfg, "require_reauth_for_lan", True):
        return None

    token: str | None = None
    auth_hdr = websocket.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr.split(" ", 1)[1].strip()
    else:
        proto = websocket.headers.get("sec-websocket-protocol", "")
        for part in [p.strip() for p in proto.split(",")]:
            if part.startswith("bearer."):
                token = part[len("bearer."):]
                break

    if not token:
        return None

    local_auth = getattr(websocket.app.state, "local_auth_manager", None)
    if local_auth is None:
        return None
    user = local_auth.validate_token(token)
    if user is None or not user.has_role(Role.ADMIN):
        return None
    return user


@router.websocket("/ws")
async def terminal_ws(websocket: WebSocket) -> None:
    """Hardened WebSocket terminal — authenticated admin-only Atlas CLI session."""
    atlas_app = getattr(websocket.app.state, "atlas_app", None)
    term_cfg = _get_terminal_cfg(atlas_app)
    api_cfg = _get_api_cfg(atlas_app)

    if not getattr(term_cfg, "enabled", True):
        await websocket.close(code=1008, reason="Terminal disabled")
        return

    client_host = getattr(getattr(websocket, "client", None), "host", None)
    is_lan = not _is_loopback_host(client_host)

    if is_lan and not getattr(term_cfg, "allow_lan", True):
        await websocket.close(code=1008, reason="LAN terminal disabled")
        return

    if is_lan and getattr(term_cfg, "require_tls_for_lan", True):
        is_tls = websocket.url.scheme == "wss" or bool(getattr(api_cfg, "tls_enabled", False))
        if not is_tls:
            await websocket.close(code=1008, reason="TLS (wss://) required for LAN terminal")
            return

    if not _origin_allowed(websocket, atlas_app):
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    user = _authenticate_ws(websocket, is_lan=is_lan)
    if user is None or not user.has_role(Role.ADMIN):
        logger.warning("AUDIT terminal_ws rejected unauthenticated/non-admin ip=%s", client_host)
        await websocket.close(code=1008, reason="Admin authentication required")
        return

    if user.username in _active_users:
        await websocket.close(code=1008, reason="Concurrent session limit reached")
        return

    _active_users.add(user.username)
    await websocket.accept()
    logger.warning("AUDIT terminal_ws started user=%s lan=%s ip=%s", user.username, is_lan, client_host)

    idle_timeout = int(getattr(term_cfg, "idle_timeout_seconds", 300))
    max_session = int(getattr(term_cfg, "max_session_seconds", 3600))
    session_start = time.time()
    last_activity = session_start

    proc: asyncio.subprocess.Process | None = None
    master_fd: int | None = None
    env = _build_safe_env()

    try:
        if _IS_POSIX:
            import pty
            master_fd, slave_fd = pty.openpty()
            proc = await asyncio.create_subprocess_exec(
                *_CMD,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                env=env,
                cwd=os.getcwd(),
            )
            os.close(slave_fd)
            loop = asyncio.get_event_loop()

            async def _read_pty() -> None:
                nonlocal last_activity
                while proc.returncode is None:
                    try:
                        data = await loop.run_in_executor(None, lambda: os.read(master_fd, 4096))
                        if data:
                            last_activity = time.time()
                            await websocket.send_text(data.decode("utf-8", errors="replace"))
                    except OSError:
                        break

            async def _write_pty() -> None:
                nonlocal last_activity
                while proc.returncode is None:
                    try:
                        msg = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                        last_activity = time.time()
                        os.write(master_fd, msg.encode("utf-8", errors="replace"))
                    except asyncio.TimeoutError:
                        now = time.time()
                        if now - last_activity > idle_timeout or now - session_start > max_session:
                            break
                    except (WebSocketDisconnect, Exception):
                        break

            await asyncio.gather(_read_pty(), _write_pty(), return_exceptions=True)
        else:
            proc = await asyncio.create_subprocess_exec(
                *_CMD,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                cwd=os.getcwd(),
            )

            async def _read_pipe() -> None:
                nonlocal last_activity
                assert proc.stdout is not None
                while proc.returncode is None:
                    try:
                        data = await proc.stdout.read(4096)
                        if not data:
                            break
                        last_activity = time.time()
                        await websocket.send_text(data.decode("utf-8", errors="replace"))
                    except Exception:
                        break

            async def _write_pipe() -> None:
                nonlocal last_activity
                assert proc.stdin is not None
                while proc.returncode is None:
                    try:
                        msg = await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                        last_activity = time.time()
                        proc.stdin.write(msg.encode("utf-8", errors="replace"))
                        await proc.stdin.drain()
                    except asyncio.TimeoutError:
                        now = time.time()
                        if now - last_activity > idle_timeout or now - session_start > max_session:
                            break
                    except (WebSocketDisconnect, Exception):
                        break

            await asyncio.gather(_read_pipe(), _write_pipe(), return_exceptions=True)

    except WebSocketDisconnect:
        logger.info("Terminal WebSocket disconnected user=%s", user.username)
    except Exception as exc:
        logger.error("Terminal error: %s", exc)
    finally:
        _active_users.discard(user.username)
        if proc and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        if master_fd is not None:
            try:
                os.close(master_fd)
            except OSError:
                pass
        logger.warning("AUDIT terminal_ws closed user=%s", user.username)
