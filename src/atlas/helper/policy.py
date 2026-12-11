"""Policy engine for ``atlas-helper`` machine-level control requests.

Every action requested by a sandboxed plugin over the helper socket is
checked against strict allowlists, declared & consented plugin permissions,
and explicit confirmation rules. There is no raw root shell by default;
``shell.exec`` requires ``allow_shell=True``, the dangerous ``shell``
permission, AND an explicit confirmation token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from atlas.plugins.permissions import Permission

_UNIT_RE = re.compile(r"^[a-zA-Z0-9_.@-]{1,80}(\.service)?$")
_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{1,80}$")
_SERIAL_RE = re.compile(r"^(/dev/tty(AMA|USB|ACM|S)\d+|COM\d+)$")


@dataclass(frozen=True)
class ActionSpec:
    permission: Permission
    requires_confirmation: bool = False
    dangerous: bool = False


ACTION_SPECS: dict[str, ActionSpec] = {
    "gpio.read": ActionSpec(Permission.GPIO),
    "gpio.write": ActionSpec(Permission.GPIO),
    "i2c.scan": ActionSpec(Permission.I2C),
    "i2c.read": ActionSpec(Permission.I2C),
    "i2c.write": ActionSpec(Permission.I2C),
    "spi.transfer": ActionSpec(Permission.SPI),
    "serial.list": ActionSpec(Permission.SERIAL),
    "serial.transfer": ActionSpec(Permission.SERIAL),
    "service.status": ActionSpec(Permission.SERVICES),
    "service.control": ActionSpec(Permission.SERVICES, requires_confirmation=True),
    "system.reboot": ActionSpec(Permission.REBOOT, requires_confirmation=True, dangerous=True),
    "system.poweroff": ActionSpec(Permission.REBOOT, requires_confirmation=True, dangerous=True),
    "package.list": ActionSpec(Permission.PACKAGES),
    "package.install": ActionSpec(Permission.PACKAGES, requires_confirmation=True, dangerous=True),
    "package.remove": ActionSpec(Permission.PACKAGES, requires_confirmation=True, dangerous=True),
    "shell.exec": ActionSpec(Permission.SHELL, requires_confirmation=True, dangerous=True),
}


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    permission: str = ""
    dangerous: bool = False
    requires_confirmation: bool = False


class HelperPolicy:
    """Fail-closed policy validator for ``atlas-helper`` actions."""

    PROTECTED_SERVICES: frozenset[str] = frozenset(
        {
            "ssh",
            "sshd",
            "dbus",
            "polkit",
            "atlas-helper",
            "atlas-firstboot",
            "systemd-journald",
        }
    )

    def __init__(
        self,
        *,
        allow_shell: bool = False,
        allowed_services: set[str] | None = None,
    ) -> None:
        self.allow_shell = allow_shell
        self.allowed_services = set(allowed_services) if allowed_services else set()

    def _validate_params(self, action: str, params: dict[str, Any]) -> str | None:
        """Return an error message if ``params`` violate safety bounds, else None."""
        if action in ("gpio.read", "gpio.write"):
            pin = params.get("pin")
            if not isinstance(pin, int) or isinstance(pin, bool) or not 0 <= pin <= 27:
                return "GPIO pin must be an integer 0..27"
            if action == "gpio.write" and params.get("value") not in (0, 1):
                return "GPIO write value must be 0 or 1"
            return None

        if action in ("i2c.scan", "i2c.read", "i2c.write"):
            bus = params.get("bus", 1)
            if not isinstance(bus, int) or isinstance(bus, bool) or not 0 <= bus <= 10:
                return "I2C bus must be an integer 0..10"
            if action != "i2c.scan":
                addr = params.get("address")
                if not isinstance(addr, int) or isinstance(addr, bool) or not 0x03 <= addr <= 0x77:
                    return "I2C address must be an integer 0x03..0x77"
                reg = params.get("register", 0)
                if not isinstance(reg, int) or isinstance(reg, bool) or not 0 <= reg <= 0xFF:
                    return "I2C register must be 0..255"
                if action == "i2c.write":
                    val = params.get("value")
                    if not isinstance(val, int) or isinstance(val, bool) or not 0 <= val <= 0xFF:
                        return "I2C write value must be 0..255"
            return None

        if action == "spi.transfer":
            for key, hi in (("bus", 4), ("device", 3)):
                val = params.get(key, 0)
                if not isinstance(val, int) or isinstance(val, bool) or not 0 <= val <= hi:
                    return f"SPI {key} out of range 0..{hi}"
            tx = params.get("tx", [])
            if not isinstance(tx, list) or len(tx) > 4096:
                return "SPI tx must be a byte list (<= 4096 bytes)"
            if any(not isinstance(b, int) or isinstance(b, bool) or not 0 <= b <= 255 for b in tx):
                return "SPI tx entries must be integers 0..255"
            return None

        if action == "serial.transfer":
            port = str(params.get("port", ""))
            if not _SERIAL_RE.match(port):
                return f"Serial port {port!r} is not an allowed UART/USB device path"
            return None

        if action in ("service.status", "service.control"):
            unit = str(params.get("unit", "")).strip()
            if not _UNIT_RE.match(unit):
                return f"Invalid systemd unit name {unit!r}"
            base = unit.removesuffix(".service")
            if base in self.PROTECTED_SERVICES:
                return f"Protected system unit {unit!r} cannot be modified by plugins"
            if self.allowed_services and unit not in self.allowed_services and base not in self.allowed_services:
                return f"Service {unit!r} is not in helper allowed_services policy"
            if action == "service.control":
                verb = str(params.get("verb", ""))
                if verb not in ("start", "stop", "restart", "is-active"):
                    return f"Disallowed service action {verb!r}"
            return None

        if action in ("package.install", "package.remove"):
            pkgs = params.get("packages", [])
            if isinstance(pkgs, str):
                pkgs = [pkgs]
            if not isinstance(pkgs, list) or not pkgs or len(pkgs) > 16:
                return "packages must be a non-empty list of <= 16 package names"
            for pkg in pkgs:
                if not isinstance(pkg, str) or not _PKG_RE.match(pkg):
                    return f"Invalid Debian package name {pkg!r}"
            return None

        if action == "shell.exec":
            cmd = params.get("command")
            if not cmd or not isinstance(cmd, (str, list)):
                return "shell.exec requires a non-empty command"
            return None

        return None

    def authorize(
        self,
        plugin_name: str,
        granted_permissions: set[str],
        action: str,
        params: dict[str, Any] | None = None,
        *,
        confirmed: bool = False,
    ) -> PolicyDecision:
        """Evaluate whether ``plugin_name`` may execute ``action`` with ``params``."""
        spec = ACTION_SPECS.get(action)
        if spec is None:
            return PolicyDecision(False, f"Unknown helper action {action!r}")

        perm_val = spec.permission.value
        if action == "shell.exec":
            if not self.allow_shell:
                return PolicyDecision(
                    False,
                    "Raw shell execution is disabled by policy (no raw root shell by default)",
                    permission=perm_val,
                    dangerous=True,
                    requires_confirmation=True,
                )

        if perm_val not in granted_permissions:
            return PolicyDecision(
                False,
                f"Plugin '{plugin_name}' lacks consented permission '{perm_val}' for '{action}'",
                permission=perm_val,
                dangerous=spec.dangerous,
                requires_confirmation=spec.requires_confirmation,
            )

        param_error = self._validate_params(action, dict(params or {}))
        if param_error:
            return PolicyDecision(
                False,
                param_error,
                permission=perm_val,
                dangerous=spec.dangerous,
                requires_confirmation=spec.requires_confirmation,
            )

        if spec.requires_confirmation and not confirmed:
            return PolicyDecision(
                False,
                f"Action '{action}' requires explicit user confirmation",
                permission=perm_val,
                dangerous=spec.dangerous,
                requires_confirmation=True,
            )

        return PolicyDecision(
            True,
            "allowed",
            permission=perm_val,
            dangerous=spec.dangerous,
            requires_confirmation=spec.requires_confirmation,
        )
