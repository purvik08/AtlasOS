"""Privileged machine-control helper daemon (``atlas-helper``) and IPC client.

Runs as a small root-owned daemon on Raspberry Pi OS listening on a Unix domain
socket (default ``/run/atlas/helper.sock``) — or a local TCP endpoint during PC
development — executing policy-validated GPIO, I2C, SPI, serial, systemd,
package, and reboot actions on behalf of unprivileged sandboxed plugins.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from atlas.helper.policy import ACTION_SPECS, HelperPolicy
from atlas.plugins.audit import PluginAuditLogger
from atlas.plugins.confirmation import ConfirmationBroker
from atlas.plugins.consent import PluginConsentManager

logger = logging.getLogger(__name__)

DEFAULT_SOCKET_PATH = "/run/atlas/helper.sock"


def _parse_endpoint(endpoint: str) -> tuple[str, Any]:
    """Parse ``tcp://host:port`` or filesystem socket path."""
    if endpoint.startswith("tcp://"):
        host_port = endpoint.removeprefix("tcp://")
        host, port_s = host_port.rsplit(":", 1)
        return "tcp", (host, int(port_s))
    return "unix", endpoint


async def _exec(cmd: list[str], *, wait_seconds: float = 30.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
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


class AtlasHelperClient:
    """Async IPC client used by sandboxed plugins to talk to ``atlas-helper``."""

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint

    async def call(
        self,
        *,
        plugin: str,
        action: str,
        params: dict[str, Any] | None = None,
        confirmation_id: str | None = None,
    ) -> dict[str, Any]:
        """Send one JSON request to ``atlas-helper`` and return its response."""
        kind, target = _parse_endpoint(self.endpoint)
        if kind == "tcp":
            host, port = target
            reader, writer = await asyncio.open_connection(host, port)
        else:
            reader, writer = await asyncio.open_unix_connection(target)

        try:
            req = {
                "plugin": plugin,
                "action": action,
                "params": dict(params or {}),
                "confirmation_id": confirmation_id,
            }
            writer.write((json.dumps(req) + "\n").encode("utf-8"))
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=35.0)
            if not raw:
                return {"ok": False, "error": "atlas-helper closed connection without response"}
            return dict(json.loads(raw.decode("utf-8")))
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def _prepare_unix_socket(target: str) -> Path:
    sock_path = Path(target)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    return sock_path


def _unlink_unix_socket(target: str) -> None:
    Path(target).unlink(missing_ok=True)


def _list_serial_devices() -> list[str]:
    dev_dir = Path("/dev")
    if not dev_dir.exists():
        return []
    ports: list[str] = []
    for pat in ("ttyAMA*", "ttyUSB*", "ttyACM*", "ttyS*"):
        ports.extend(str(p) for p in sorted(dev_dir.glob(pat)))
    return ports


