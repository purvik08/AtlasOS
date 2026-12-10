"""Bluetooth data models and audio-profile helpers for Atlas OS."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Standard Bluetooth SIG audio service UUIDs (full 128-bit lowercase form).
AUDIO_PROFILE_UUIDS: frozenset[str] = frozenset(
    {
        "0000110a-0000-1000-8000-00805f9b34fb",  # Audio Source
        "0000110b-0000-1000-8000-00805f9b34fb",  # Audio Sink (A2DP)
        "0000110d-0000-1000-8000-00805f9b34fb",  # Advanced Audio Distribution
        "0000110e-0000-1000-8000-00805f9b34fb",  # A/V Remote Control
        "00001108-0000-1000-8000-00805f9b34fb",  # Headset (HSP)
        "0000111e-0000-1000-8000-00805f9b34fb",  # Handsfree (HFP)
        "00001203-0000-1000-8000-00805f9b34fb",  # Generic Audio
    }
)

AUDIO_ICONS: frozenset[str] = frozenset(
    {
        "audio-card",
        "audio-headphones",
        "audio-headset",
        "audio-speakers",
        "multimedia-player",
    }
)


def normalize_mac(address: str) -> str:
    """Normalize a Bluetooth MAC address to colon-separated uppercase."""
    cleaned = address.strip().replace("-", ":").upper()
    if len(cleaned) == 12 and ":" not in cleaned:
        cleaned = ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))
    return cleaned


def is_audio_device(
    uuids: list[str] | tuple[str, ...] = (),
    icon: str = "",
    device_class: int | None = None,
) -> bool:
    """Return True if metadata indicates an audio output/headset device."""
    if icon and (icon in AUDIO_ICONS or icon.startswith("audio-")):
        return True
    lowered = {u.lower() for u in uuids}
    if lowered & AUDIO_PROFILE_UUIDS:
        return True
    # Bluetooth Major Device Class 0x04 (bits 8..12) == Audio/Video
    if device_class is not None and (device_class & 0x1F00) == 0x0400:
        return True
    return False


@dataclass
class AdapterStatus:
    """State of the local Bluetooth adapter."""

    available: bool
    powered: bool = False
    discovering: bool = False
    discoverable: bool = False
    pairable: bool = True
    address: str | None = None
    name: str | None = None
    alias: str | None = None
    backend: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "powered": self.powered,
            "discovering": self.discovering,
            "discoverable": self.discoverable,
            "pairable": self.pairable,
            "address": self.address,
            "name": self.name,
            "alias": self.alias,
            "backend": self.backend,
        }


@dataclass
class BluetoothDevice:
    """Discovered or paired Bluetooth device."""

    address: str
    name: str = ""
    alias: str = ""
    paired: bool = False
    connected: bool = False
    trusted: bool = False
    blocked: bool = False
    rssi: int | None = None
    icon: str = ""
    device_class: int | None = None
    uuids: list[str] = field(default_factory=list)
    is_audio: bool | None = None
    audio_routed: bool = False
    audio_sink: str | None = None

    def __post_init__(self) -> None:
        self.address = normalize_mac(self.address)
        if not self.alias:
            self.alias = self.name or self.address
        if not self.name:
            self.name = self.alias
        if self.is_audio is None:
            self.is_audio = is_audio_device(self.uuids, self.icon, self.device_class)

    def to_dict(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "name": self.name,
            "alias": self.alias,
            "paired": self.paired,
            "connected": self.connected,
            "trusted": self.trusted,
            "blocked": self.blocked,
            "rssi": self.rssi,
            "icon": self.icon,
            "device_class": self.device_class,
            "uuids": list(self.uuids),
            "is_audio": bool(self.is_audio),
            "audio_routed": self.audio_routed,
            "audio_sink": self.audio_sink,
        }
