"""Async API controllers for Kiosk CLI and dashboard telemetry."""

from __future__ import annotations

from typing import Any

from atlas.api.sdk import AtlasSDK
from atlas.ui.kiosk.api_models import (
    ChatSession,
    ModelRegistry,
    ProviderHealth,
    ProviderStatus,
    SystemInfo,
)


class _BaseController:
    def __init__(self, url: str = "http://localhost:8000", api_key: str | None = None) -> None:
        self._sdk = AtlasSDK(base_url=url, api_key=api_key)

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self._sdk.close()


class SystemController(_BaseController):
    async def update(self) -> SystemInfo:
        return await SystemInfo.fetch(self._sdk)


class ModelController(_BaseController):
    async def refresh(self, provider: str | None = None) -> ModelRegistry:
        return await ModelRegistry.fetch(self._sdk, provider=provider)


class ProviderController(_BaseController):
    async def list_providers(self) -> list[dict[str, Any]]:
        try:
            return await self._sdk.list_providers()
        except Exception:
            return []

    async def check_all(self, names: list[str]) -> list[ProviderHealth]:
        results: list[ProviderHealth] = []
        for name in names:
            try:
                results.append(await ProviderHealth.fetch(self._sdk, name))
            except Exception as exc:
                results.append(
                    ProviderHealth(name=name, status=ProviderStatus.UNHEALTHY, error=str(exc))
                )
        return results


class SessionController(_BaseController):
    async def list(self) -> list[ChatSession]:
        try:
            return await ChatSession.fetch_all(self._sdk)
        except Exception:
            return []


class KioskDashboard:
    """Aggregated async dashboard client for the Kiosk CLI."""

    def __init__(self, url: str = "http://localhost:8000", api_key: str | None = None) -> None:
        self._sdk = AtlasSDK(base_url=url, api_key=api_key)
        self.system = SystemController(url, api_key)
        self.models = ModelController(url, api_key)
        self.providers = ProviderController(url, api_key)
        self.sessions = SessionController(url, api_key)

    async def __aenter__(self) -> KioskDashboard:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.system._sdk.close()
        await self.models._sdk.close()
        await self.providers._sdk.close()
        await self.sessions._sdk.close()
        await self._sdk.close()

    async def refresh_all(self) -> dict[str, Any]:
        sys_info = await self.system.update()
        model_reg = await self.models.refresh()
        prov_raw = await self.providers.list_providers()
        names = [p.get("name", "") for p in prov_raw if p.get("name")]
        prov_health = await self.providers.check_all(names) if names else []
        sess_list = await self.sessions.list()
        return {
            "system": sys_info,
            "models": model_reg,
            "providers": prov_health,
            "sessions": sess_list,
            "session_count": len(sess_list),
        }


async def create_kiosk_controllers(
    url: str = "http://localhost:8000",
    api_key: str | None = None,
) -> KioskDashboard:
    """Factory creating a :class:`KioskDashboard` connected to *url*."""
    return KioskDashboard(url=url, api_key=api_key)


__all__ = [
    "KioskDashboard",
    "ModelController",
    "ProviderController",
    "SessionController",
    "SystemController",
    "create_kiosk_controllers",
]
