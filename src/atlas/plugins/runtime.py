"""Plugin runtime orchestrating Manifest v2 apps, AI tool sync, consent, and sandboxing."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from atlas.ai.tools.base import BaseTool, ToolParameter, ToolPermissionLevel, ToolRegistry, ToolResult
from atlas.plugins.audit import PluginAuditLogger
from atlas.plugins.confirmation import ConfirmationBroker
from atlas.plugins.consent import PluginConsentManager
from atlas.plugins.core import PluginInfo, PluginManager
from atlas.plugins.manifest import PluginToolSpec
from atlas.plugins.permissions import PermissionDeniedError, describe_permission, is_dangerous_permission
from atlas.plugins.sandbox import PluginProcessManager

logger = logging.getLogger(__name__)

_LEVEL_MAP: dict[str, ToolPermissionLevel] = {
    "read_only": ToolPermissionLevel.READ_ONLY,
    "confirmation": ToolPermissionLevel.CONFIRMATION_REQUIRED,
    "admin": ToolPermissionLevel.ADMIN,
}


class PluginAITool(BaseTool):
    """Dynamic AI tool wrapper bridging :class:`ToolRegistry` to a sandboxed plugin process."""

    def __init__(
        self,
        *,
        plugin_name: str,
        spec: PluginToolSpec,
        runtime: PluginRuntime,
        registered_name: str | None = None,
    ) -> None:
        self._plugin_name = plugin_name
        self._spec = spec
        self._runtime = runtime
        self.name = registered_name or spec.name
        self.description = spec.description or f"Plugin tool from '{plugin_name}'"
        self.trigger_phrases = list(spec.trigger_phrases)
        self.permission_level = _LEVEL_MAP.get(spec.permission_level, ToolPermissionLevel.READ_ONLY)
        if spec.requires_confirmation and self.permission_level == ToolPermissionLevel.READ_ONLY:
            self.permission_level = ToolPermissionLevel.CONFIRMATION_REQUIRED
        self.parameters = [
            ToolParameter(
                name=p.name,
                param_type=p.type,
                description=p.description,
                required=p.required,
                default=p.default,
            )
            for p in spec.parameters
        ]

    async def execute(self, **kwargs: Any) -> ToolResult:
        try:
            data = await self._runtime.invoke_tool(self._plugin_name, self._spec.handler, kwargs)
            return ToolResult(success=True, data=data)
        except Exception as exc:
            return ToolResult(success=False, data=None, error=str(exc))


class PluginRuntime:
    """High-level runtime managing Manifest v2 plugins, apps, consent, audit, and AI tools."""

    def __init__(
        self,
        *,
        plugins_dir: str | Path = "./plugins",
        data_dir: str | Path = "./data",
        helper_endpoint: str = "",
        use_systemd: bool = False,
    ) -> None:
        self.plugins_dir = Path(plugins_dir)
        self.data_dir = Path(data_dir)
        self.manager = PluginManager(plugins_dir=self.plugins_dir)
        self.audit = PluginAuditLogger(self.data_dir)
        self.consent = PluginConsentManager(self.data_dir, audit=self.audit)
        self.confirmations = ConfirmationBroker(self.data_dir, audit=self.audit)
        self.processes = PluginProcessManager(
            data_dir=self.data_dir,
            helper_endpoint=helper_endpoint,
            use_systemd=use_systemd,
            audit=self.audit,
        )
        self._active_ui_app: str | None = None

    def discover(self) -> dict[str, PluginInfo]:
        return self.manager.discover()

    def _app_record(self, info: PluginInfo) -> dict[str, Any]:
        m = info.manifest
        needs_consent = self.consent.needs_consent(m)
        perm_details = [describe_permission(p) for p in m.permissions]
        dangerous = [p["name"] for p in perm_details if p["dangerous"]]
        ui = m.ui
        qml_url = ""
        icon_val = "\u25A3"
        display_name = m.name
        fullscreen = True
        if ui is not None:
            display_name = ui.name or m.name
            qml_entry = (info.path / ui.qml_entry).resolve()
            if qml_entry.exists() and qml_entry.is_relative_to(info.path.resolve()):
                qml_url = qml_entry.as_uri()
            if "/" in ui.icon or "\\" in ui.icon or ui.icon.endswith((".png", ".svg", ".jpg", ".webp")):
                icon_path = (info.path / ui.icon).resolve()
                if icon_path.exists() and icon_path.is_relative_to(info.path.resolve()):
                    icon_val = icon_path.as_uri()
                else:
                    icon_val = "\u25A3"
            else:
                icon_val = ui.icon
            fullscreen = ui.fullscreen

        proc = self.processes.get_process(m.name)
        return {
            "id": m.name,
            "name": display_name,
            "plugin_name": m.name,
            "version": m.version,
            "manifest_version": m.manifest_version,
            "description": m.description,
            "enabled": info.enabled,
            "running": self.processes.is_running(m.name),
            "pid": proc.pid if proc and proc.is_running else None,
            "consented": not needs_consent,
            "needs_consent": needs_consent,
            "permissions": list(m.permissions),
            "permission_details": perm_details,
            "dangerous_permissions": dangerous,
            "has_ui": ui is not None,
            "icon": icon_val,
            "qml_entry": ui.qml_entry if ui else "",
            "qml_url": qml_url,
            "fullscreen": fullscreen,
            "ai_tools": [t.to_dict() for t in m.ai_tools],
            "api_routes": [r.to_dict() for r in m.api_routes],
            "services": [s.to_dict() for s in m.services],
            "active_in_kiosk": self._active_ui_app == m.name,
            "error": info.error,
        }

    async def list_apps(self) -> list[dict[str, Any]]:
        """Return installed plugins as app descriptors for ``/v1/apps`` and Kiosk UI."""
        plugins = self.discover()
        return [self._app_record(p) for p in plugins.values()]

    async def get_app(self, app_id: str) -> dict[str, Any] | None:
        plugins = self.discover()
        info = plugins.get(app_id)
        return self._app_record(info) if info else None

    async def launch(self, app_id: str, *, auto_enable: bool = False) -> dict[str, Any]:
        """Consent-check and start a plugin's isolated worker process."""
        plugins = self.discover()
        info = plugins.get(app_id)
        if info is None:
            raise ValueError(f"App '{app_id}' not found")

        if not info.enabled:
            if auto_enable:
                self.manager.enable(app_id)
                info.enabled = True
            else:
                raise PermissionDeniedError(app_id, "plugin.disabled", f"Plugin '{app_id}' is disabled")

        if self.consent.needs_consent(info.manifest):
            self.consent.request_consent(info.manifest, requested_by="launcher")
            raise PermissionDeniedError(
                app_id,
                info.manifest.permissions[0],
                f"Plugin '{app_id}' requires user permission consent before launching",
            )

        await self.processes.start_plugin(info.manifest, info.path)
        self._active_ui_app = app_id
        return self._app_record(info)

    async def stop(self, app_id: str) -> dict[str, Any]:
        """Stop the sandboxed plugin process for ``app_id``."""
        plugins = self.discover()
        info = plugins.get(app_id)
        if info is None:
            raise ValueError(f"App '{app_id}' not found")
        await self.processes.stop_plugin(app_id)
        if self._active_ui_app == app_id:
            self._active_ui_app = None
        return self._app_record(info)

    def _require_runnable(self, plugin_name: str) -> PluginInfo:
        plugins = self.discover()
        info = plugins.get(plugin_name)
        if info is None:
            raise ValueError(f"Plugin '{plugin_name}' not found")
        if not info.enabled:
            raise PermissionDeniedError(plugin_name, "plugin.disabled", f"Plugin '{plugin_name}' is not enabled")
        if self.consent.needs_consent(info.manifest):
            self.consent.request_consent(info.manifest, requested_by="runtime")
            raise PermissionDeniedError(
                plugin_name,
                info.manifest.permissions[0],
                f"Plugin '{plugin_name}' awaits user permission consent",
            )
        return info

    async def invoke_tool(
        self,
        plugin_name: str,
        handler: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:
        """Execute a plugin-declared AI tool inside its sandboxed worker process."""
        info = self._require_runnable(plugin_name)
        try:
            res = await self.processes.invoke_tool(
                info.manifest,
                info.path,
                handler=handler,
                arguments=dict(arguments or {}),
            )
        except Exception as exc:
            self.audit.record(
                event="tool.error",
                plugin=plugin_name,
                action=handler,
                outcome="error",
                actor="ai",
                details={"error": str(exc), "arguments": dict(arguments or {})},
            )
            raise
        self.audit.record(
            event="tool.executed",
            plugin=plugin_name,
            action=handler,
            outcome="executed",
            actor="ai",
            permissions=info.manifest.permissions,
            details={"arguments": dict(arguments or {})},
        )
        return res

    async def invoke_route(
        self,
        plugin_name: str,
        method: str,
        subpath: str,
        payload: dict[str, Any] | None = None,
        *,
        is_admin: bool = False,
    ) -> Any:
        """Dispatch a plugin-declared API route to its sandboxed process."""
        info = self._require_runnable(plugin_name)
        norm_path = subpath if subpath.startswith("/") else f"/{subpath}"
        norm_method = method.upper()
        matched = None
        for route in info.manifest.api_routes:
            if route.method == norm_method and route.path == norm_path:
                matched = route
                break
        if matched is None:
            raise LookupError(f"No route {norm_method} {norm_path} declared by plugin '{plugin_name}'")
        if matched.auth == "admin" and not is_admin:
            raise PermissionDeniedError(
                plugin_name,
                "system.admin",
                f"Route {norm_method} {norm_path} requires admin role",
            )
        return await self.processes.handle_route(
            info.manifest,
            info.path,
            method=norm_method,
            path=norm_path,
            handler=matched.handler,
            payload=dict(payload or {}),
        )

    def sync_ai_tools(
        self,
        registry: ToolRegistry,
        *,
        require_consent: bool = False,
    ) -> list[str]:
        """Auto-register AI tools from all enabled plugins into ``registry``."""
        plugins = self.discover()

        # Remove previously registered plugin tools so disabled plugins disappear immediately.
        for existing in list(registry.list_tools()):
            if isinstance(existing, PluginAITool):
                registry.unregister(existing.name)

        registered: list[str] = []
        for plugin in plugins.values():
            if not plugin.enabled:
                continue
            if require_consent and self.consent.needs_consent(plugin.manifest):
                continue
            for spec in plugin.manifest.ai_tools:
                tool_name = spec.name
                if registry.get(tool_name) is not None:
                    tool_name = f"{plugin.manifest.name}.{spec.name}"
                tool = PluginAITool(
                    plugin_name=plugin.manifest.name,
                    spec=spec,
                    runtime=self,
                    registered_name=tool_name,
                )
                # Elevate to ADMIN when plugin declares dangerous host permissions
                if any(is_dangerous_permission(p) for p in plugin.manifest.permissions):
                    tool.permission_level = ToolPermissionLevel.ADMIN
                registry.register(tool)
                registered.append(tool_name)

        if registered:
            logger.info("Auto-registered %d plugin AI tool(s): %s", len(registered), registered)
        return registered

    def approve_consent(
        self,
        plugin_name: str,
        *,
        actor: str = "kiosk",
        confirm_dangerous: bool = False,
    ) -> dict[str, Any]:
        plugins = self.discover()
        info = plugins.get(plugin_name)
        if info is None:
            raise ValueError(f"Plugin '{plugin_name}' not found")
        return self.consent.approve_consent(
            info.manifest,
            actor=actor,
            confirm_dangerous=confirm_dangerous,
        )

    def deny_consent(self, plugin_name: str, *, actor: str = "kiosk", reason: str = "Denied") -> None:
        self.consent.deny_consent(plugin_name, actor=actor, reason=reason)
        self.manager.disable(plugin_name)
