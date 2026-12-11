"""Explicit user consent tracking for plugin permissions (kiosk + API)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from atlas.plugins.audit import PluginAuditLogger
from atlas.plugins.manifest import PluginManifest
from atlas.plugins.permissions import (
    DANGEROUS_PERMISSIONS,
    Permission,
    PermissionDeniedError,
    describe_permission,
    is_dangerous_permission,
)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class PluginConsentManager:
    """Manages explicit user consent for plugin permission lists."""

    def __init__(
        self,
        data_dir: str | Path = "./data",
        audit: PluginAuditLogger | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "plugin_consents.json"
        self.audit = audit or PluginAuditLogger(self.data_dir)
        self._lock = threading.Lock()
        self._state: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {"grants": {}, "pending": {}}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "grants": dict(data.get("grants", {})),
                    "pending": dict(data.get("pending", {})),
                }
        except Exception:
            pass
        return {"grants": {}, "pending": {}}

    def _reload_locked(self) -> None:
        self._state = self._load()

    def _save_locked(self) -> None:
        _atomic_write_json(self.state_path, self._state)

    def needs_consent(self, manifest: PluginManifest) -> bool:
        """Return True when the plugin declares permissions not yet consented."""
        if not manifest.permissions:
            return False
        with self._lock:
            self._reload_locked()
            grant = self._state["grants"].get(manifest.name)
            if not grant:
                return True
            if grant.get("fingerprint") != manifest.permission_fingerprint():
                return True
            granted = set(grant.get("permissions", []))
            if not set(manifest.permissions).issubset(granted):
                return True
            if any(is_dangerous_permission(p) for p in manifest.permissions):
                if not grant.get("dangerous_confirmed", False):
                    return True
            return False

    def is_consented(self, manifest: PluginManifest) -> bool:
        """Return True if the plugin is cleared to run with its declared permissions."""
        return not self.needs_consent(manifest)

    def request_consent(
        self,
        manifest: PluginManifest,
        *,
        requested_by: str = "system",
    ) -> dict[str, Any]:
        """Queue a consent prompt for the kiosk UI / admin API."""
        details = [describe_permission(p) for p in manifest.permissions]
        dangerous = [d["name"] for d in details if d["dangerous"]]
        req = {
            "plugin": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "fingerprint": manifest.permission_fingerprint(),
            "permissions": list(manifest.permissions),
            "permission_details": details,
            "dangerous_permissions": dangerous,
            "has_shell": Permission.SHELL.value in manifest.permissions,
            "requested_at": time.time(),
            "requested_by": requested_by,
        }
        with self._lock:
            self._reload_locked()
            self._state["pending"][manifest.name] = req
            self._save_locked()
        self.audit.record(
            event="consent.requested",
            plugin=manifest.name,
            action="request_consent",
            outcome="requested",
            actor=requested_by,
            risk_level="dangerous" if dangerous else ("medium" if manifest.permissions else "low"),
            permissions=manifest.permissions,
            details={"dangerous_permissions": dangerous},
        )
        return req

    def list_pending(self) -> list[dict[str, Any]]:
        """Return all pending permission consent requests."""
        with self._lock:
            self._reload_locked()
            return list(self._state["pending"].values())

    def get_grant(self, plugin_name: str) -> dict[str, Any] | None:
        with self._lock:
            self._reload_locked()
            return self._state["grants"].get(plugin_name)

    def approve_consent(
        self,
        manifest: PluginManifest,
        *,
        actor: str = "kiosk",
        confirm_dangerous: bool = False,
    ) -> dict[str, Any]:
        """Grant explicit user consent for a plugin's manifest permissions."""
        has_dangerous = any(is_dangerous_permission(p) for p in manifest.permissions)
        if has_dangerous and not confirm_dangerous:
            dangerous_names = [
                p for p in manifest.permissions if is_dangerous_permission(p)
            ]
            self.audit.record(
                event="consent.denied",
                plugin=manifest.name,
                action="approve_consent",
                outcome="denied",
                actor=actor,
                risk_level="dangerous",
                permissions=dangerous_names,
                details={"reason": "explicit confirmation required for dangerous permissions"},
            )
            raise PermissionDeniedError(
                manifest.name,
                dangerous_names[0],
                f"Dangerous permissions {dangerous_names} require explicit confirmation (confirm_dangerous=True)",
            )

        grant = {
            "plugin": manifest.name,
            "version": manifest.version,
            "fingerprint": manifest.permission_fingerprint(),
            "permissions": list(manifest.permissions),
            "dangerous_confirmed": has_dangerous and confirm_dangerous,
            "granted_at": time.time(),
            "granted_by": actor,
        }
        with self._lock:
            self._reload_locked()
            self._state["grants"][manifest.name] = grant
            self._state["pending"].pop(manifest.name, None)
            self._save_locked()

        self.audit.record(
            event="consent.granted",
            plugin=manifest.name,
            action="approve_consent",
            outcome="granted",
            actor=actor,
            risk_level="dangerous" if has_dangerous else "medium",
            permissions=manifest.permissions,
            details={"dangerous_confirmed": grant["dangerous_confirmed"]},
        )
        return grant

    def deny_consent(
        self,
        plugin_name: str,
        *,
        actor: str = "kiosk",
        reason: str = "Denied by user",
    ) -> None:
        """Deny consent and revoke any active permission grant for ``plugin_name``."""
        with self._lock:
            self._reload_locked()
            pending = self._state["pending"].pop(plugin_name, None)
            self._state["grants"].pop(plugin_name, None)
            self._save_locked()

        self.audit.record(
            event="consent.denied",
            plugin=plugin_name,
            action="deny_consent",
            outcome="denied",
            actor=actor,
            risk_level="high" if pending and pending.get("dangerous_permissions") else "medium",
            permissions=list(pending.get("permissions", [])) if pending else [],
            details={"reason": reason},
        )

    def revoke(self, plugin_name: str, *, actor: str = "admin") -> None:
        """Revoke consented permissions for a plugin."""
        with self._lock:
            self._reload_locked()
            old = self._state["grants"].pop(plugin_name, None)
            self._state["pending"].pop(plugin_name, None)
            self._save_locked()
        if old is not None:
            self.audit.record(
                event="consent.revoked",
                plugin=plugin_name,
                action="revoke_consent",
                outcome="denied",
                actor=actor,
                permissions=list(old.get("permissions", [])),
            )
        # Verify dangerous constant referenced cleanly
        _ = DANGEROUS_PERMISSIONS
