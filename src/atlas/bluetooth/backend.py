"""Abstract base class for Atlas OS Bluetooth backends.

The BluetoothService operates exclusively through this interface.
Concrete backends (BlueZBackend over D-Bus on Linux, SystemBluetoothBackend
on desktop/PCs) implement it without altering service or API layers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from atlas.bluetooth.models import AdapterStatus, BluetoothDevice


class BluetoothBackend(ABC):
    """Abstract Bluetooth backend interface.

    Implementations must be safe to call from async contexts and map adapter/device
    failures onto subclasses of ``atlas.bluetooth.errors.BluetoothError``.
    """

    @abstractmethod
    async def is_available(self) -> bool:
        """Return True if this backend is operational on the current system."""

    @abstractmethod
    async def status(self) -> AdapterStatus:
        """Return current Bluetooth adapter availability and state."""

    @abstractmethod
    async def set_power(self, on: bool) -> AdapterStatus:
        """Turn the Bluetooth adapter radio on or off."""

    @abstractmethod
    async def list_devices(self, paired_only: bool = False) -> list[BluetoothDevice]:
        """List known devices, optionally restricted to paired devices."""

    @abstractmethod
    async def scan(self, duration: int = 8) -> list[BluetoothDevice]:
        """Actively scan for nearby Bluetooth devices for ``duration`` seconds."""

    @abstractmethod
    async def pair(self, address: str) -> BluetoothDevice:
        """Pair with the device identified by ``address``."""

    @abstractmethod
    async def connect(self, address: str) -> BluetoothDevice:
        """Connect to the device identified by ``address``."""

    @abstractmethod
    async def disconnect(self, address: str) -> BluetoothDevice:
        """Disconnect from the device identified by ``address``."""

    @abstractmethod
    async def trust(self, address: str, trusted: bool = True) -> BluetoothDevice:
        """Set or clear trust on the device identified by ``address``."""

    @abstractmethod
    async def remove(self, address: str) -> None:
        """Unpair and forget the device identified by ``address``."""
