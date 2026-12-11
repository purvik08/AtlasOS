"""Append-only structured audit log for plugin permissions and machine actions."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class AuditEntry:
    """Single security/lifecycle audit record."""

    timestamp: float
    event: str
    plugin: str
    action: str
    outcome: str  # allowed | denied | requested | granted | blocked | error | executed
    actor: str = "system"
    risk_level: str = "low"
    permissions: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PluginAuditLogger:
    """Thread-safe JSONL audit logger persisted in ``{data_dir}/plugin_audit.jsonl``."""

    def __init__(self, data_dir: str | Path = "./data") -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.data_dir / "plugin_audit.jsonl"
        self._lock = threading.Lock()

    def record(
        self,
        *,
        event: str,
        plugin: str,
        action: str,
        outcome: str,
        actor: str = "system",
        risk_level: str = "low",
        permissions: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEntry:
        """Append an immutable audit entry and return it."""
        entry = AuditEntry(
            timestamp=time.time(),
            event=event,
            plugin=plugin,
            action=action,
            outcome=outcome,
            actor=actor,
            risk_level=risk_level,
            permissions=list(permissions or []),
            details=dict(details or {}),
        )
        line = json.dumps(entry.to_dict(), sort_keys=True) + "\n"
        with self._lock:
            created = not self.log_path.exists()
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(line)
            if created and os.name == "posix":
                os.chmod(self.log_path, 0o600)
        return entry

    def read_recent(
        self,
        *,
        limit: int = 100,
        plugin: str | None = None,
        event: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read recent audit entries newest-first, optionally filtered."""
        if not self.log_path.exists():
            return []
        with self._lock:
            raw_lines = self.log_path.read_text(encoding="utf-8").splitlines()
        items: list[dict[str, Any]] = []
        for raw in reversed(raw_lines):
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if plugin and rec.get("plugin") != plugin:
                continue
            if event and rec.get("event") != event:
                continue
            items.append(rec)
            if len(items) >= max(1, limit):
                break
        return items
