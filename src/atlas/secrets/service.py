"""SecretsService — programmatic facade for Atlas OS secrets management."""

from __future__ import annotations

from atlas.secrets.core import SecretsManager, get_secrets_manager


class SecretsService:
    """High-level service wrapper around :class:`~atlas.secrets.core.SecretsManager`."""

    def __init__(self, manager: SecretsManager | None = None) -> None:
        self._manager = manager or get_secrets_manager()

    def initialize(self) -> bool:
        return self._manager.initialize()

    def get_secret(self, key: str) -> str | None:
        return self._manager.get_secret(key)

    def set_secret(self, key: str, value: str) -> bool:
        return self._manager.set_secret(key, value)

    def delete_secret(self, key: str) -> bool:
        return self._manager.delete_secret(key)

    def list_secrets(self) -> list[str]:
        return self._manager.list_secrets()


__all__ = ["SecretsService"]
