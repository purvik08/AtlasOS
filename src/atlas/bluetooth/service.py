"""High-level BluetoothService facade for Atlas OS.

Follows the same backend-delegation pattern as :class:`atlas.network.NetworkService`:
- Default backend on Linux with D-Bus / BlueZ: :class:`BlueZBackend`.
- Cross-platform fallback on Windows, macOS, or Linux without ``dbus-next``:
  :class:`SystemBluetoothBackend`.
- Automatically routes connected audio devices (speakers/headsets) to PipeWire
  default audio output via :class:`PipeWireAudioRouter`.
"""

from __future__ import annotations

import logging
import platform
from typing import Any

from atlas.bluetooth.backend import BluetoothBackend
from atlas.bluetooth.bluez_backend import BlueZBackend
from atlas.bluetooth.errors import BluetoothUnavailableError
from atlas.bluetooth.models import AdapterStatus, BluetoothDevice, normalize_mac
from atlas.bluetooth.pipewire import PipeWireAudioRouter
from atlas.bluetooth.system_backend import SystemBluetoothBackend

logger = logging.getLogger(__name__)


def select_default_backend() -> BluetoothBackend:
    """Return the default backend for the current OS platform."""
    if platform.system().lower() == "linux":
        return BlueZBackend()
    return SystemBluetoothBackend()


class BluetoothService:
    """Programmatic Bluetooth management service for Atlas OS."""

    def __init__(
        self,
        backend: BluetoothBackend | None = None,
        audio_router: PipeWireAudioRouter | None = None,
        fallback_backend: BluetoothBackend | None = None,
    ) -> None:
        self._explicit_backend = backend is not None
        self._backend: BluetoothBackend = backend if backend is not None else select_default_backend()
        self._fallback_backend: BluetoothBackend | None = (
            fallback_backend
            if fallback_backend is not None
            else (None if self._explicit_backend else SystemBluetoothBackend())
        )
        self._allow_fallback = (fallback_backend is not None) or (not self._explicit_backend)
        self._audio_router = audio_router or PipeWireAudioRouter()
        self._available: bool | None = None

    @property
    def backend(self) -> BluetoothBackend:
        return self._backend

    @property
    def audio_router(self) -> PipeWireAudioRouter:
        return self._audio_router

    async def _resolve_backend(self) -> BluetoothBackend:
        """Select primary backend or fall back to SystemBluetoothBackend on Linux if needed."""
        if self._available is None:
            try:
                ok = await self._backend.is_available()
            except Exception as exc:
                logger.debug("Primary Bluetooth backend check failed: %s", exc)
                ok = False
            if (
                not ok
                and self._allow_fallback
                and self._fallback_backend is not None
                and self._fallback_backend is not self._backend
            ):
                try:
                    if await self._fallback_backend.is_available():
                        logger.info(
                            "Primary Bluetooth backend %s unavailable; using %s",
                            type(self._backend).__name__,
                            type(self._fallback_backend).__name__,
                        )
                        self._backend = self._fallback_backend
                        ok = True
                except Exception as exc:
                    logger.debug("Fallback Bluetooth backend check failed: %s", exc)
            self._available = ok
        return self._backend

    async def is_available(self) -> bool:
        """Check if any Bluetooth backend is available (caches result)."""
        await self._resolve_backend()
        return bool(self._available)

    async def status(self) -> AdapterStatus:
        """Return adapter availability, power, and discovery state."""
        backend = await self._resolve_backend()
        return await backend.status()

    async def set_power(self, on: bool) -> AdapterStatus:
        """Turn the Bluetooth adapter on or off."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        return await backend.set_power(bool(on))

    async def list_devices(self, paired_only: bool = False) -> list[BluetoothDevice]:
        """List known Bluetooth devices."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        return await backend.list_devices(paired_only=paired_only)

    async def scan(self, duration: int = 8) -> list[BluetoothDevice]:
        """Scan for nearby Bluetooth devices."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        return await backend.scan(duration=duration)

    async def _maybe_route_audio(self, device: BluetoothDevice) -> BluetoothDevice:
        """Route connected audio devices (speakers/headsets) to PipeWire default sink."""
        should_check = bool(device.connected and (device.is_audio or not device.uuids))
        if not should_check:
            return device
        try:
            sink = await self._audio_router.route_output(device.address)
            if sink:
                device.audio_routed = True
                device.audio_sink = sink
        except Exception as exc:
            logger.debug("PipeWire auto-routing skipped for %s: %s", device.address, exc)
        return device

    async def pair(self, address: str, *, auto_route: bool = True) -> BluetoothDevice:
        """Pair with ``address``; if already connected as audio, route to PipeWire."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        dev = await backend.pair(normalize_mac(address))
        if auto_route:
            dev = await self._maybe_route_audio(dev)
        return dev

    async def connect(self, address: str, *, auto_route: bool = True) -> BluetoothDevice:
        """Connect to ``address`` and auto-route audio speakers to PipeWire."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        dev = await backend.connect(normalize_mac(address))
        if auto_route:
            dev = await self._maybe_route_audio(dev)
        return dev

    async def pair_and_connect(self, address: str, *, trust: bool = True) -> BluetoothDevice:
        """Convenience workflow: pair, optionally trust, connect, and route audio."""
        addr = normalize_mac(address)
        dev = await self.pair(addr, auto_route=False)
        if trust:
            dev = await self.trust(addr, True)
        if not dev.connected:
            dev = await self.connect(addr, auto_route=True)
        else:
            dev = await self._maybe_route_audio(dev)
        return dev

    async def disconnect(self, address: str) -> BluetoothDevice:
        """Disconnect from ``address``."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        return await backend.disconnect(normalize_mac(address))

    async def trust(self, address: str, trusted: bool = True) -> BluetoothDevice:
        """Mark ``address`` as trusted for automatic reconnection."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        return await backend.trust(normalize_mac(address), trusted=trusted)

    async def remove(self, address: str) -> None:
        """Unpair and forget ``address``."""
        backend = await self._resolve_backend()
        if not await self.is_available():
            raise BluetoothUnavailableError("Bluetooth adapter is unavailable")
        await backend.remove(normalize_mac(address))

    def to_dict(self) -> dict[str, Any]:
        """Status summary matching ``NetworkService.to_dict()``."""
        return {
            "backend": type(self._backend).__name__,
            "available": self._available,
            "pipewire_available": self._audio_router.is_available(),
        }
