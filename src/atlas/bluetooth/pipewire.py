"""PipeWire / WirePlumber audio routing for Bluetooth speakers and headsets.

Automatically resolves ``bluez_output.*`` PipeWire sinks (via ``pw-dump`` +
``wpctl``, with ``pactl`` fallback) and sets newly connected Bluetooth audio
devices as the default audio output.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from atlas.bluetooth.models import normalize_mac

logger = logging.getLogger(__name__)


async def _exec(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    wait_seconds: float = 5.0,
) -> tuple[int, str, str]:
    """Run an external audio CLI command asynchronously without a shell."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=wait_seconds)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", "command timed out"
    return (
        proc.returncode if proc.returncode is not None else -1,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _runtime_env() -> dict[str, str]:
    """Ensure XDG_RUNTIME_DIR is set so system services can talk to user PipeWire."""
    env = dict(os.environ)
    if "XDG_RUNTIME_DIR" not in env and hasattr(os, "getuid"):
        candidate = Path(f"/run/user/{os.getuid()}")
        if candidate.is_dir():
            env["XDG_RUNTIME_DIR"] = str(candidate)
    return env


def _mac_matches_node(addr_upper: str, props: dict[str, Any]) -> bool:
    """Return True if PipeWire node/device properties correspond to ``addr_upper``."""
    bluez_addr = str(props.get("api.bluez5.address", "")).upper()
    if bluez_addr == addr_upper:
        return True
    mac_under = addr_upper.replace(":", "_").lower()
    for key in ("node.name", "device.name", "object.path"):
        val = str(props.get(key, "")).lower()
        if mac_under and mac_under in val:
            return True
    return False


class PipeWireAudioRouter:
    """Auto-route connected Bluetooth audio devices to PipeWire default output."""

    def __init__(self, runner: Any = None) -> None:
        # Optional injectable async runner(cmd, env=..., timeout=...) -> (rc, stdout, stderr)
        self._runner = runner or _exec

    def is_available(self) -> bool:
        """Return True if WirePlumber/PipeWire or PulseAudio-compat CLI tools exist."""
        has_pw = bool(shutil.which("wpctl") and shutil.which("pw-dump"))
        has_pa = bool(shutil.which("pactl"))
        return has_pw or has_pa

    async def _run(self, cmd: list[str], *, wait_seconds: float = 5.0) -> tuple[int, str, str]:
        return await self._runner(cmd, env=_runtime_env(), wait_seconds=wait_seconds)

    async def _dump_graph(self) -> list[dict[str, Any]]:
        """Return parsed JSON objects from ``pw-dump``, or empty list on failure."""
        if self._runner is _exec and not shutil.which("pw-dump"):
            return []
        rc, out, _err = await self._run(["pw-dump"], wait_seconds=4.0)
        if rc != 0 or not out.strip():
            return []
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return []
        return data if isinstance(data, list) else []

    async def list_sinks(self) -> list[dict[str, Any]]:
        """List active PipeWire/PulseAudio Audio/Sink outputs."""
        graph = await self._dump_graph()
        sinks: list[dict[str, Any]] = []
        for item in graph:
            if item.get("type") != "PipeWire:Interface:Node":
                continue
            props = item.get("info", {}).get("props", {})
            if props.get("media.class") != "Audio/Sink":
                continue
            sinks.append(
                {
                    "id": item.get("id"),
                    "name": props.get("node.name", ""),
                    "description": props.get("node.description", props.get("node.nick", "")),
                    "address": str(props.get("api.bluez5.address", "")).upper(),
                }
            )
        if sinks:
            return sinks

        if self._runner is _exec and not shutil.which("pactl"):
            return []
        rc, out, _ = await self._run(["pactl", "list", "short", "sinks"], wait_seconds=4.0)
        if rc != 0:
            return []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                try:
                    sink_id = int(parts[0].strip())
                except ValueError:
                    sink_id = None
                sinks.append({"id": sink_id, "name": parts[1].strip(), "description": "", "address": ""})
        return sinks

    async def _ensure_a2dp_profile(self, addr_upper: str, graph: list[dict[str, Any]]) -> None:
        """Ensure a Bluetooth card is switched to an A2DP output profile if available."""
        for item in graph:
            if item.get("type") != "PipeWire:Interface:Device":
                continue
            info = item.get("info", {})
            props = info.get("props", {})
            if props.get("media.class") != "Audio/Device" or not _mac_matches_node(addr_upper, props):
                continue
            dev_id = item.get("id")
            if dev_id is None:
                continue
            params = info.get("params", {})
            profiles = params.get("EnumProfile", []) or []
            active_profiles = params.get("Profile", []) or []
            current_name = str(active_profiles[0].get("name", "")) if active_profiles else ""
            if current_name.startswith("a2dp-sink"):
                return
            for prof in profiles:
                prof_name = str(prof.get("name", ""))
                prof_idx = prof.get("index")
                if prof_name.startswith("a2dp-sink") and prof_idx is not None:
                    await self._run(["wpctl", "set-profile", str(dev_id), str(prof_idx)])
                    return

    async def find_bluetooth_sink(self, address: str) -> tuple[int | None, str | None]:
        """Find the PipeWire sink ``(node_id, node_name)`` for Bluetooth ``address``."""
        addr_upper = normalize_mac(address)
        graph = await self._dump_graph()
        if graph:
            await self._ensure_a2dp_profile(addr_upper, graph)
            for item in graph:
                if item.get("type") != "PipeWire:Interface:Node":
                    continue
                props = item.get("info", {}).get("props", {})
                if props.get("media.class") != "Audio/Sink":
                    continue
                if _mac_matches_node(addr_upper, props):
                    node_id = item.get("id")
                    node_name = str(props.get("node.name", "") or node_id)
                    return (int(node_id) if node_id is not None else None), node_name

        # Fallback to pactl if PipeWire dump didn't succeed
        if self._runner is _exec and not shutil.which("pactl"):
            return None, None
        rc, out, _ = await self._run(["pactl", "list", "short", "sinks"], wait_seconds=4.0)
        if rc == 0:
            mac_under = addr_upper.replace(":", "_").lower()
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2 and mac_under in parts[1].lower():
                    try:
                        sink_id = int(parts[0].strip())
                    except ValueError:
                        sink_id = None
                    return sink_id, parts[1].strip()
        return None, None

    async def set_default_sink(self, node_id: int | None, sink_name: str | None) -> bool:
        """Set the PipeWire / PulseAudio default audio sink."""
        if node_id is not None and (self._runner is not _exec or shutil.which("wpctl")):
            rc, _out, err = await self._run(["wpctl", "set-default", str(node_id)])
            if rc == 0:
                return True
            logger.debug("wpctl set-default %s failed (%s); trying pactl", node_id, err.strip())

        if sink_name and (self._runner is not _exec or shutil.which("pactl")):
            rc, _out, err = await self._run(["pactl", "set-default-sink", sink_name])
            if rc == 0:
                return True
            logger.debug("pactl set-default-sink %s failed: %s", sink_name, err.strip())
        return False

    async def route_output(
        self,
        address: str,
        *,
        retries: int = 6,
        delay: float = 0.35,
    ) -> str | None:
        """Wait briefly for BlueZ/PipeWire sink creation and set it as default output.

        Returns the routed sink name if routing succeeded, or ``None`` otherwise.
        """
        if self._runner is _exec and not self.is_available():
            return None

        attempts = max(1, retries)
        for idx in range(attempts):
            node_id, sink_name = await self.find_bluetooth_sink(address)
            if node_id is not None or sink_name is not None:
                if await self.set_default_sink(node_id, sink_name):
                    logger.info("Routed PipeWire default audio output to %s (%s)", sink_name, address)
                    return sink_name or str(node_id)
            if idx + 1 < attempts and delay > 0:
                await asyncio.sleep(delay)
        return None
