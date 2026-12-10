"""Authentication and authorization for Atlas OS REST API."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from atlas.config.settings import AtlasConfig
from atlas.secrets import get_secrets_manager


class APIKey(BaseModel):
    """API Key / authenticated principal record."""

    key_hash: str
    name: str
    key_prefix: str = ""
    created_at: float = Field(default_factory=time.time)
    last_used: float | None = None
    expires_at: float | None = None
    scopes: list[str] = Field(default_factory=list)
    is_active: bool = True


class AuthManager:
    """Manages API key authentication via secure SecretsManager."""

    _KEY_PREFIX = "atlas_api_key_"
    _ATLAS_KEY_PREFIX = "atlas_"
    _LAST_USED_THROTTLE_SECONDS = 60.0

    def __init__(self, config: AtlasConfig) -> None:
        self.config = config
        self._secrets_mgr = get_secrets_manager()
        self._secrets_mgr.initialize()
        self._last_used_cache: dict[str, float] = {}

    def _hash_key(self, key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def _get_stored_key(self, key_hash: str) -> APIKey | None:
        secret_key = f"{self._KEY_PREFIX}{key_hash}"
        stored = self._secrets_mgr.get_secret(secret_key)
        if not stored:
            return None
        try:
            data = json.loads(stored)
            return APIKey(**data)
        except Exception:
            return None

    def _store_key(self, api_key: APIKey) -> None:
        secret_key = f"{self._KEY_PREFIX}{api_key.key_hash}"
        self._secrets_mgr.set_secret(secret_key, json.dumps(api_key.model_dump()))

    def create_api_key(self, name: str, scopes: list[str] | None = None) -> tuple[str, APIKey]:
        """Create a new API key and store a non-sensitive preview prefix (L-04)."""
        if scopes is None:
            scopes = ["chat", "models", "sessions"]

        raw_key = f"{self._ATLAS_KEY_PREFIX}{secrets.token_urlsafe(32)}"
        key_hash = self._hash_key(raw_key)

        api_key = APIKey(
            key_hash=key_hash,
            name=name,
            key_prefix=f"{raw_key[:12]}...",
            scopes=scopes,
        )
        self._store_key(api_key)
        return raw_key, api_key

    def validate_api_key(self, key: str) -> APIKey | None:
        """Validate an API key and throttle last_used persistence (L-04)."""
        if not key or not key.startswith(self._ATLAS_KEY_PREFIX):
            return None

        key_hash = self._hash_key(key)
        api_key = self._get_stored_key(key_hash)
        if not api_key or not api_key.is_active:
            return None

        now = time.time()
        if api_key.expires_at and now > api_key.expires_at:
            return None

        last_flushed = self._last_used_cache.get(key_hash, api_key.last_used or 0.0)
        if now - last_flushed >= self._LAST_USED_THROTTLE_SECONDS:
            api_key.last_used = now
            self._last_used_cache[key_hash] = now
            self._store_key(api_key)
        return api_key

    def revoke_api_key(self, key: str) -> bool:
        if not key.startswith(self._ATLAS_KEY_PREFIX):
            return False
        key_hash = self._hash_key(key)
        api_key = self._get_stored_key(key_hash)
        if not api_key:
            return False
        api_key.is_active = False
        self._store_key(api_key)
        return True

    def list_keys(self) -> list[dict[str, Any]]:
        """List all API keys using stored key_prefix (never raw values)."""
        keys: list[dict[str, Any]] = []
        for secret_key in self._secrets_mgr.list_secrets():
            if secret_key.startswith(self._KEY_PREFIX):
                stored = self._secrets_mgr.get_secret(secret_key)
                if stored:
                    try:
                        api_key = APIKey(**json.loads(stored))
                        keys.append({
                            "name": api_key.name,
                            "key_prefix": api_key.key_prefix or f"{self._ATLAS_KEY_PREFIX}****...",
                            "scopes": api_key.scopes,
                            "created_at": api_key.created_at,
                            "last_used": api_key.last_used,
                            "expires_at": api_key.expires_at,
                            "is_active": api_key.is_active,
                        })
                    except Exception:
                        pass
        return keys


_auth_manager: AuthManager | None = None


def get_auth_manager(config: AtlasConfig | None = None) -> AuthManager | None:
    global _auth_manager
    if _auth_manager is None and config:
        _auth_manager = AuthManager(config)
    return _auth_manager


def _is_localhost_bypass_allowed(request: Request) -> bool:
    """Only allow unauthenticated localhost access when explicitly configured."""
    atlas_app = getattr(request.app.state, "atlas_app", None)
    cfg = getattr(atlas_app, "config", None)
    api_cfg = getattr(cfg, "api", None)
    if not getattr(api_cfg, "allow_localhost_bypass", False):
        return False
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return host in {"127.0.0.1", "::1"}


async def require_auth(
    request: Request,
    authorization: str | None = Header(None),
) -> APIKey:
    """Fail-closed FastAPI authentication dependency (C-02).

    Validates Bearer API keys (``atlas_...``) or LocalAuthManager JWTs.
    Rejects missing Authorization headers with HTTP 401 unless
    ``config.api.allow_localhost_bypass`` is explicitly enabled and the peer
    address is loopback (``127.0.0.1`` / ``::1``).
    """
    if authorization is None:
        if _is_localhost_bypass_allowed(request):
            return APIKey(
                key_hash="localhost",
                name="localhost",
                scopes=["user", "admin"],
                is_active=True,
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization format",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = parts[1].strip()
    auth_mgr = getattr(request.app.state, "auth_manager", None) or _auth_manager
    if auth_mgr is not None:
        api_key = auth_mgr.validate_api_key(token)
        if api_key is not None:
            return api_key

    local_auth = getattr(request.app.state, "local_auth_manager", None)
    if local_auth is not None:
        user = local_auth.validate_token(token)
        if user is not None:
            user_role = getattr(user, "role", None)
            role_value = user_role.value if hasattr(user_role, "value") else str(user_role or "user")
            return APIKey(
                key_hash=user.username,
                name=user.username,
                scopes=[role_value] if role_value else ["user"],
                is_active=getattr(user, "is_active", True),
            )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired API key",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_admin_access(auth: APIKey = Depends(require_auth)) -> APIKey:
    """Require ADMIN scope/role for destructive or privileged routes (N-01)."""
    if "admin" not in auth.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required for this operation",
        )
    return auth


def set_auth_manager(auth_manager: AuthManager) -> None:
    global _auth_manager
    _auth_manager = auth_manager
