"""Atlas OS Bluetooth subsystem (service and backend arrive in phase 2)."""

from __future__ import annotations

from atlas.bluetooth.errors import (
    BluetoothError,
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)

__all__ = [
    "BluetoothError",
    "BluetoothOperationError",
    "BluetoothUnavailableError",
    "DeviceNotFoundError",
]
