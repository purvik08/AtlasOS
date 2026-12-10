"""Auth data models for Atlas OS local authentication system."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel


class Role(str, Enum):
    """User role for authorization."""

    USER = "user"
    ADMIN = "admin"


class User(BaseModel):
    """A local Atlas OS user."""

    username: str
    role: Role = Role.USER
    is_active: bool = True

    def has_role(self, required: Role) -> bool:
        """Return True if this user has ``required`` role or higher."""
        role_order = {Role.USER: 0, Role.ADMIN: 1}
        return role_order.get(self.role, 0) >= role_order.get(required, 0)


class UserRecord(BaseModel):
    """Stored user record (includes hashed password and token version)."""

    username: str
    password_hash: str
    role: Role = Role.USER
    is_active: bool = True
    token_version: int = 1


class LoginRequest(BaseModel):
    """Login request body."""

    username: str
    password: str


class RefreshRequest(BaseModel):
    """Refresh token request body."""

    refresh_token: str | None = None


class TokenResponse(BaseModel):
    """JWT token response."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str | None = None


class JWTClaims(BaseModel):
    """JWT claims we encode/decode."""

    sub: str
    role: str
    exp: float
    iat: float
    jti: str
    ver: int = 1
    typ: str = "access"
    device_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "sub": self.sub,
            "role": self.role,
            "exp": self.exp,
            "iat": self.iat,
            "jti": self.jti,
            "ver": self.ver,
            "typ": self.typ,
        }
        if self.device_id is not None:
            data["device_id"] = self.device_id
        return data


class PairingChallenge(BaseModel):
    """Active one-time PIN pairing challenge shown on kiosk."""

    challenge_id: str
    pin: str
    device_hint: str = ""
    created_at: float
    expires_at: float
    attempts: int = 0
    max_attempts: int = 5
    used: bool = False


class PairedDevice(BaseModel):
    """A paired LAN client device with bounded, revocable lifetime."""

    device_id: str
    device_name: str
    role: Role = Role.USER
    jti: str
    issued_at: float
    expires_at: float
    hard_max_at: float
    revoked: bool = False
    client_ip: str = ""
