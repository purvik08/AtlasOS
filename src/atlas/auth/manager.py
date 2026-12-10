"""Local authentication manager for Atlas OS.

Provides:
- bcrypt password hashing (direct ``bcrypt`` or PBKDF2-HMAC-SHA256 fallback)
- JWT issuance, versioning, refresh, and validation (PyJWT or built-in HS256)
- User persistence in ``{data_dir}/users.json`` with strict ``0o600`` permissions
- Per-user and per-IP login rate limiting with exponential backoff
- Kiosk PIN pairing flow yielding bounded, revocable ``Role.USER`` device tokens
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from atlas.auth.models import (
    JWTClaims,
    LoginRequest,
    PairedDevice,
    PairingChallenge,
    Role,
    TokenResponse,
    User,
    UserRecord,
)

logger = logging.getLogger(__name__)

_ACCESS_TOKEN_EXPIRE_SECONDS = 900         # 15 minutes (short-lived access token)
_REFRESH_TOKEN_EXPIRE_SECONDS = 86400 * 7  # 7 days
_PAIRING_PIN_TTL_SECONDS = 120             # 2 minutes
_PAIRING_MAX_ATTEMPTS = 5
_LOCKOUT_THRESHOLD = 5
_LOCKOUT_BASE_SECONDS = 60
_LOCKOUT_MAX_SECONDS = 900
_PBKDF2_ITERATIONS = 600_000
_LEGACY_PBKDF2_ITERATIONS = 260_000

_revoked_jtis: set[str] = set()

try:
    import jwt as _pyjwt
    _JWT_AVAILABLE = True
except ImportError:
    _pyjwt = None  # type: ignore[assignment]
    _JWT_AVAILABLE = False

try:
    import bcrypt as _bcrypt
    # Smoke-check bcrypt works (catches broken/partial builds)
    _BCRYPT_AVAILABLE = hasattr(_bcrypt, "hashpw") and hasattr(_bcrypt, "checkpw")
except ImportError:
    _bcrypt = None
    _BCRYPT_AVAILABLE = False


class RateLimitExceededError(Exception):
    """Raised when login or pairing attempts exceed the allowed threshold."""

    def __init__(self, retry_after: int) -> None:
        self.retry_after = max(1, int(retry_after))
        super().__init__(f"Too many failed attempts. Try again in {self.retry_after}s.")


def _hash_id(value: str) -> str:
    """Return a short non-reversible hash of a username for audit logs (L-06)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _write_private_json(path: Path, payload: Any) -> None:
    """Atomically write JSON with 0o600 permissions (M-08)."""
    _ensure_private_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    data = json.dumps(payload, indent=2).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.replace(str(tmp), str(path))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _hash_password(plain: str) -> str:
    """Hash a plain-text password with bcrypt (or PBKDF2-HMAC-SHA256 600k fallback)."""
    if _BCRYPT_AVAILABLE and _bcrypt is not None:
        hashed = _bcrypt.hashpw(plain.encode("utf-8"), _bcrypt.gensalt(rounds=12))
        return hashed.decode("utf-8")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS)
    return f"pbkdf2_600k${salt}${dk.hex()}"


def _verify_password(plain: str, hashed: str) -> bool:
    """Verify a plain password against a stored hash."""
    if hashed.startswith("$2b$") or hashed.startswith("$2a$") or hashed.startswith("$2y$"):
        if _BCRYPT_AVAILABLE and _bcrypt is not None:
            try:
                return bool(_bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8")))
            except Exception:
                return False
        return False
    if hashed.startswith("pbkdf2_600k$"):
        parts = hashed.split("$", 2)
        if len(parts) == 3:
            _, salt, dk_hex = parts
            dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS)
            return secrets.compare_digest(dk.hex(), dk_hex)
    if hashed.startswith("pbkdf2$"):
        parts = hashed.split("$", 2)
        if len(parts) == 3:
            _, salt, dk_hex = parts
            dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt.encode("utf-8"), _LEGACY_PBKDF2_ITERATIONS)
            return secrets.compare_digest(dk.hex(), dk_hex)
    return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data_str: str) -> bytes:
    padding = (4 - len(data_str) % 4) % 4
    return base64.urlsafe_b64decode((data_str + "=" * padding).encode("ascii"))


