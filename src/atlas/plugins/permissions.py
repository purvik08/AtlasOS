"""Plugin permission system for Atlas OS (Manifest v2 + helper policy).

Architecture:
    Plugin manifest declares required permissions in ``atlas-plugin.yaml``:
        permissions: ["network", "gpio", "ai.inference"]

    Permissions are reviewed via the Kiosk consent prompt before a plugin
    runs in its isolated worker process, audited to ``plugin_audit.jsonl``,
    and enforced both in-process and by ``atlas-helper`` over IPC.
    The ``shell`` permission is marked dangerous and requires explicit approval.
"""

from __future__ import annotations

import logging
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class Permission(str, Enum):
    """Declared plugin capability permissions."""

    # File system
    FILESYSTEM_READ = "filesystem.read"
    FILESYSTEM_WRITE = "filesystem.write"

    # Network & wireless
    NETWORK = "network"
    BLUETOOTH = "bluetooth"

    # Audio & UI
    AUDIO = "audio"
    UI_OVERLAY = "ui.overlay"

    # AI inference (local and cloud)
    AI_INFERENCE = "ai.inference"

    # Memory access
    MEMORY_READ = "memory.read"
    MEMORY_WRITE = "memory.write"

    # MQTT pub/sub
    MQTT = "mqtt"

    # Plugin management (install/remove other plugins)
    PLUGIN_MANAGE = "plugin.manage"

    # Hardware buses (proxied through atlas-helper)
    GPIO = "gpio"
    I2C = "i2c"
    SPI = "spi"
    SERIAL = "serial"

    # Machine control (proxied through atlas-helper)
    SERVICES = "services"
    PACKAGES = "packages"
    REBOOT = "reboot"
    SYSTEM_ADMIN = "system.admin"

    # Dangerous: raw command execution (denied by default; requires explicit confirmation)
    SHELL = "shell"


HIGH_RISK_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.GPIO,
        Permission.I2C,
        Permission.SPI,
        Permission.SERIAL,
        Permission.SERVICES,
        Permission.PACKAGES,
        Permission.REBOOT,
        Permission.SYSTEM_ADMIN,
        Permission.PLUGIN_MANAGE,
    }
)

DANGEROUS_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.SHELL,
        Permission.REBOOT,
        Permission.PACKAGES,
        Permission.SYSTEM_ADMIN,
    }
)

PERMISSION_METADATA: dict[Permission, dict[str, Any]] = {
    Permission.FILESYSTEM_READ: {
        "risk": "low",
        "title": "Read Files",
        "description": "Read files within plugin-permitted data paths.",
        "requires_confirmation": False,
    },
    Permission.FILESYSTEM_WRITE: {
        "risk": "medium",
        "title": "Write Files",
        "description": "Create or modify files in permitted storage paths.",
        "requires_confirmation": False,
    },
    Permission.NETWORK: {
        "risk": "medium",
        "title": "Network Access",
        "description": "Make outbound network connections or inspect network interfaces.",
        "requires_confirmation": False,
    },
    Permission.BLUETOOTH: {
        "risk": "medium",
        "title": "Bluetooth Control",
        "description": "Inspect or connect Bluetooth devices.",
        "requires_confirmation": False,
    },
    Permission.AUDIO: {
        "risk": "low",
        "title": "Audio Access",
        "description": "Play audio or access speech/audio output streams.",
        "requires_confirmation": False,
    },
    Permission.UI_OVERLAY: {
        "risk": "low",
        "title": "Kiosk UI Display",
        "description": "Present full-screen UI panels and notifications on the kiosk.",
        "requires_confirmation": False,
    },
    Permission.AI_INFERENCE: {
        "risk": "low",
        "title": "AI Inference",
        "description": "Query loaded local or permitted AI models.",
        "requires_confirmation": False,
    },
    Permission.MEMORY_READ: {
        "risk": "low",
        "title": "Read Memory",
        "description": "Read entries from Atlas OS conversational memory.",
        "requires_confirmation": False,
    },
    Permission.MEMORY_WRITE: {
        "risk": "medium",
        "title": "Write Memory",
        "description": "Store or update Atlas OS conversational memory.",
        "requires_confirmation": False,
    },
    Permission.MQTT: {
        "risk": "medium",
        "title": "MQTT Messaging",
        "description": "Publish or subscribe to MQTT IoT topics.",
        "requires_confirmation": False,
    },
    Permission.PLUGIN_MANAGE: {
        "risk": "high",
        "title": "Manage Plugins",
        "description": "Enable, disable, or inspect other installed plugins.",
        "requires_confirmation": True,
    },
    Permission.GPIO: {
        "risk": "high",
        "title": "GPIO Hardware Pins",
        "description": "Read or drive Raspberry Pi GPIO pins via atlas-helper.",
        "requires_confirmation": False,
    },
    Permission.I2C: {
        "risk": "high",
        "title": "I2C Bus Access",
        "description": "Communicate with I2C sensors and peripherals via atlas-helper.",
        "requires_confirmation": False,
    },
    Permission.SPI: {
        "risk": "high",
        "title": "SPI Bus Access",
        "description": "Communicate with SPI peripherals via atlas-helper.",
        "requires_confirmation": False,
    },
    Permission.SERIAL: {
        "risk": "high",
        "title": "Serial / UART Ports",
        "description": "Read and write UART/USB serial devices via atlas-helper.",
        "requires_confirmation": False,
    },
    Permission.SERVICES: {
        "risk": "high",
        "title": "Systemd Services",
        "description": "Inspect or control allowed systemd services via atlas-helper.",
        "requires_confirmation": True,
    },
    Permission.PACKAGES: {
        "risk": "dangerous",
        "title": "System Packages",
        "description": "Install or remove system apt packages via atlas-helper.",
        "requires_confirmation": True,
    },
    Permission.REBOOT: {
        "risk": "dangerous",
        "title": "System Reboot / Power",
        "description": "Reboot or shut down the device via atlas-helper.",
        "requires_confirmation": True,
    },
    Permission.SYSTEM_ADMIN: {
        "risk": "dangerous",
        "title": "System Administration",
        "description": "Perform privileged device configuration changes.",
        "requires_confirmation": True,
    },
    Permission.SHELL: {
        "risk": "dangerous",
        "title": "Raw Shell Command (DANGEROUS)",
        "description": "Execute arbitrary OS shell commands; blocked by default and requires explicit confirmation.",
        "requires_confirmation": True,
    },
}


