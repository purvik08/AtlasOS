"""On-screen confirmation broker for AI-triggered high-risk actions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from atlas.plugins.audit import PluginAuditLogger


def _arguments_digest(tool_name: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps({"tool": tool_name, "args": arguments}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


@dataclass
class ConfirmationRequest:
    """A pending or decided high-risk AI action requiring on-screen approval."""

    confirmation_id: str
    tool_name: str
    plugin_name: str
    description: str
    arguments: dict[str, Any] = field(default_factory=dict)
    digest: str = ""
    risk_level: str = "high"  # confirmation | admin | dangerous
    status: str = "pending"   # pending | approved | denied | consumed | expired
    actor: str = "ai"
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    decided_at: float | None = None
    decided_by: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConfirmationBroker:
    """Shared file + async-event broker bridging AI execution and Kiosk on-screen prompts."""

    def __init__(
        self,
        data_dir: str | Path = "./data",
        audit: PluginAuditLogger | None = None,
        ttl_seconds: float = 120.0,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "confirmations.json"
        self.audit = audit or PluginAuditLogger(self.data_dir)
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._waiters: dict[str, asyncio.Event] = {}
        self._ensure_file()

    def _ensure_file(self) -> None:
        with self._lock:
            if not self.state_path.exists():
                _atomic_write_json(self.state_path, {"requests": {}})

    def _load_locked(self) -> dict[str, dict[str, Any]]:
        if not self.state_path.exists():
            return {}
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            reqs = raw.get("requests", {})
            return dict(reqs) if isinstance(reqs, dict) else {}
        except Exception:
            return {}

    def _save_locked(self, requests_map: dict[str, dict[str, Any]]) -> None:
        now = time.time()
        # Expire stale pending requests automatically
        for rec in requests_map.values():
            if rec.get("status") == "pending" and rec.get("expires_at", 0.0) and now > rec["expires_at"]:
                rec["status"] = "expired"
        # Prune older historical items beyond 200 entries
        if len(requests_map) > 200:
            ordered = sorted(requests_map.items(), key=lambda kv: kv[1].get("created_at", 0.0))
            requests_map = dict(ordered[-200:])
        _atomic_write_json(self.state_path, {"requests": requests_map})

    def create_request(
        self,
        *,
        tool_name: str,
        plugin_name: str = "core",
        description: str = "",
        arguments: dict[str, Any] | None = None,
        risk_level: str = "high",
        actor: str = "ai",
    ) -> ConfirmationRequest:
        args = dict(arguments or {})
        now = time.time()
        req = ConfirmationRequest(
            confirmation_id=secrets.token_urlsafe(12),
            tool_name=tool_name,
            plugin_name=plugin_name,
            description=description or f"Execute high-risk action '{tool_name}'",
            arguments=args,
            digest=_arguments_digest(tool_name, args),
            risk_level=risk_level,
            status="pending",
            actor=actor,
            created_at=now,
            expires_at=now + self.ttl_seconds,
        )
        with self._lock:
            reqs = self._load_locked()
            reqs[req.confirmation_id] = req.to_dict()
            self._save_locked(reqs)
            self._waiters[req.confirmation_id] = asyncio.Event()

        self.audit.record(
            event="tool.confirmation_required",
            plugin=plugin_name,
            action=tool_name,
            outcome="requested",
            actor=actor,
            risk_level=risk_level,
            details={"confirmation_id": req.confirmation_id, "arguments": args},
        )
        return req

    def get(self, confirmation_id: str) -> ConfirmationRequest | None:
        with self._lock:
            reqs = self._load_locked()
            self._save_locked(reqs)
            raw = reqs.get(confirmation_id)
            return ConfirmationRequest(**raw) if raw else None

    def list_pending(self) -> list[ConfirmationRequest]:
        with self._lock:
            reqs = self._load_locked()
            self._save_locked(reqs)
            return [
                ConfirmationRequest(**r)
                for r in reqs.values()
                if r.get("status") == "pending"
            ]

    def approve(self, confirmation_id: str, *, actor: str = "kiosk") -> ConfirmationRequest:
        with self._lock:
            reqs = self._load_locked()
            self._save_locked(reqs)
            raw = reqs.get(confirmation_id)
            if not raw:
                raise KeyError(f"Confirmation '{confirmation_id}' not found")
            if raw["status"] not in ("pending", "approved"):
                raise ValueError(f"Confirmation '{confirmation_id}' is {raw['status']}")
            raw["status"] = "approved"
            raw["decided_at"] = time.time()
            raw["decided_by"] = actor
            reqs[confirmation_id] = raw
            self._save_locked(reqs)
            waiter = self._waiters.get(confirmation_id)
            if waiter is not None:
                waiter.set()
            req = ConfirmationRequest(**raw)

        self.audit.record(
            event="tool.confirmed",
            plugin=req.plugin_name,
            action=req.tool_name,
            outcome="granted",
            actor=actor,
            risk_level=req.risk_level,
            details={"confirmation_id": confirmation_id},
        )
        return req

    def deny(
        self,
        confirmation_id: str,
        *,
        actor: str = "kiosk",
        reason: str = "Denied on screen",
    ) -> ConfirmationRequest:
        with self._lock:
            reqs = self._load_locked()
            raw = reqs.get(confirmation_id)
            if not raw:
                raise KeyError(f"Confirmation '{confirmation_id}' not found")
            raw["status"] = "denied"
            raw["decided_at"] = time.time()
            raw["decided_by"] = actor
            raw["reason"] = reason
            reqs[confirmation_id] = raw
            self._save_locked(reqs)
            waiter = self._waiters.get(confirmation_id)
            if waiter is not None:
                waiter.set()
            req = ConfirmationRequest(**raw)

        self.audit.record(
            event="tool.denied",
            plugin=req.plugin_name,
            action=req.tool_name,
            outcome="denied",
            actor=actor,
            risk_level=req.risk_level,
            details={"confirmation_id": confirmation_id, "reason": reason},
        )
        return req

    def consume_approved(
        self,
        confirmation_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> bool:
        """Verify and consume an approved single-use confirmation token."""
        if not confirmation_id:
            return False
        args = dict(arguments or {})
        expected_digest = _arguments_digest(tool_name, args)
        with self._lock:
            reqs = self._load_locked()
            self._save_locked(reqs)
            raw = reqs.get(confirmation_id)
            if not raw:
                return False
            if raw.get("status") != "approved":
                return False
            if raw.get("tool_name") != tool_name:
                return False
            if raw.get("digest") and raw["digest"] != expected_digest:
                return False
            raw["status"] = "consumed"
            reqs[confirmation_id] = raw
            self._save_locked(reqs)
            return True

    async def wait_for_decision(
        self,
        confirmation_id: str,
        *,
        wait_seconds: float = 30.0,
    ) -> ConfirmationRequest | None:
        """Wait for kiosk UI or API approval/denial (supports cross-process polling)."""
        deadline = time.monotonic() + max(0.05, wait_seconds)
        while time.monotonic() < deadline:
            req = self.get(confirmation_id)
            if req is None or req.status != "pending":
                return req
            remaining = max(0.0, deadline - time.monotonic())
            waiter = self._waiters.get(confirmation_id)
            if waiter is not None:
                try:
                    await asyncio.wait_for(waiter.wait(), timeout=min(0.25, remaining))
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(min(0.25, remaining))
        return self.get(confirmation_id)
