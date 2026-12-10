"""API-backed data models for Kiosk CLI and Desktop ApiService."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from atlas.ai.providers.base import ProviderStatus


@dataclass
class SystemInfo:
    """System status and resource telemetry."""

    status: str = "unknown"
    cpu_usage: float = 0.0
    memory_usage: float = 0.0
    uptime: str = "0s"
    error: str | None = None

    @classmethod
    async def fetch(cls, sdk: Any) -> SystemInfo:
        try:
            data = await sdk.system_info()
            uptime_sec = float(data.get("uptime_seconds", 0.0))
            return cls(
                status=str(data.get("runtime_state", "running")),
                cpu_usage=float(data.get("cpu_percent", 0.0)),
                memory_usage=float(data.get("memory_percent", 0.0)),
                uptime=f"{int(uptime_sec)}s",
            )
        except Exception as exc:
            return cls(status="error", error=str(exc))


@dataclass
class ModelInfo:
    """Model entry fetched from the backend API."""

    name: str
    provider: str = ""
    size_gb: float = 0.0
    quantization: str = ""
    loaded: bool = False

    @classmethod
    async def fetch(cls, sdk: Any, model_id: str) -> ModelInfo:
        data = await sdk.get_model(model_id)
        size_bytes = float(data.get("size_bytes", 0))
        return cls(
            name=str(data.get("display_name") or data.get("model_id", model_id)),
            provider=str(data.get("provider", "")),
            size_gb=round(size_bytes / (1024**3), 2),
            quantization=str(data.get("quantization", "")),
            loaded=bool(data.get("loaded", False)),
        )


@dataclass
class ModelRegistry:
    """Model registry snapshot fetched from the backend API."""

    models: list[ModelInfo] = field(default_factory=list)
    total_count: int = 0
    loaded_count: int = 0
    error: str | None = None

    @classmethod
    async def fetch(cls, sdk: Any, provider: str | None = None) -> ModelRegistry:
        try:
            raw = await sdk.list_models(provider=provider)
            items = [
                ModelInfo(
                    name=str(m.get("display_name") or m.get("model_id", "")),
                    provider=str(m.get("provider", "")),
                    size_gb=round(float(m.get("size_bytes", 0)) / (1024**3), 2),
                    quantization=str(m.get("quantization", "")),
                    loaded=bool(m.get("loaded", False)),
                )
                for m in raw
            ]
            return cls(
                models=items,
                total_count=len(items),
                loaded_count=sum(1 for m in items if m.loaded),
            )
        except Exception as exc:
            return cls(error=str(exc))


@dataclass
class ProviderHealth:
    """Provider health snapshot fetched from the backend API."""

    name: str
    status: ProviderStatus = ProviderStatus.UNLOADED
    models_count: int = 0
    last_check: datetime = field(default_factory=datetime.now)
    error: str | None = None

    @classmethod
    async def fetch(cls, sdk: Any, name: str) -> ProviderHealth:
        data = await sdk.provider_health(name)
        raw_status = str(data.get("status", "unloaded")).lower()
        try:
            status = ProviderStatus(raw_status)
        except ValueError:
            status = ProviderStatus.UNHEALTHY
        return cls(
            name=name,
            status=status,
            models_count=len(data.get("loaded_models", [])),
            last_check=datetime.now(),
        )


@dataclass
class ChatSession:
    """Chat session summary fetched from the backend API."""

    id: str
    provider: str = ""
    model: str = ""
    role: str = ""
    message_count: int = 0
    created_at: datetime = field(default_factory=datetime.now)

    @classmethod
    async def fetch_all(cls, sdk: Any) -> list[ChatSession]:
        raw = await sdk.list_sessions()
        out: list[ChatSession] = []
        for s in raw:
            created = s.get("created_at")
            dt = datetime.fromisoformat(created) if isinstance(created, str) else datetime.now()
            out.append(
                cls(
                    id=str(s.get("session_id") or s.get("id", "")),
                    provider=str(s.get("provider", "")),
                    model=str(s.get("model", "")),
                    role=str(s.get("role", "")),
                    message_count=int(s.get("message_count", 0)),
                    created_at=dt,
                )
            )
        return out

    @classmethod
    async def create(cls, sdk: Any, provider: str = "", model: str = "") -> ChatSession:
        data = await sdk.create_session(provider=provider or None, model=model or None)
        return cls(
            id=str(data.get("session_id") or data.get("id", "")),
            provider=str(data.get("provider", provider)),
            model=str(data.get("model", model)),
            role=str(data.get("role", "")),
        )


__all__ = [
    "ChatSession",
    "ModelInfo",
    "ModelRegistry",
    "ProviderHealth",
    "ProviderStatus",
    "SystemInfo",
]