def describe_permission(permission_str: str) -> dict[str, Any]:
    """Return human-readable metadata and risk rating for a permission string."""
    try:
        perm = Permission(permission_str)
        meta = PERMISSION_METADATA[perm]
        return {
            "name": perm.value,
            "known": True,
            "dangerous": perm in DANGEROUS_PERMISSIONS,
            **meta,
        }
    except ValueError:
        return {
            "name": permission_str,
            "known": False,
            "dangerous": True,
            "risk": "unknown",
            "title": permission_str,
            "description": "Unrecognized permission declared by plugin.",
            "requires_confirmation": True,
        }


def is_dangerous_permission(permission: str | Permission) -> bool:
    """Return True if a permission carries high/dangerous host privileges."""
    try:
        perm = permission if isinstance(permission, Permission) else Permission(permission)
    except ValueError:
        return True
    return perm in DANGEROUS_PERMISSIONS


class PermissionDeniedError(PermissionError):
    """Raised when a plugin attempts to use an undeclared or unconsented permission."""

    def __init__(self, plugin_name: str, permission: Permission | str, reason: str = "") -> None:
        self.plugin_name = plugin_name
        self.permission = permission
        perm_val = permission.value if isinstance(permission, Permission) else str(permission)
        msg = reason or (
            f"Plugin '{plugin_name}' attempted to use undeclared permission "
            f"'{perm_val}'. Add '{perm_val}' to the plugin's manifest permissions list."
        )
        super().__init__(msg)


class PermissionRegistry:
    """Registry of granted permissions per plugin."""

    def __init__(self) -> None:
        self._grants: dict[str, set[Permission]] = {}

    def register(self, plugin_name: str, permissions: list[str]) -> None:
        """Register permissions granted to a plugin."""
        granted: set[Permission] = set()
        for p in permissions:
            try:
                granted.add(Permission(p))
            except ValueError:
                logger.warning(
                    "Plugin '%s' declared unknown permission '%s' — ignored",
                    plugin_name,
                    p,
                )
        self._grants[plugin_name] = granted
        logger.debug(
            "Registered %d permission(s) for plugin '%s': %s",
            len(granted),
            plugin_name,
            [p.value for p in granted],
        )

    def unregister(self, plugin_name: str) -> None:
        """Remove all permission grants for a plugin."""
        self._grants.pop(plugin_name, None)

    def has_permission(self, plugin_name: str, permission: Permission) -> bool:
        """Return True if ``plugin_name`` has been granted ``permission``."""
        return permission in self._grants.get(plugin_name, set())

    def check(self, plugin_name: str, permission: Permission) -> None:
        """Assert that a plugin has the required permission."""
        if not self.has_permission(plugin_name, permission):
            logger.error(
                "PERMISSION VIOLATION: plugin '%s' tried to access '%s' "
                "without declaring it in the manifest.",
                plugin_name,
                permission.value,
            )
            raise PermissionDeniedError(plugin_name, permission)

    def list_grants(self, plugin_name: str) -> list[str]:
        """Return the list of permission values granted to a plugin."""
        return sorted(p.value for p in self._grants.get(plugin_name, set()))


_registry = PermissionRegistry()


def get_permission_registry() -> PermissionRegistry:
    """Return the global PermissionRegistry singleton."""
    return _registry


def check_permission(plugin_name: str, permission: Permission) -> None:
    """Convenience wrapper: check a permission in the global registry."""
    _registry.check(plugin_name, permission)
