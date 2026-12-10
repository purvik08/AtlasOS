"""Atlas OS plugins module."""

from atlas.plugins.core import PluginInfo, PluginManager, PluginManifest
from atlas.plugins.permissions import Permission, PermissionDeniedError, PermissionRegistry

__all__ = [
    "Permission",
    "PermissionDeniedError",
    "PermissionRegistry",
    "PluginInfo",
    "PluginManager",
    "PluginManifest",
]
