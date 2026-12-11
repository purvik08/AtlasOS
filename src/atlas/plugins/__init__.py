"""Atlas OS plugins module."""

from atlas.plugins.audit import AuditEntry, PluginAuditLogger
from atlas.plugins.confirmation import ConfirmationBroker, ConfirmationRequest
from atlas.plugins.consent import PluginConsentManager
from atlas.plugins.core import PluginInfo, PluginManager
from atlas.plugins.manifest import (
    PluginManifest,
    PluginRouteSpec,
    PluginServiceSpec,
    PluginToolParamSpec,
    PluginToolSpec,
    PluginUISpec,
)
from atlas.plugins.permissions import (
    DANGEROUS_PERMISSIONS,
    HIGH_RISK_PERMISSIONS,
    Permission,
    PermissionDeniedError,
    PermissionRegistry,
    describe_permission,
    is_dangerous_permission,
)
from atlas.plugins.runtime import PluginAITool, PluginRuntime
from atlas.plugins.sandbox import PluginProcessManager, SandboxedPluginProcess

__all__ = [
    "AuditEntry",
    "ConfirmationBroker",
    "ConfirmationRequest",
    "DANGEROUS_PERMISSIONS",
    "HIGH_RISK_PERMISSIONS",
    "Permission",
    "PermissionDeniedError",
    "PermissionRegistry",
    "PluginAITool",
    "PluginAuditLogger",
    "PluginConsentManager",
    "PluginInfo",
    "PluginManager",
    "PluginManifest",
    "PluginProcessManager",
    "PluginRouteSpec",
    "PluginRuntime",
    "PluginServiceSpec",
    "PluginToolParamSpec",
    "PluginToolSpec",
    "PluginUISpec",
    "SandboxedPluginProcess",
    "describe_permission",
    "is_dangerous_permission",
]
