"""Atlas OS auth module."""

from atlas.auth.manager import LocalAuthManager, get_local_auth_manager
from atlas.auth.models import LoginRequest, Role, TokenResponse, User

__all__ = [
    "LocalAuthManager",
    "LoginRequest",
    "Role",
    "TokenResponse",
    "User",
    "get_local_auth_manager",
]