class AtlasHelperDaemon:
    """Socket server enforcing :class:`HelperPolicy` before running root-level actions."""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        data_dir: str | Path = "./data",
        policy: HelperPolicy | None = None,
        consent_manager: PluginConsentManager | None = None,
        confirmation_broker: ConfirmationBroker | None = None,
        audit: PluginAuditLogger | None = None,
        permission_resolver: Callable[[str], set[str]] | None = None,
        runner: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.audit = audit or PluginAuditLogger(self.data_dir)
        self.consent = consent_manager or PluginConsentManager(self.data_dir, audit=self.audit)
        self.confirmations = confirmation_broker or ConfirmationBroker(self.data_dir, audit=self.audit)
        self.policy = policy or HelperPolicy(
            allow_shell=os.environ.get("ATLAS_HELPER_ALLOW_SHELL") == "1"
        )
        self._permission_resolver = permission_resolver
        self._runner = runner or _exec
        if endpoint:
            self.endpoint = endpoint
        elif platform.system().lower() == "linux" and hasattr(asyncio, "start_unix_server"):
            self.endpoint = os.environ.get("ATLAS_HELPER_SOCKET", DEFAULT_SOCKET_PATH)
        else:
            self.endpoint = os.environ.get("ATLAS_HELPER_SOCKET", "tcp://127.0.0.1:0")
        self._server: asyncio.Server | None = None

    def _granted_permissions(self, plugin_name: str) -> set[str]:
        if self._permission_resolver is not None:
            return set(self._permission_resolver(plugin_name))
        grant = self.consent.get_grant(plugin_name)
        if not grant:
            return set()
        return set(grant.get("permissions", []))

    async def start(self) -> str:
        """Start listening and return the resolved client endpoint string."""
        kind, target = _parse_endpoint(self.endpoint)
        if kind == "tcp":
            host, port = target
            self._server = await asyncio.start_server(self._handle_client, host, port)
            sock = self._server.sockets[0]
            actual_host, actual_port = sock.getsockname()[:2]
            self.endpoint = f"tcp://{actual_host}:{actual_port}"
        else:
            sock_path = _prepare_unix_socket(target)
            self._server = await asyncio.start_unix_server(self._handle_client, str(sock_path))
            if os.name == "posix":
                os.chmod(sock_path, 0o660)
        logger.info("atlas-helper listening on %s", self.endpoint)
        return self.endpoint

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        kind, target = _parse_endpoint(self.endpoint)
        if kind == "unix":
            _unlink_unix_socket(target)

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                try:
                    req = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    resp: dict[str, Any] = {"ok": False, "error": "Invalid JSON request"}
                else:
                    resp = await self.process_request(req)
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        except Exception as exc:
            logger.debug("atlas-helper client disconnected: %s", exc)
        finally:
            writer.close()

    async def process_request(self, req: dict[str, Any]) -> dict[str, Any]:
        """Authorize and execute a single helper request."""
        plugin = str(req.get("plugin", "")).strip()
        action = str(req.get("action", "")).strip()
        params = dict(req.get("params") or {})
        confirmation_id = req.get("confirmation_id")

        if not plugin or not action:
            return {"ok": False, "error": "Both 'plugin' and 'action' are required"}

        granted = self._granted_permissions(plugin)
        confirmed = False
        if confirmation_id:
            confirmed = self.confirmations.consume_approved(
                str(confirmation_id),
                f"helper:{action}",
                params,
            ) or self.confirmations.consume_approved(str(confirmation_id), action, params)

        decision = self.policy.authorize(
            plugin,
            granted,
            action,
            params,
            confirmed=confirmed,
        )
        if not decision.allowed:
            event = "shell.blocked" if action == "shell.exec" else "helper.denied"
            self.audit.record(
                event=event,
                plugin=plugin,
                action=action,
                outcome="blocked" if action == "shell.exec" else "denied",
                actor="plugin",
                risk_level="dangerous" if decision.dangerous else "high",
                permissions=[decision.permission] if decision.permission else [],
                details={"reason": decision.reason, "requires_confirmation": decision.requires_confirmation},
            )
            out: dict[str, Any] = {
                "ok": False,
                "error": decision.reason,
                "requires_confirmation": decision.requires_confirmation,
                "dangerous": decision.dangerous,
            }
            if decision.requires_confirmation and decision.permission in granted and action != "shell.exec":
                pending = self.confirmations.create_request(
                    tool_name=f"helper:{action}",
                    plugin_name=plugin,
                    description=f"Plugin '{plugin}' requested '{action}'",
                    arguments=params,
                    risk_level="dangerous" if decision.dangerous else "high",
                    actor=plugin,
                )
                out["confirmation_id"] = pending.confirmation_id
            elif decision.requires_confirmation and action == "shell.exec" and self.policy.allow_shell and decision.permission in granted:
                pending = self.confirmations.create_request(
                    tool_name="helper:shell.exec",
                    plugin_name=plugin,
                    description=f"DANGEROUS: Plugin '{plugin}' wants to run shell command",
                    arguments=params,
                    risk_level="dangerous",
                    actor=plugin,
                )
                out["confirmation_id"] = pending.confirmation_id
            return out

        spec = ACTION_SPECS[action]
        try:
            data = await self._execute_action(action, params)
        except Exception as exc:
            self.audit.record(
                event="helper.error",
                plugin=plugin,
                action=action,
                outcome="error",
                actor="plugin",
                risk_level="dangerous" if spec.dangerous else "high",
                permissions=[spec.permission.value],
                details={"error": str(exc)},
            )
            return {"ok": False, "error": str(exc)}

        self.audit.record(
            event="shell.executed" if action == "shell.exec" else "helper.allowed",
            plugin=plugin,
            action=action,
            outcome="executed",
            actor="plugin",
            risk_level="dangerous" if spec.dangerous else "medium",
            permissions=[spec.permission.value],
            details={"params": params},
        )
        return {"ok": True, "action": action, "data": data}

    async def _execute_action(self, action: str, params: dict[str, Any]) -> Any:
        if action == "gpio.read":
            pin = int(params["pin"])
            chip = str(params.get("chip", "gpiochip0"))
            rc, out, err = await self._runner(["gpioget", chip, str(pin)])
            if rc != 0:
                raise RuntimeError(err.strip() or "gpioget failed (gpiod tools missing or no GPIO chip)")
            return {"pin": pin, "value": int(out.strip())}

        if action == "gpio.write":
            pin = int(params["pin"])
            value = int(params["value"])
            chip = str(params.get("chip", "gpiochip0"))
            rc, _out, err = await self._runner(["gpioset", chip, f"{pin}={value}"])
            if rc != 0:
                raise RuntimeError(err.strip() or "gpioset failed")
            return {"pin": pin, "value": value}

        if action == "i2c.scan":
            bus = int(params.get("bus", 1))
            rc, out, err = await self._runner(["i2cdetect", "-y", str(bus)])
            if rc != 0:
                raise RuntimeError(err.strip() or "i2cdetect failed")
            return {"bus": bus, "output": out}

        if action == "i2c.read":
            bus = int(params.get("bus", 1))
            addr = int(params["address"])
            reg = int(params.get("register", 0))
            rc, out, err = await self._runner(["i2cget", "-y", str(bus), hex(addr), hex(reg)])
            if rc != 0:
                raise RuntimeError(err.strip() or "i2cget failed")
            return {"bus": bus, "address": hex(addr), "register": hex(reg), "value": out.strip()}

        if action == "i2c.write":
            bus = int(params.get("bus", 1))
            addr = int(params["address"])
            reg = int(params.get("register", 0))
            val = int(params["value"])
            rc, _out, err = await self._runner(["i2cset", "-y", str(bus), hex(addr), hex(reg), hex(val)])
            if rc != 0:
                raise RuntimeError(err.strip() or "i2cset failed")
            return {"bus": bus, "address": hex(addr), "register": hex(reg), "value": hex(val)}

        if action == "spi.transfer":
            import spidev  # type: ignore[import-not-found]

            bus = int(params.get("bus", 0))
            dev = int(params.get("device", 0))
            tx = [int(b) for b in params.get("tx", [])]
            spi = spidev.SpiDev()
            spi.open(bus, dev)
            try:
                rx = spi.xfer2(tx)
            finally:
                spi.close()
            return {"bus": bus, "device": dev, "rx": list(rx)}

        if action == "serial.list":
            return {"ports": _list_serial_devices()}

        if action == "serial.transfer":
            import serial  # type: ignore[import-not-found]

            port = str(params["port"])
            baud = int(params.get("baudrate", 9600))
            payload = str(params.get("data", "")).encode("utf-8")
            read_bytes = int(params.get("read_bytes", 128))
            with serial.Serial(port, baudrate=baud, timeout=2.0) as ser:
                if payload:
                    ser.write(payload)
                resp = ser.read(max(0, min(read_bytes, 4096)))
            return {"port": port, "received": resp.decode("utf-8", errors="replace")}

        if action == "service.status":
            unit = str(params["unit"])
            rc, out, err = await self._runner(["systemctl", "is-active", unit])
            return {"unit": unit, "active": rc == 0, "state": (out or err).strip()}

        if action == "service.control":
            unit = str(params["unit"])
            verb = str(params["verb"])
            rc, out, err = await self._runner(["systemctl", verb, unit])
            if rc != 0:
                raise RuntimeError(err.strip() or out.strip() or f"systemctl {verb} {unit} failed")
            return {"unit": unit, "verb": verb, "status": "ok"}

        if action in ("system.reboot", "system.poweroff"):
            cmd = "reboot" if action == "system.reboot" else "poweroff"
            rc, _out, err = await self._runner(["systemctl", cmd])
            if rc != 0:
                raise RuntimeError(err.strip() or f"systemctl {cmd} failed")
            return {"scheduled": cmd}

        if action == "package.list":
            rc, out, err = await self._runner(["dpkg-query", "-W", "-f=${Package}\t${Version}\n"])
            if rc != 0:
                raise RuntimeError(err.strip() or "dpkg-query failed")
            pkgs = [
                {"name": line.split("\t", 1)[0], "version": line.split("\t", 1)[1]}
                for line in out.splitlines()
                if "\t" in line
            ]
            return {"count": len(pkgs), "packages": pkgs[:200]}

        if action == "package.install":
            pkgs = [params["packages"]] if isinstance(params["packages"], str) else list(params["packages"])
            rc, out, err = await self._runner(["apt-get", "install", "-y", "--no-install-recommends", *pkgs], wait_seconds=120.0)
            if rc != 0:
                raise RuntimeError(err.strip() or out.strip() or "apt-get install failed")
            return {"installed": pkgs}

        if action == "package.remove":
            pkgs = [params["packages"]] if isinstance(params["packages"], str) else list(params["packages"])
            rc, out, err = await self._runner(["apt-get", "remove", "-y", *pkgs], wait_seconds=120.0)
            if rc != 0:
                raise RuntimeError(err.strip() or out.strip() or "apt-get remove failed")
            return {"removed": pkgs}

        if action == "shell.exec":
            raw_cmd = params["command"]
            argv = raw_cmd if isinstance(raw_cmd, list) else [shutil.which("sh") or "/bin/sh", "-c", str(raw_cmd)]
            rc, out, err = await self._runner([str(a) for a in argv], wait_seconds=30.0)
            return {"returncode": rc, "stdout": out, "stderr": err}

        raise RuntimeError(f"Unhandled action: {action}")


async def _run_daemon() -> None:
    logging.basicConfig(level=os.environ.get("ATLAS_LOG_LEVEL", "INFO"))
    data_dir = os.environ.get("ATLAS_DATA_DIR", "/home/atlas/AtlasOS/data")
    daemon = AtlasHelperDaemon(data_dir=data_dir)
    await daemon.start()
    stop_ev = asyncio.Event()
    try:
        await stop_ev.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await daemon.stop()


def main() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(_run_daemon())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
