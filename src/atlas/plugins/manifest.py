"""Manifest v1 & v2 schema and YAML loader for Atlas OS plugins."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_PLUGIN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,64}$")
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


def validate_plugin_name(name: str) -> str:
    """Validate safe plugin identifier."""
    if not _PLUGIN_NAME_RE.match(name):
        raise ValueError(
            f"Invalid plugin name {name!r}: must match ^[a-z0-9][a-z0-9_-]{{0,40}}$"
        )
    return name


def _validate_relative_path(raw_path: str, label: str) -> str:
    """Ensure manifest-declared UI or asset paths stay relative without traversal."""
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be empty")
    p = Path(cleaned)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Unsafe {label} path {raw_path!r}: traversal is not allowed")
    return cleaned


@dataclass
class PluginToolParamSpec:
    """Parameter declaration inside Manifest v2 ``ai_tools``."""

    name: str
    type: str = "string"
    description: str = ""
    required: bool = True
    default: Any = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginToolParamSpec:
        return cls(
            name=str(data["name"]),
            type=str(data.get("type", data.get("param_type", "string"))),
            description=str(data.get("description", "")),
            required=bool(data.get("required", True)),
            default=data.get("default"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "description": self.description,
            "required": self.required,
            "default": self.default,
        }


@dataclass
class PluginToolSpec:
    """AI tool declaration inside Manifest v2 ``ai_tools``."""

    name: str
    description: str = ""
    handler: str = ""
    permission_level: str = "read_only"  # read_only | confirmation | admin
    requires_confirmation: bool = False
    parameters: list[PluginToolParamSpec] = field(default_factory=list)
    trigger_phrases: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not _TOOL_NAME_RE.match(self.name):
            raise ValueError(f"Invalid plugin tool name {self.name!r}")
        if not self.handler:
            self.handler = self.name
        if self.permission_level not in ("read_only", "confirmation", "admin"):
            raise ValueError(
                f"Invalid permission_level {self.permission_level!r} on tool {self.name!r}"
            )
        if self.permission_level in ("confirmation", "admin"):
            self.requires_confirmation = True

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginToolSpec:
        raw_params = data.get("parameters") or []
        params = [
            p if isinstance(p, PluginToolParamSpec) else PluginToolParamSpec.from_dict(p)
            for p in raw_params
        ]
        return cls(
            name=str(data["name"]),
            description=str(data.get("description", "")),
            handler=str(data.get("handler", data["name"])),
            permission_level=str(data.get("permission_level", "read_only")),
            requires_confirmation=bool(data.get("requires_confirmation", False)),
            parameters=params,
            trigger_phrases=[str(t) for t in (data.get("trigger_phrases") or [])],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "handler": self.handler,
            "permission_level": self.permission_level,
            "requires_confirmation": self.requires_confirmation,
            "parameters": [p.to_dict() for p in self.parameters],
            "trigger_phrases": list(self.trigger_phrases),
        }


@dataclass
class PluginRouteSpec:
    """API route declaration inside Manifest v2 ``api_routes``."""

    path: str
    method: str = "GET"
    handler: str = ""
    description: str = ""
    auth: str = "user"  # user | admin

    def __post_init__(self) -> None:
        self.method = self.method.upper().strip()
        if self.method not in _HTTP_METHODS:
            raise ValueError(f"Unsupported HTTP method {self.method!r} in api_routes")
        if not self.path.startswith("/") or ".." in self.path:
            raise ValueError(f"Invalid api_routes path {self.path!r}")
        if self.auth not in ("user", "admin"):
            raise ValueError(f"Invalid route auth {self.auth!r}; expected 'user' or 'admin'")
        if not self.handler:
            self.handler = f"{self.method.lower()}:{self.path}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginRouteSpec:
        return cls(
            path=str(data["path"]),
            method=str(data.get("method", "GET")),
            handler=str(data.get("handler", "")),
            description=str(data.get("description", "")),
            auth=str(data.get("auth", "user")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "method": self.method,
            "handler": self.handler,
            "description": self.description,
            "auth": self.auth,
        }


@dataclass
class PluginUISpec:
    """Kiosk UI app declaration inside Manifest v2 ``ui``."""

    name: str
    qml_entry: str
    icon: str = "\u25A3"  # Default geometric icon glyph; can also be relative image file path
    fullscreen: bool = True
    category: str = "app"

    def __post_init__(self) -> None:
        self.qml_entry = _validate_relative_path(self.qml_entry, "ui.qml_entry")
        if "/" in self.icon or "\\" in self.icon or self.icon.endswith((".png", ".svg", ".jpg", ".webp")):
            self.icon = _validate_relative_path(self.icon, "ui.icon")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginUISpec:
        return cls(
            name=str(data["name"]),
            qml_entry=str(data["qml_entry"]),
            icon=str(data.get("icon", "\u25A3")),
            fullscreen=bool(data.get("fullscreen", True)),
            category=str(data.get("category", "app")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "icon": self.icon,
            "qml_entry": self.qml_entry,
            "fullscreen": self.fullscreen,
            "category": self.category,
        }


@dataclass
class PluginServiceSpec:
    """Background service declaration inside Manifest v2 ``services``."""

    name: str
    entry: str
    auto_start: bool = True
    restart_policy: str = "on-failure"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginServiceSpec:
        return cls(
            name=str(data["name"]),
            entry=str(data.get("entry", data["name"])),
            auto_start=bool(data.get("auto_start", True)),
            restart_policy=str(data.get("restart_policy", "on-failure")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "entry": self.entry,
            "auto_start": self.auto_start,
            "restart_policy": self.restart_policy,
        }


@dataclass
class PluginManifest:
    """Plugin manifest (``atlas-plugin.yaml``), supporting v1 and v2 schemas."""

    name: str
    version: str
    manifest_version: int = 1
    description: str = ""
    author: str = ""
    license: str = "MIT"
    homepage: str = ""
    repository: str = ""
    entry_point: str = "main:Plugin"
    dependencies: list[str] = field(default_factory=list)
    atlas_version: str = ">=0.1.0"
    permissions: list[str] = field(default_factory=list)
    config_schema: dict[str, Any] = field(default_factory=dict)
    trusted: bool = False
    # Manifest v2 fields
    ai_tools: list[PluginToolSpec] = field(default_factory=list)
    api_routes: list[PluginRouteSpec] = field(default_factory=list)
    ui: PluginUISpec | None = None
    services: list[PluginServiceSpec] = field(default_factory=list)

    def __post_init__(self) -> None:
        validate_plugin_name(self.name)
        if self.manifest_version not in (1, 2):
            raise ValueError(f"Unsupported manifest_version={self.manifest_version}; expected 1 or 2")
        self.permissions = [str(p) for p in self.permissions]
        self.ai_tools = [
            t if isinstance(t, PluginToolSpec) else PluginToolSpec.from_dict(t)
            for t in self.ai_tools
        ]
        self.api_routes = [
            r if isinstance(r, PluginRouteSpec) else PluginRouteSpec.from_dict(r)
            for r in self.api_routes
        ]
        if isinstance(self.ui, dict):
            self.ui = PluginUISpec.from_dict(self.ui)
        self.services = [
            s if isinstance(s, PluginServiceSpec) else PluginServiceSpec.from_dict(s)
            for s in self.services
        ]
        if any((self.ai_tools, self.api_routes, self.ui, self.services)) and self.manifest_version < 2:
            self.manifest_version = 2

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginManifest:
        """Build and validate a PluginManifest from a parsed YAML dictionary."""
        if not isinstance(data, dict):
            raise ValueError("Plugin manifest must be a YAML mapping")
        known_keys = {
            "manifest_version",
            "name",
            "version",
            "description",
            "author",
            "license",
            "homepage",
            "repository",
            "entry_point",
            "dependencies",
            "atlas_version",
            "permissions",
            "config_schema",
            "trusted",
            "ai_tools",
            "api_routes",
            "ui",
            "services",
        }
        filtered = {k: v for k, v in data.items() if k in known_keys and v is not None}
        return cls(**filtered)

    @classmethod
    def from_yaml(cls, path: Path) -> PluginManifest:
        """Load manifest from YAML file."""
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return cls.from_dict(data)

    def permission_fingerprint(self) -> str:
        """Stable SHA-256 fingerprint of ``(name, sorted permissions)`` for consent tracking."""
        payload = json.dumps(
            {"name": self.name, "permissions": sorted(set(self.permissions))},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "manifest_version": self.manifest_version,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "license": self.license,
            "homepage": self.homepage,
            "repository": self.repository,
            "entry_point": self.entry_point,
            "dependencies": list(self.dependencies),
            "atlas_version": self.atlas_version,
            "permissions": list(self.permissions),
            "config_schema": dict(self.config_schema),
            "trusted": self.trusted,
        }
        if self.manifest_version >= 2 or self.ai_tools or self.api_routes or self.ui or self.services:
            out["ai_tools"] = [t.to_dict() for t in self.ai_tools]
            out["api_routes"] = [r.to_dict() for r in self.api_routes]
            out["ui"] = self.ui.to_dict() if self.ui else None
            out["services"] = [s.to_dict() for s in self.services]
        return out