def _encode_jwt(payload: dict[str, Any], secret: str) -> str:
    """Encode JWT claims using HS256."""
    if _JWT_AVAILABLE and _pyjwt is not None:
        return _pyjwt.encode(payload, secret, algorithm="HS256")

    header = {"alg": "HS256", "typ": "JWT"}
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{header_b64}.{payload_b64}.{sig_b64}"


def _decode_jwt(token: str, secret: str) -> dict[str, Any]:
    """Decode and verify an HS256 JWT."""
    if _JWT_AVAILABLE and _pyjwt is not None:
        return dict(_pyjwt.decode(token, secret, algorithms=["HS256"]))

    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid JWT token structure")

    header_b64, payload_b64, sig_b64 = parts
    header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
    if header.get("alg") != "HS256":
        raise ValueError("Unsupported JWT algorithm")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    actual_sig = _b64url_decode(sig_b64)

    if not hmac.compare_digest(expected_sig, actual_sig):
        raise ValueError("Invalid JWT signature")

    payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    if "exp" in payload and time.time() > payload["exp"]:
        raise ValueError("JWT token expired")

    return dict(payload)


class LocalAuthManager:
    """Manages local user accounts, JWT issuance, rate limiting, and kiosk pairing."""

    _JWT_SECRET_KEY = "atlas_jwt_secret"

    def __init__(
        self,
        data_dir: str | Path = "./data",
        token_expire_seconds: int = _ACCESS_TOKEN_EXPIRE_SECONDS,
    ) -> None:
        self._data_dir = Path(data_dir)
        _ensure_private_dir(self._data_dir)
        self._users_file = self._data_dir / "users.json"
        self._revoked_file = self._data_dir / "revoked_tokens.json"
        self._paired_file = self._data_dir / "paired_devices.json"
        self._token_expire = token_expire_seconds
        self._jwt_secret: str = self._get_or_create_jwt_secret()
        self._users: dict[str, UserRecord] = {}
        self._revoked_jtis: dict[str, float] = {}
        self._failed_attempts: dict[str, tuple[int, float]] = {}
        self._challenges: dict[str, PairingChallenge] = {}
        self._paired_devices: dict[str, PairedDevice] = {}
        self._load_users()
        self._load_revoked_tokens()
        self._load_paired_devices()

    # ------------------------------------------------------------------
    # JWT secret management (M-09)
    # ------------------------------------------------------------------

    def _get_or_create_jwt_secret(self) -> str:
        """Load or generate persistent JWT secret (never silently ephemeral)."""
        try:
            from atlas.secrets import get_secrets_manager
            mgr = get_secrets_manager()
            mgr.initialize()
            existing = mgr.get_secret(self._JWT_SECRET_KEY)
            if existing:
                return existing
            new_secret = secrets.token_urlsafe(64)
            if mgr.set_secret(self._JWT_SECRET_KEY, new_secret):
                logger.info("Generated and persisted JWT signing secret")
                return new_secret
        except Exception as exc:
            logger.warning("Secrets manager unavailable for JWT secret (%s); using 0600 keyfile.", exc)

        # Fallback: persistent 0o600 key file in data_dir (survives reboots)
        keyfile = self._data_dir / "jwt.key"
        if keyfile.exists():
            try:
                os.chmod(keyfile, 0o600)
            except OSError:
                pass
            val = keyfile.read_text(encoding="utf-8").strip()
            if val:
                return val

        new_secret = secrets.token_urlsafe(64)
        _ensure_private_dir(self._data_dir)
        tmp = keyfile.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_secret)
        os.replace(str(tmp), str(keyfile))
        try:
            os.chmod(keyfile, 0o600)
        except OSError:
            pass
        logger.info("Persisted JWT signing secret to 0600 keyfile")
        return new_secret

    # ------------------------------------------------------------------
    # User management
    # ------------------------------------------------------------------

    def _load_users(self) -> None:
        if not self._users_file.exists():
            return
        try:
            data = json.loads(self._users_file.read_text(encoding="utf-8"))
            self._users = {
                username: UserRecord(**record)
                for username, record in data.items()
            }
        except Exception as exc:
            logger.error("Failed to load users: %s", exc)

    def _save_users(self) -> None:
        try:
            data = {u: r.model_dump() for u, r in self._users.items()}
            _write_private_json(self._users_file, data)
        except Exception as exc:
            logger.error("Failed to save users: %s", exc)

    def create_user(
        self,
        username: str,
        password: str,
        role: Role = Role.USER,
    ) -> User:
        if username in self._users:
            raise ValueError(f"User '{username}' already exists")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters")

        record = UserRecord(
            username=username,
            password_hash=_hash_password(password),
            role=role,
            token_version=1,
        )
        self._users[username] = record
        self._save_users()
        logger.info("Created user (id=%s, role=%s)", _hash_id(username), role.value)
        return User(username=username, role=role)

    def delete_user(self, username: str) -> bool:
        if username not in self._users:
            return False
        del self._users[username]
        self._save_users()
        logger.info("Deleted user (id=%s)", _hash_id(username))
        return True

    def change_password(self, username: str, new_password: str) -> bool:
        if len(new_password) < 8:
            raise ValueError("Password must be at least 8 characters")
        record = self._users.get(username)
        if not record:
            return False
        record.password_hash = _hash_password(new_password)
        record.token_version += 1
        self._save_users()
        return True

    def set_role(self, username: str, role: Role) -> bool:
        """Update a user's role and bump token_version so old tokens are rejected (H-03)."""
        record = self._users.get(username)
        if not record:
            return False
        record.role = role
        record.token_version += 1
        self._save_users()
        return True

    def get_user(self, username: str) -> User | None:
        record = self._users.get(username)
        if not record:
            return None
        return User(username=record.username, role=record.role, is_active=record.is_active)

    def list_users(self) -> list[dict[str, Any]]:
        return [
            {"username": r.username, "role": r.role.value, "is_active": r.is_active}
            for r in self._users.values()
        ]

    def ensure_default_admin(self) -> str | None:
        """Create a default admin user if no users exist (never logs plaintext, H-01)."""
        if self._users:
            return None
        password = secrets.token_urlsafe(16)
        self.create_user("admin", password, Role.ADMIN)
        logger.warning(
            "Created initial 'admin' account. Present the returned one-time password on console/kiosk and change it on first login."
        )
        return password

    # ------------------------------------------------------------------
    # Brute-force rate limiting (H-02)
    # ------------------------------------------------------------------

    def _rate_keys(self, username: str, client_ip: str = "") -> list[str]:
        keys = [f"user:{username}"]
        if client_ip:
            keys.append(f"ip:{client_ip}")
        return keys

    def _check_rate_limit(self, username: str, client_ip: str = "") -> None:
        attempts_map = getattr(self, "_failed_attempts", None)
        if attempts_map is None:
            return
        now = time.time()
        for key in self._rate_keys(username, client_ip):
            count, locked_until = attempts_map.get(key, (0, 0.0))
            if locked_until > now:
                raise RateLimitExceededError(int(locked_until - now) + 1)

    def _record_failure(self, username: str, client_ip: str = "") -> None:
        if not hasattr(self, "_failed_attempts"):
            self._failed_attempts = {}
        now = time.time()
        for key in self._rate_keys(username, client_ip):
            count, _ = self._failed_attempts.get(key, (0, 0.0))
            count += 1
            locked_until = 0.0
            if count >= _LOCKOUT_THRESHOLD:
                exponent = min(count - _LOCKOUT_THRESHOLD, 5)
                delay = min(_LOCKOUT_BASE_SECONDS * (2**exponent), _LOCKOUT_MAX_SECONDS)
                locked_until = now + delay
            self._failed_attempts[key] = (count, locked_until)

    def _clear_failures(self, username: str, client_ip: str = "") -> None:
        attempts_map = getattr(self, "_failed_attempts", None)
        if attempts_map is None:
            return
        for key in self._rate_keys(username, client_ip):
            attempts_map.pop(key, None)

    # ------------------------------------------------------------------
    # Authentication & Token issuance
    # ------------------------------------------------------------------

    def authenticate(
        self,
        request: LoginRequest,
        *,
        client_ip: str = "",
    ) -> TokenResponse | None:
        """Validate credentials and return access + refresh JWTs on success."""
        self._check_rate_limit(request.username, client_ip)
        record = self._users.get(request.username)
        if not record or not record.is_active:
            _verify_password(request.password, _hash_password("dummy-password-for-timing"))
            self._record_failure(request.username, client_ip)
            logger.warning("Authentication failed (user_hash=%s, ip=%s)", _hash_id(request.username), client_ip or "local")
            return None

        if not _verify_password(request.password, record.password_hash):
            self._record_failure(request.username, client_ip)
            logger.warning("Authentication failed (user_hash=%s, ip=%s)", _hash_id(request.username), client_ip or "local")
            return None

        self._clear_failures(request.username, client_ip)
        token = self._issue_token(record)
        logger.info("User authenticated (user_hash=%s)", _hash_id(request.username))
        return token

    def verify_password(self, username: str, password: str) -> bool:
        """Verify a user's current password (used for LAN terminal re-auth)."""
        record = self._users.get(username)
        if not record or not record.is_active:
            return False
        return _verify_password(password, record.password_hash)

    def _issue_token(
        self,
        record: UserRecord,
        *,
        expires_in: int | None = None,
        device_id: str | None = None,
    ) -> TokenResponse:
        now = time.time()
        ttl = expires_in or self._token_expire
        claims = JWTClaims(
            sub=record.username,
            role=record.role.value,
            exp=now + ttl,
            iat=now,
            jti=str(uuid.uuid4()),
            ver=record.token_version,
            typ="access",
            device_id=device_id,
        )
        access_str = _encode_jwt(claims.to_dict(), self._jwt_secret)

        refresh_claims = JWTClaims(
            sub=record.username,
            role=record.role.value,
            exp=now + _REFRESH_TOKEN_EXPIRE_SECONDS,
            iat=now,
            jti=str(uuid.uuid4()),
            ver=record.token_version,
            typ="refresh",
            device_id=device_id,
        )
        refresh_str = _encode_jwt(refresh_claims.to_dict(), self._jwt_secret)

        return TokenResponse(
            access_token=access_str,
            token_type="bearer",
            expires_in=ttl,
            refresh_token=refresh_str,
        )

    def refresh_with_token(self, refresh_token: str) -> TokenResponse | None:
        """Validate a refresh token and issue a fresh access + refresh pair (H-03)."""
        try:
            payload = _decode_jwt(refresh_token, self._jwt_secret)
        except Exception:
            return None
        if payload.get("typ") != "refresh":
            return None
        jti = payload.get("jti", "")
        if jti in getattr(self, "_revoked_jtis", {}) or jti in _revoked_jtis:
            return None
        username = payload.get("sub", "")
        record = self._users.get(username)
        if not record or not record.is_active:
            return None
        if int(payload.get("ver", 1)) != record.token_version:
            return None
        self.revoke_token(refresh_token)
        return self._issue_token(record)

    # ------------------------------------------------------------------
    # Revocation persistence
    # ------------------------------------------------------------------

    def _load_revoked_tokens(self) -> None:
        revoked_file = getattr(self, "_revoked_file", None)
        if not revoked_file or not revoked_file.exists():
            return
        try:
            data = json.loads(revoked_file.read_text(encoding="utf-8"))
            now = time.time()
            self._revoked_jtis = {
                jti: exp
                for jti, exp in data.items()
                if isinstance(exp, (int, float)) and exp > now
            }
            _revoked_jtis.clear()
            _revoked_jtis.update(self._revoked_jtis.keys())
        except Exception as exc:
            logger.debug("Failed to load revoked tokens: %s", exc)

    def _save_revoked_tokens(self) -> None:
        revoked_file = getattr(self, "_revoked_file", None)
        if revoked_file is None:
            data_dir = getattr(self, "_data_dir", None)
            if data_dir is not None:
                revoked_file = Path(data_dir) / "revoked_tokens.json"
                self._revoked_file = revoked_file
            else:
                return
        try:
            now = time.time()
            revoked_jtis = getattr(self, "_revoked_jtis", {})
            self._revoked_jtis = {
                jti: exp
                for jti, exp in revoked_jtis.items()
                if exp > now
            }
            _write_private_json(revoked_file, self._revoked_jtis)
        except Exception as exc:
            logger.debug("Failed to save revoked tokens: %s", exc)

    def validate_token(self, token: str) -> User | None:
        """Validate an access JWT and return ``User`` from the authoritative user store."""
        try:
            payload = _decode_jwt(token, self._jwt_secret)
        except Exception as exc:
            logger.debug("JWT token invalid: %s", exc)
            return None

        if payload.get("typ", "access") != "access":
            return None

        jti = payload.get("jti", "")
        if jti in getattr(self, "_revoked_jtis", {}) or jti in _revoked_jtis:
            logger.debug("JWT token revoked")
            return None

        device_id = payload.get("device_id")
        if device_id:
            dev = getattr(self, "_paired_devices", {}).get(device_id)
            if dev is None or dev.revoked or time.time() > dev.expires_at:
                return None
            return User(username=f"device:{dev.device_name}", role=Role.USER, is_active=True)

        username = payload.get("sub", "")
        record = self._users.get(username)
        if not record or not record.is_active:
            return None

        # H-03: verify token_version matches stored record
        if int(payload.get("ver", 1)) != record.token_version:
            return None

        # L-06: validate role string safely without raising ValueError
        try:
            Role(payload.get("role", record.role.value))
        except ValueError:
            return None

        # H-03: always trust the current role from the user store, never stale JWT claim
        return User(
            username=record.username,
            role=record.role,
            is_active=record.is_active,
        )

    def revoke_token(self, token: str) -> bool:
        """Revoke a JWT by its JTI (persisted to disk)."""
        try:
            payload = _decode_jwt(token, self._jwt_secret)
            jti = payload.get("jti")
            exp = payload.get("exp", time.time() + getattr(self, "_token_expire", _ACCESS_TOKEN_EXPIRE_SECONDS))
            if jti:
                if not hasattr(self, "_revoked_jtis"):
                    self._revoked_jtis = {}
                self._revoked_jtis[jti] = float(exp)
                _revoked_jtis.add(jti)
                self._save_revoked_tokens()
                return True
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Kiosk PIN pairing for LAN clients (C-02 / §11)
    # ------------------------------------------------------------------

    def _load_paired_devices(self) -> None:
        paired_file = getattr(self, "_paired_file", None)
        if not paired_file or not paired_file.exists():
            return
        try:
            data = json.loads(paired_file.read_text(encoding="utf-8"))
            self._paired_devices = {
                did: PairedDevice(**rec) for did, rec in data.items()
            }
        except Exception as exc:
            logger.debug("Failed to load paired devices: %s", exc)

    def _save_paired_devices(self) -> None:
        paired_file = getattr(self, "_paired_file", None)
        if paired_file is None:
            return
        try:
            data = {did: dev.model_dump() for did, dev in self._paired_devices.items()}
            _write_private_json(paired_file, data)
        except Exception as exc:
            logger.debug("Failed to save paired devices: %s", exc)

    def start_pairing(self, device_hint: str = "") -> PairingChallenge:
        """Create a single-use 6-digit PIN challenge valid for 2 minutes."""
        if not hasattr(self, "_challenges"):
            self._challenges = {}
        now = time.time()
        # Prune expired challenges
        self._challenges = {
            cid: ch for cid, ch in self._challenges.items()
            if not ch.used and ch.expires_at > now
        }
        pin = f"{secrets.randbelow(1_000_000):06d}"
        challenge = PairingChallenge(
            challenge_id=str(uuid.uuid4()),
            pin=pin,
            device_hint=device_hint,
            created_at=now,
            expires_at=now + _PAIRING_PIN_TTL_SECONDS,
        )
        self._challenges[challenge.challenge_id] = challenge
        logger.info("Started kiosk pairing challenge (id=%s)", challenge.challenge_id)
        return challenge

    def complete_pairing(
        self,
        pin: str,
        device_name: str,
        *,
        client_ip: str = "",
        pairing_days: int = 30,
        max_days: int = 90,
    ) -> tuple[PairedDevice, TokenResponse] | None:
        """Verify a 6-digit PIN and issue a bounded Role.USER device token."""
        if not hasattr(self, "_challenges"):
            self._challenges = {}
        if not hasattr(self, "_paired_devices"):
            self._paired_devices = {}

        self._check_rate_limit(f"pair:{client_ip or 'local'}", client_ip)
        now = time.time()
        matched: PairingChallenge | None = None
        for ch in list(self._challenges.values()):
            if ch.used or ch.expires_at <= now:
                continue
            if ch.attempts >= ch.max_attempts:
                ch.used = True
                continue
            if secrets.compare_digest(ch.pin, pin.strip()):
                matched = ch
                break
            ch.attempts += 1
            if ch.attempts >= ch.max_attempts:
                ch.used = True

        if matched is None:
            self._record_failure(f"pair:{client_ip or 'local'}", client_ip)
            logger.warning("Pairing failed (ip=%s)", client_ip or "local")
            return None

        matched.used = True
        self._clear_failures(f"pair:{client_ip or 'local'}", client_ip)

        ttl = min(pairing_days, max_days) * 86400
        hard_max_at = now + max_days * 86400
        device_id = str(uuid.uuid4())
        jti = str(uuid.uuid4())
        clean_name = (device_name or "lan-device").strip()[:64] or "lan-device"

        device = PairedDevice(
            device_id=device_id,
            device_name=clean_name,
            role=Role.USER,  # Pairing NEVER grants admin
            jti=jti,
            issued_at=now,
            expires_at=now + ttl,
            hard_max_at=hard_max_at,
            revoked=False,
            client_ip=client_ip,
        )
        self._paired_devices[device_id] = device
        self._save_paired_devices()

        claims = JWTClaims(
            sub=f"device:{clean_name}",
            role=Role.USER.value,
            exp=device.expires_at,
            iat=now,
            jti=jti,
            ver=1,
            typ="access",
            device_id=device_id,
        )
        token_str = _encode_jwt(claims.to_dict(), self._jwt_secret)
        logger.info("Paired device '%s' (id=%s)", clean_name, device_id)
        return device, TokenResponse(access_token=token_str, token_type="bearer", expires_in=ttl)

    def list_paired_devices(self) -> list[dict[str, Any]]:
        now = time.time()
        return [
            {
                "device_id": d.device_id,
                "device_name": d.device_name,
                "role": d.role.value,
                "issued_at": d.issued_at,
                "expires_at": d.expires_at,
                "expired": now > d.expires_at,
                "revoked": d.revoked,
                "client_ip": d.client_ip,
            }
            for d in getattr(self, "_paired_devices", {}).values()
        ]

    def revoke_paired_device(self, device_id: str) -> bool:
        dev = getattr(self, "_paired_devices", {}).get(device_id)
        if not dev:
            return False
        dev.revoked = True
        if not hasattr(self, "_revoked_jtis"):
            self._revoked_jtis = {}
        self._revoked_jtis[dev.jti] = dev.expires_at
        _revoked_jtis.add(dev.jti)
        self._save_revoked_tokens()
        self._save_paired_devices()
        logger.info("Revoked paired device (id=%s)", device_id)
        return True


_auth_manager: LocalAuthManager | None = None


def get_local_auth_manager(data_dir: str | Path = "./data") -> LocalAuthManager:
    global _auth_manager
    if _auth_manager is None:
        _auth_manager = LocalAuthManager(data_dir)
    return _auth_manager
