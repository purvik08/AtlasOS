"""Bluetooth subsystem for Atlas OS (BlueZ D-Bus, PC fallback, PipeWire audio)."""

from atlas.bluetooth.backend import BluetoothBackend
from atlas.bluetooth.bluez_backend import BlueZBackend
from atlas.bluetooth.errors import (
    BluetoothError,
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)
from atlas.bluetooth.models import AdapterStatus, BluetoothDevice, is_audio_device, normalize_mac
from atlas.bluetooth.pipewire import PipeWireAudioRouter
from atlas.bluetooth.service import BluetoothService
from atlas.bluetooth.system_backend import SystemBluetoothBackend

__all__ = [
    "AdapterStatus",
    "BluetoothBackend",
    "BluetoothDevice",
    "BluetoothError",
    "BluetoothOperationError",
    "BluetoothService",
    "BluetoothUnavailableError",
    "BlueZBackend",
    "DeviceNotFoundError",
    "PipeWireAudioRouter",
    "SystemBluetoothBackend",
    "is_audio_device",
    "normalize_mac",
]
