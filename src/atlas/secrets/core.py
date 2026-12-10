"""Secure secrets management for Atlas OS.

Provides encrypted storage for API keys and other sensitive configuration.
Uses platform-specific keyring (Windows Credential Manager, macOS Keychain, Linux Secret Service)
with a fallback to encrypted file storage.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

logger = logging.getLogger(__name__)

KEYRING_SERVICE = "atlas-os"
SECRETS_DIR = Path.home() / ".atlas" / "secrets"
SECRETS_FILE = SECRETS_DIR / "vault.enc"
KEYS_INDEX_FILE = SECRETS_DIR / "keys.json"
SALT_FILE = SECRETS_DIR / "salt"
MASTER_KEY_FILE = SECRETS_DIR / "master.key"

_PBKDF2_ITERATIONS = 600_000
_LEGACY_PBKDF2_ITERATIONS = 100_000


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _write_private_bytes(path: Path, data: bytes) -> None:
    _ensure_private_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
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


class SecretsManager:
    """Manages encrypted secrets storage with keyring backend and file fallback."""

    def __init__(self, master_password: str | None = None) -> None:
        self._master_password = master_password or os.environ.get("ATLAS_MASTER_PASSWORD")
        self._fernet: Fernet | None = None
        self._legacy_fernet: Fernet | None = None
        self._keyring_available = self._check_keyring()
        self._initialized = False

    def _check_keyring(self) -> bool:
        """Check if a functional system keyring backend is available."""
        try:
            import keyring
            kr = keyring.get_keyring()
            # Treat fail/null keyrings as unavailable on headless Linux
            kr_name = type(kr).__name__.lower()
            if "fail" in kr_name or "null" in kr_name:
                return False
            return True
        except Exception:
            return False

    def _derive_key(self, password: str, salt: bytes, iterations: int = _PBKDF2_ITERATIONS) -> bytes:
        """Derive encryption key from password and salt."""
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=iterations,
        )
        return base64.urlsafe_b64encode(kdf.derive(password.encode()))

    def _get_or_create_salt(self) -> bytes:
        """Get existing salt or create new one with 0600 permissions."""
        if SALT_FILE.exists():
            try:
                os.chmod(SALT_FILE, 0o600)
            except OSError:
                pass
            return SALT_FILE.read_bytes()
        salt = os.urandom(16)
        _write_private_bytes(SALT_FILE, salt)
        return salt

    def _get_or_create_persisted_master_key(self) -> str:
        """Persist a generated master key in a 0600 file for headless devices."""
        if MASTER_KEY_FILE.exists():
            try:
                os.chmod(MASTER_KEY_FILE, 0o600)
            except OSError:
                pass
            val = MASTER_KEY_FILE.read_text(encoding="utf-8").strip()
            if val:
                return val
        generated = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        _write_private_bytes(MASTER_KEY_FILE, generated.encode("ascii"))
        logger.info("Initialized local secrets master key file (0600)")
        return generated

    def _init_fernet(self) -> None:
        """Initialize Fernet cipher for file-based encryption."""
        if self._fernet is not None:
            return
        if not self._master_password:
            raise ValueError("Master password required for file-based encryption")
        salt = self._get_or_create_salt()
        key = self._derive_key(self._master_password, salt, _PBKDF2_ITERATIONS)
        self._fernet = Fernet(key)
        legacy_key = self._derive_key(self._master_password, salt, _LEGACY_PBKDF2_ITERATIONS)
        self._legacy_fernet = Fernet(legacy_key)

    def initialize(self, master_password: str | None = None) -> bool:
        """Initialize the secrets manager."""
        if master_password:
            self._master_password = master_password
        elif not self._master_password and not self._keyring_available:
            self._master_password = self._get_or_create_persisted_master_key()

        if self._master_password and not self._keyring_available:
            self._init_fernet()

        self._initialized = True
        return True

    def set_secret(self, key: str, value: str) -> bool:
        """Store a secret value."""
        if not self._initialized:
            self.initialize()

        if self._keyring_available:
            try:
                import keyring
                keyring.set_password(KEYRING_SERVICE, key, value)
                self._track_key_in_file(key)
                return True
            except Exception as exc:
                logger.warning("Keyring write failed, falling back to file: %s", exc)

        if not self._master_password:
            self._master_password = self._get_or_create_persisted_master_key()
        existing = self._read_file_secrets()
        existing[key] = value
        return self._write_file_secrets(existing)

    def _track_key_in_file(self, key: str) -> None:
        """Track a key name in index file without storing the value."""
        try:
            if KEYS_INDEX_FILE.exists():
                keys = json.loads(KEYS_INDEX_FILE.read_text(encoding="utf-8"))
            else:
                keys = []

            if key not in keys:
                keys.append(key)
                _write_private_bytes(KEYS_INDEX_FILE, json.dumps(keys).encode("utf-8"))
        except Exception:
            pass

    def get_secret(self, key: str) -> str | None:
        """Retrieve a secret value."""
        if not self._initialized:
            self.initialize()

        if self._keyring_available:
            try:
                import keyring
                value = keyring.get_password(KEYRING_SERVICE, key)
                if value:
                    return value
            except Exception:
                pass

        secrets = self._read_file_secrets()
        return secrets.get(key)

    def delete_secret(self, key: str) -> bool:
        """Delete a secret."""
        if not self._initialized:
            self.initialize()

        success = False
        if self._keyring_available:
            try:
                import keyring
                keyring.delete_password(KEYRING_SERVICE, key)
                success = True
            except Exception:
                pass

        secrets = self._read_file_secrets()
        if key in secrets:
            del secrets[key]
            self._write_file_secrets(secrets)
            success = True

        if KEYS_INDEX_FILE.exists():
            try:
                keys = json.loads(KEYS_INDEX_FILE.read_text(encoding="utf-8"))
                if key in keys:
                    keys.remove(key)
                    _write_private_bytes(KEYS_INDEX_FILE, json.dumps(keys).encode("utf-8"))
                    success = True
            except Exception:
                pass

        return success

    def list_secrets(self) -> list[str]:
        """List all secret keys (not values)."""
        if not self._initialized:
            self.initialize()

        keys: set[str] = set()
        if KEYS_INDEX_FILE.exists():
            try:
                keys.update(json.loads(KEYS_INDEX_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass

        secrets = self._read_file_secrets()
        keys.update(secrets.keys())
        return sorted(keys)

    def _read_file_secrets(self) -> dict[str, str]:
        """Read and decrypt secrets from file."""
        if not SECRETS_FILE.exists():
            return {}
        if not self._fernet:
            if not self._master_password:
                self._master_password = self._get_or_create_persisted_master_key()
            self._init_fernet()

        if self._fernet is None:
            return {}

        try:
            encrypted = SECRETS_FILE.read_bytes()
            try:
                decrypted = self._fernet.decrypt(encrypted)
            except InvalidToken:
                if self._legacy_fernet is None:
                    raise
                decrypted = self._legacy_fernet.decrypt(encrypted)
            data = json.loads(decrypted.decode("utf-8"))
            return dict(data) if isinstance(data, dict) else {}
        except Exception as exc:
            logger.warning("Failed to read secrets file: %s", exc)
            return {}

    def _write_file_secrets(self, secrets: dict[str, str]) -> bool:
        """Encrypt and write secrets to file with 0600 permissions."""
        if not self._fernet:
            self._init_fernet()

        if self._fernet is None:
            return False

        try:
            data = json.dumps(secrets).encode("utf-8")
            encrypted = self._fernet.encrypt(data)
            _write_private_bytes(SECRETS_FILE, encrypted)
            return True
        except Exception as exc:
            logger.error("Failed to write secrets file: %s", exc)
            return False

    def migrate_to_keyring(self) -> int:
        """Migrate file-based secrets to system keyring."""
        if not self._keyring_available:
            return 0

        secrets = self._read_file_secrets()
        count = 0
        for key, value in secrets.items():
            try:
                import keyring
                keyring.set_password(KEYRING_SERVICE, key, value)
                count += 1
            except Exception:
                pass
        return count


_secrets_manager: SecretsManager | None = None


def get_secrets_manager(master_password: str | None = None) -> SecretsManager:
    """Get or create the global SecretsManager instance."""
    global _secrets_manager
    if _secrets_manager is None:
        _secrets_manager = SecretsManager(master_password)
    return _secrets_manager


def set_api_key(provider: str, api_key: str) -> bool:
    """Store an API key for a provider."""
    mgr = get_secrets_manager()
    return mgr.set_secret(f"api_key.{provider}", api_key)


def get_api_key(provider: str) -> str | None:
    """Retrieve an API key for a provider."""
    mgr = get_secrets_manager()
    return mgr.get_secret(f"api_key.{provider}")


def delete_api_key(provider: str) -> bool:
    """Delete an API key for a provider."""
    mgr = get_secrets_manager()
    return mgr.delete_secret(f"api_key.{provider}")


def list_api_keys() -> dict[str, bool]:
    """List which providers have API keys configured."""
    mgr = get_secrets_manager()
    all_keys = mgr.list_secrets()
    providers = [k.replace("api_key.", "") for k in all_keys if k.startswith("api_key.")]
    return {p: True for p in providers}


def sync_config_to_secrets(config: Any) -> int:
    """Sync API keys from config into secure storage."""
    count = 0
    ai_cfg = getattr(config, "ai", None)
    if not ai_cfg:
        return 0
    for provider in ("gemini", "deepseek", "kimi", "qwen"):
        key = getattr(ai_cfg, f"{provider}_api_key", None)
        if key and set_api_key(provider, key):
            count += 1
    return count


def sync_secrets_to_config(config: Any) -> int:
    """Load API keys from secure storage into config."""
    count = 0
    ai_cfg = getattr(config, "ai", None)
    if not ai_cfg:
        return 0
    for provider in ("gemini", "deepseek", "kimi", "qwen"):
        key = get_api_key(provider)
        if key:
            setattr(ai_cfg, f"{provider}_api_key", key)
            count += 1
    return count


__all__ = [
    "SecretsManager",
    "get_secrets_manager",
    "set_api_key",
    "get_api_key",
    "delete_api_key",
    "list_api_keys",
    "sync_config_to_secrets",
    "sync_secrets_to_config",
]
