"""Out-of-process systemd / OS subprocess sandbox for Atlas OS plugins."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

from atlas.plugins.audit import PluginAuditLogger
from atlas.plugins.manifest import PluginManifest
from atlas.plugins.permissions import Permission

logger = logging.getLogger(__name__)


def build_systemd_run_args(
    *,
    plugin_name: str,
    plugin_data_dir: Path,
    permissions: list[str],
    worker_cmd: list[str],
) -> list[str]:
    """Build ``systemd-run`` sandboxing properties for a plugin worker process."""
    addr_families = "AF_UNIX AF_INET AF_INET6" if Permission.NETWORK.value in permissions else "AF_UNIX"
    props = [
        "systemd-run",
        "--user",
        "--scope",
        f"--unit=atlas-plugin-{plugin_name}",
        f"--description=Atlas OS Sandboxed Plugin ({plugin_name})",
        "-p", "NoNewPrivileges=yes",
        "-p", "PrivateTmp=yes",
        "-p", "ProtectSystem=strict",
        "-p", "ProtectHome=read-only",
        "-p", f"ReadWritePaths={plugin_data_dir}",
        "-p", "CapabilityBoundingSet=",
        "-p", f"RestrictAddressFamilies={addr_families}",
        "-p", "MemoryMax=256M",
        "-p", "CPUQuota=50%",
    ]
    return [*props, *worker_cmd]


def generate_systemd_unit(
    *,
    plugin_name: str,
    plugin_dir: Path,
    plugin_data_dir: Path,
    manifest: PluginManifest,
    python_executable: str = "/home/atlas/AtlasOS/.venv/bin/python",
    helper_endpoint: str = "/run/atlas/helper.sock",
) -> str:
    """Render a hardened systemd unit file definition for long-lived plugin services."""
    addr_families = (
        "AF_UNIX AF_INET AF_INET6"
        if Permission.NETWORK.value in manifest.permissions
        else "AF_UNIX"
    )
    perms_json = json.dumps(manifest.permissions)
    return f"""[Unit]
Description=Atlas OS Sandboxed Plugin ({plugin_name})
After=atlas-api.service

[Service]
Type=simple
User=atlas
WorkingDirectory={plugin_dir}
ExecStart={python_executable} -m atlas.plugins.worker --plugin-name {plugin_name} --plugin-dir {plugin_dir} --entry-point {manifest.entry_point} --data-dir {plugin_data_dir} --permissions-json '{perms_json}' --helper-endpoint {helper_endpoint}
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={plugin_data_dir}
CapabilityBoundingSet=
RestrictAddressFamilies={addr_families}
MemoryMax=256M
CPUQuota=50%
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""


_SRC_ROOT = str(Path(__file__).resolve().parents[2])


