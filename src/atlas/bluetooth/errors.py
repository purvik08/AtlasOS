"""Bluetooth error types shared by the service layer and the API."""

from __future__ import annotations


class BluetoothError(Exception):
    """Base class for Bluetooth failures."""


class BluetoothUnavailableError(BluetoothError):
    """No adapter present, or the Bluetooth stack is not running."""


class DeviceNotFoundError(BluetoothError):
    """The requested device address is unknown to the adapter."""


class BluetoothOperationError(BluetoothError):
    """A pair/connect/disconnect/remove operation failed."""