def _minimal_env(pythonpath: str, plugin_data_dir: Path) -> dict[str, str]:
    """Construct a sanitized child environment without host API keys or tokens.

    Points HOME/USERPROFILE at the plugin's own data directory so ``Path.home()``
    succeeds cleanly while host ``~/.atlas/secrets`` stay unreachable.
    """
    sandbox_home = str(plugin_data_dir)
    env: dict[str, str] = {
        "PYTHONPATH": pythonpath,
        "PYTHONUNBUFFERED": "1",
        "HOME": sandbox_home,
        "USERPROFILE": sandbox_home,
    }
    for key in ("PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "USER", "XDG_RUNTIME_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


class SandboxedPluginProcess:
    """Manages one running isolated plugin subprocess and its stdio JSON-RPC pipe."""

    def __init__(
        self,
        *,
        manifest: PluginManifest,
        plugin_dir: Path,
        data_dir: Path,
        helper_endpoint: str = "",
        use_systemd: bool = False,
        audit: PluginAuditLogger | None = None,
    ) -> None:
        self.manifest = manifest
        self.plugin_dir = plugin_dir
        self.plugin_data_dir = Path(data_dir) / "plugin_data" / manifest.name
        self.helper_endpoint = helper_endpoint
        self.use_systemd = use_systemd
        self.audit = audit
        self._proc: asyncio.subprocess.Process | None = None
        self._rpc_lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    async def start(self) -> None:
        if self.is_running:
            return
        self.plugin_data_dir.mkdir(parents=True, exist_ok=True)
        worker_cmd = [
            sys.executable,
            "-m",
            "atlas.plugins.worker",
            "--plugin-name",
            self.manifest.name,
            "--plugin-dir",
            str(self.plugin_dir),
            "--entry-point",
            self.manifest.entry_point,
            "--data-dir",
            str(self.plugin_data_dir),
            "--permissions-json",
            json.dumps(self.manifest.permissions),
            "--helper-endpoint",
            self.helper_endpoint,
        ]
        cmd = worker_cmd
        if self.use_systemd and platform.system().lower() == "linux" and shutil.which("systemd-run"):
            cmd = build_systemd_run_args(
                plugin_name=self.manifest.name,
                plugin_data_dir=self.plugin_data_dir,
                permissions=self.manifest.permissions,
                worker_cmd=worker_cmd,
            )

        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_minimal_env(_SRC_ROOT, self.plugin_data_dir),
        )
        assert self._proc.stdout is not None
        try:
            ready_line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=10.0)
        except TimeoutError as exc:
            await self.stop()
            raise RuntimeError(f"Plugin '{self.manifest.name}' timed out starting worker") from exc
        if not ready_line:
            stderr_txt = ""
            if self._proc.stderr is not None:
                stderr_txt = (await self._proc.stderr.read()).decode("utf-8", errors="replace")
            await self.stop()
            raise RuntimeError(f"Plugin '{self.manifest.name}' exited before ready: {stderr_txt}")
        info = json.loads(ready_line.decode("utf-8"))
        if info.get("event") != "ready":
            await self.stop()
            raise RuntimeError(f"Unexpected worker startup output: {info}")
        if self.audit:
            self.audit.record(
                event="plugin.started",
                plugin=self.manifest.name,
                action="start_sandbox",
                outcome="allowed",
                permissions=self.manifest.permissions,
                details={"pid": self.pid, "systemd": cmd is not worker_cmd},
            )

    async def call(self, method: str, params: dict[str, Any] | None = None, *, wait_seconds: float = 20.0) -> Any:
        if not self.is_running:
            await self.start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        req_id = uuid.uuid4().hex[:10]
        payload = {"id": req_id, "method": method, "params": dict(params or {})}
        async with self._rpc_lock:
            self._proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            await self._proc.stdin.drain()
            raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=wait_seconds)
        if not raw:
            raise RuntimeError(f"Plugin worker '{self.manifest.name}' closed stdout unexpectedly")
        resp = json.loads(raw.decode("utf-8"))
        if not resp.get("ok"):
            raise RuntimeError(str(resp.get("error", "Unknown plugin worker error")))
        return resp.get("result")

    async def stop(self) -> None:
        if self._proc is None:
            return
        if self._proc.returncode is None:
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.write((json.dumps({"id": "stop", "method": "shutdown", "params": {}}) + "\n").encode("utf-8"))
                    await self._proc.stdin.drain()
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except Exception:
                self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=2.0)
                except Exception:
                    self._proc.kill()
                    await self._proc.wait()
        transport = getattr(self._proc, "_transport", None)
        if transport is not None:
            transport.close()
            await asyncio.sleep(0)
        if self.audit:
            self.audit.record(
                event="plugin.stopped",
                plugin=self.manifest.name,
                action="stop_sandbox",
                outcome="allowed",
            )
        self._proc = None


class PluginProcessManager:
    """Supervises sandboxed worker processes for enabled plugins."""

    def __init__(
        self,
        *,
        data_dir: str | Path = "./data",
        helper_endpoint: str = "",
        use_systemd: bool = False,
        audit: PluginAuditLogger | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.helper_endpoint = helper_endpoint
        self.use_systemd = use_systemd
        self.audit = audit or PluginAuditLogger(self.data_dir)
        self._processes: dict[str, SandboxedPluginProcess] = {}

    def get_process(self, plugin_name: str) -> SandboxedPluginProcess | None:
        return self._processes.get(plugin_name)

    def is_running(self, plugin_name: str) -> bool:
        proc = self._processes.get(plugin_name)
        return bool(proc and proc.is_running)

    async def start_plugin(self, manifest: PluginManifest, plugin_dir: Path) -> SandboxedPluginProcess:
        existing = self._processes.get(manifest.name)
        if existing and existing.is_running:
            return existing
        proc = SandboxedPluginProcess(
            manifest=manifest,
            plugin_dir=plugin_dir,
            data_dir=self.data_dir,
            helper_endpoint=self.helper_endpoint,
            use_systemd=self.use_systemd,
            audit=self.audit,
        )
        await proc.start()
        self._processes[manifest.name] = proc
        return proc

    async def invoke_tool(
        self,
        manifest: PluginManifest,
        plugin_dir: Path,
        *,
        handler: str,
        arguments: dict[str, Any],
    ) -> Any:
        proc = await self.start_plugin(manifest, plugin_dir)
        return await proc.call("invoke_tool", {"handler": handler, "arguments": arguments})

    async def handle_route(
        self,
        manifest: PluginManifest,
        plugin_dir: Path,
        *,
        method: str,
        path: str,
        handler: str,
        payload: dict[str, Any],
    ) -> Any:
        proc = await self.start_plugin(manifest, plugin_dir)
        return await proc.call(
            "handle_route",
            {"http_method": method, "path": path, "handler": handler, "payload": payload},
        )

    async def stop_plugin(self, plugin_name: str) -> None:
        proc = self._processes.pop(plugin_name, None)
        if proc is not None:
            await proc.stop()

    async def stop_all(self) -> None:
        for name in list(self._processes):
            await self.stop_plugin(name)
