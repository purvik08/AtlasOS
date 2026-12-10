"""BlueZ D-Bus backend for Atlas OS (primary backend on Linux / Raspberry Pi 5).

Communicates asynchronously with ``org.bluez`` over the system D-Bus using
``dbus-next``. Registers a headless ``NoInputNoOutput`` BlueZ Agent1 when
pairing so speakers and peripherals pair smoothly in kiosk/headless mode.
"""

from __future__ import annotations

import asyncio
import logging
import platform
from typing import Any

from atlas.bluetooth.backend import BluetoothBackend
from atlas.bluetooth.errors import (
    BluetoothError,
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)
from atlas.bluetooth.models import AdapterStatus, BluetoothDevice, normalize_mac

logger = logging.getLogger(__name__)

try:
    from dbus_next import BusType, Variant
    from dbus_next.aio import MessageBus
    from dbus_next.service import ServiceInterface, method as dbus_method

    _DBUS_AVAILABLE = True
except ImportError:
    _DBUS_AVAILABLE = False
    Variant = None  # type: ignore[assignment,misc]
    MessageBus = None  # type: ignore[assignment,misc]
    ServiceInterface = object  # type: ignore[assignment,misc]

    def dbus_method(*_args: Any, **_kwargs: Any) -> Any:
        def _decorator(fn: Any) -> Any:
            return fn

        return _decorator


_BLUEZ_BUS = "org.bluez"
_BLUEZ_ROOT = "/"
_OBJ_MGR_IFACE = "org.freedesktop.DBus.ObjectManager"
_PROP_IFACE = "org.freedesktop.DBus.Properties"
_ADAPTER_IFACE = "org.bluez.Adapter1"
_DEVICE_IFACE = "org.bluez.Device1"
_AGENT_MGR_IFACE = "org.bluez.AgentManager1"
_AGENT_IFACE = "org.bluez.Agent1"
_AGENT_PATH = "/org/atlas/bluetooth/agent"


def _unwrap(val: Any) -> Any:
    """Unwrap a ``dbus_next.Variant`` (or nested variants) to a plain Python value."""
    while hasattr(val, "value"):
        val = val.value
    return val


def _unwrap_props(props: dict[str, Any]) -> dict[str, Any]:
    return {k: _unwrap(v) for k, v in props.items()}


def _make_variant(sig: str, value: Any) -> Any:
    if Variant is not None:
        return Variant(sig, value)
    return value


def _map_dbus_error(exc: Exception, action: str, address: str | None = None) -> BluetoothError:
    """Translate a D-Bus exception into an explicit Atlas Bluetooth error."""
    msg = str(exc)
    lower = msg.lower()
    if (
        "serviceunknown" in lower
        or "namehasnoowner" in lower
        or "does not exist" in lower and "adapter" in lower
        or "cannot connect to system dbus" in lower
    ):
        return BluetoothUnavailableError(f"BlueZ unavailable during {action}: {msg}")
    if "doesnotexist" in lower or "unknown device" in lower:
        label = address or "device"
        return DeviceNotFoundError(f"Bluetooth device {label} not found: {msg}")
    if (
        "notready" in lower
        or "powered off" in lower
        or "authentication" in lower
        or "inprogress" in lower
        or "connectionattemptfailed" in lower
        or "notconnected" in lower
        or "failed" in lower
        or "accessdenied" in lower
        or "rfkill" in lower
        or "blocked" in lower
    ):
        return BluetoothOperationError(f"Bluetooth {action} failed: {msg}")
    return BluetoothError(f"Bluetooth {action} error: {msg}")


def _dbus_sig(**anns: Any) -> Any:
    """Attach D-Bus signature annotations before applying ``@dbus_method()``."""

    def _wrap(fn: Any) -> Any:
        fn.__annotations__ = anns
        return dbus_method()(fn)

    return _wrap


class _HeadlessAgent(ServiceInterface):
    """Minimal BlueZ Agent1 supporting headless JustWorks pairing."""

    def __init__(self) -> None:
        super().__init__(_AGENT_IFACE)

    @_dbus_sig(**{"return": None})
    def Release(self) -> None:  # noqa: N802
        return None

    @_dbus_sig(device="o", passkey="u", **{"return": None})
    def RequestConfirmation(self, device: Any, passkey: Any) -> None:  # noqa: N802
        logger.debug("Auto-confirming BlueZ SSP passkey %06d for %s", passkey, device)

    @_dbus_sig(device="o", **{"return": None})
    def RequestAuthorization(self, device: Any) -> None:  # noqa: N802
        logger.debug("Auto-authorizing BlueZ device %s", device)

    @_dbus_sig(device="o", uuid="s", **{"return": None})
    def AuthorizeService(self, device: Any, uuid: Any) -> None:  # noqa: N802
        logger.debug("Authorizing BlueZ service %s for %s", uuid, device)

    @_dbus_sig(**{"return": None})
    def Cancel(self) -> None:  # noqa: N802
        return None


class BlueZBackend(BluetoothBackend):
    """Primary Bluetooth backend communicating with ``org.bluez`` over D-Bus."""

    def __init__(self, adapter: str | None = None, bus: Any = None) -> None:
        self._preferred_adapter = adapter
        self._bus = bus
        self._bus_injected = bus is not None
        self._agent_registered = False
        self._lock = asyncio.Lock()

    async def _get_bus(self) -> Any:
        if self._bus is not None:
            return self._bus
        if platform.system().lower() != "linux":
            raise BluetoothUnavailableError(
                f"BlueZ D-Bus backend requires Linux (current platform: {platform.system()})"
            )
        if not _DBUS_AVAILABLE or MessageBus is None:
            raise BluetoothUnavailableError(
                "dbus-next is not installed; install dbus-next for BlueZ support"
            )
        try:
            self._bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            return self._bus
        except Exception as exc:
            raise BluetoothUnavailableError(f"Cannot connect to system D-Bus: {exc}") from exc

    async def _get_interface(self, object_path: str, iface_name: str) -> Any:
        bus = await self._get_bus()
        introspection = await bus.introspect(_BLUEZ_BUS, object_path)
        proxy = bus.get_proxy_object(_BLUEZ_BUS, object_path, introspection)
        return proxy.get_interface(iface_name)

    async def _get_managed_objects(self) -> dict[str, dict[str, dict[str, Any]]]:
        try:
            obj_mgr = await self._get_interface(_BLUEZ_ROOT, _OBJ_MGR_IFACE)
            objects = await obj_mgr.call_get_managed_objects()
            return dict(objects)
        except BluetoothError:
            raise
        except Exception as exc:
            raise _map_dbus_error(exc, "object lookup") from exc

    def _select_adapter(
        self, objects: dict[str, dict[str, dict[str, Any]]]
    ) -> tuple[str, dict[str, Any]] | tuple[None, None]:
        candidates: list[tuple[str, dict[str, Any]]] = []
        for path, ifaces in sorted(objects.items()):
            if _ADAPTER_IFACE in ifaces:
                candidates.append((path, _unwrap_props(ifaces[_ADAPTER_IFACE])))
        if not candidates:
            return None, None
        if self._preferred_adapter:
            pref = self._preferred_adapter
            for path, props in candidates:
                if path == pref or path.endswith(f"/{pref}"):
                    return path, props
            return None, None
        return candidates[0]

    async def _require_adapter(
        self, objects: dict[str, dict[str, dict[str, Any]]] | None = None
    ) -> tuple[str, dict[str, Any], dict[str, dict[str, dict[str, Any]]]]:
        objs = objects if objects is not None else await self._get_managed_objects()
        adapter_path, adapter_props = self._select_adapter(objs)
        if adapter_path is None or adapter_props is None:
            raise BluetoothUnavailableError("No Bluetooth adapter found in BlueZ")
        return adapter_path, adapter_props, objs

    async def _ensure_agent(self) -> None:
        """Best-effort registration of a NoInputNoOutput agent for headless pairing."""
        if self._agent_registered or not _DBUS_AVAILABLE:
            return
        try:
            bus = await self._get_bus()
            if hasattr(bus, "export"):
                bus.export(_AGENT_PATH, _HeadlessAgent())
            agent_mgr = await self._get_interface("/org/bluez", _AGENT_MGR_IFACE)
            await agent_mgr.call_register_agent(_AGENT_PATH, "NoInputNoOutput")
            try:
                await agent_mgr.call_request_default_agent(_AGENT_PATH)
            except Exception:
                pass
            self._agent_registered = True
        except Exception as exc:
            logger.debug("BlueZ agent registration skipped: %s", exc)

    def _device_from_props(self, raw_props: dict[str, Any]) -> BluetoothDevice:
        props = _unwrap_props(raw_props)
        uuids = [str(u) for u in (props.get("UUIDs") or [])]
        rssi_val = props.get("RSSI")
        cls_val = props.get("Class")
        return BluetoothDevice(
            address=str(props.get("Address", "")),
            name=str(props.get("Name") or props.get("Alias") or ""),
            alias=str(props.get("Alias") or props.get("Name") or ""),
            paired=bool(props.get("Paired", False)),
            connected=bool(props.get("Connected", False)),
            trusted=bool(props.get("Trusted", False)),
            blocked=bool(props.get("Blocked", False)),
            rssi=int(rssi_val) if rssi_val is not None else None,
            icon=str(props.get("Icon", "") or ""),
            device_class=int(cls_val) if cls_val is not None else None,
            uuids=uuids,
        )

    async def _find_device(self, address: str) -> tuple[str, BluetoothDevice]:
        target = normalize_mac(address)
        adapter_path, _adapter_props, objects = await self._require_adapter()
        prefix = adapter_path.rstrip("/") + "/"
        for path, ifaces in objects.items():
            if not path.startswith(prefix) or _DEVICE_IFACE not in ifaces:
                continue
            dev = self._device_from_props(ifaces[_DEVICE_IFACE])
            if dev.address == target:
                return path, dev
        raise DeviceNotFoundError(f"Bluetooth device {target} not found")

    async def _read_device(self, path: str, fallback_address: str) -> BluetoothDevice:
        objects = await self._get_managed_objects()
        ifaces = objects.get(path, {})
        if _DEVICE_IFACE in ifaces:
            return self._device_from_props(ifaces[_DEVICE_IFACE])
        return BluetoothDevice(address=normalize_mac(fallback_address))

    # ------------------------------------------------------------------
    # BluetoothBackend implementation
    # ------------------------------------------------------------------

    async def is_available(self) -> bool:
        try:
            objects = await self._get_managed_objects()
            adapter_path, _ = self._select_adapter(objects)
            return adapter_path is not None
        except Exception as exc:
            logger.debug("BlueZ backend unavailable: %s", exc)
            return False

    async def status(self) -> AdapterStatus:
        try:
            objects = await self._get_managed_objects()
        except BluetoothUnavailableError:
            return AdapterStatus(available=False, powered=False, backend="bluez")
        adapter_path, props = self._select_adapter(objects)
        if adapter_path is None or props is None:
            return AdapterStatus(available=False, powered=False, backend="bluez")
        return AdapterStatus(
            available=True,
            powered=bool(props.get("Powered", False)),
            discovering=bool(props.get("Discovering", False)),
            discoverable=bool(props.get("Discoverable", False)),
            pairable=bool(props.get("Pairable", True)),
            address=str(props.get("Address", "")) or None,
            name=str(props.get("Name", "")) or None,
            alias=str(props.get("Alias", "")) or None,
            backend="bluez",
        )

    async def set_power(self, on: bool) -> AdapterStatus:
        adapter_path, _props, _objs = await self._require_adapter()
        try:
            prop_iface = await self._get_interface(adapter_path, _PROP_IFACE)
            await prop_iface.call_set(_ADAPTER_IFACE, "Powered", _make_variant("b", bool(on)))
        except BluetoothError:
            raise
        except Exception as exc:
            raise _map_dbus_error(exc, f"set_power({on})") from exc
        return await self.status()

    async def list_devices(self, paired_only: bool = False) -> list[BluetoothDevice]:
        adapter_path, _props, objects = await self._require_adapter()
        prefix = adapter_path.rstrip("/") + "/"
        devices: list[BluetoothDevice] = []
        for path, ifaces in objects.items():
            if not path.startswith(prefix) or _DEVICE_IFACE not in ifaces:
                continue
            dev = self._device_from_props(ifaces[_DEVICE_IFACE])
            if not dev.address:
                continue
            if paired_only and not dev.paired:
                continue
            devices.append(dev)
        devices.sort(key=lambda d: (not d.connected, not d.paired, -(d.rssi if d.rssi is not None else -999), d.name))
        return devices

    async def scan(self, duration: int = 8) -> list[BluetoothDevice]:
        async with self._lock:
            adapter_path, props, _objs = await self._require_adapter()
            if not bool(props.get("Powered", False)):
                raise BluetoothOperationError("Bluetooth adapter is powered off")
            adapter_iface = await self._get_interface(adapter_path, _ADAPTER_IFACE)
            try:
                await adapter_iface.call_start_discovery()
            except Exception as exc:
                if "inprogress" not in str(exc).lower():
                    raise _map_dbus_error(exc, "scan") from exc
            try:
                await asyncio.sleep(max(1, duration))
            finally:
                try:
                    await adapter_iface.call_stop_discovery()
                except Exception:
                    pass
            return await self.list_devices(paired_only=False)

    async def pair(self, address: str) -> BluetoothDevice:
        target = normalize_mac(address)
        path, existing = await self._find_device(target)
        if existing.paired:
            return existing
        await self._ensure_agent()
        dev_iface = await self._get_interface(path, _DEVICE_IFACE)
        try:
            await dev_iface.call_pair()
        except Exception as exc:
            if "alreadyexists" not in str(exc).lower():
                raise _map_dbus_error(exc, "pair", target) from exc
        return await self._read_device(path, target)

    async def connect(self, address: str) -> BluetoothDevice:
        target = normalize_mac(address)
        path, _existing = await self._find_device(target)
        dev_iface = await self._get_interface(path, _DEVICE_IFACE)
        try:
            await dev_iface.call_connect()
        except Exception as exc:
            raise _map_dbus_error(exc, "connect", target) from exc
        return await self._read_device(path, target)

    async def disconnect(self, address: str) -> BluetoothDevice:
        target = normalize_mac(address)
        path, _existing = await self._find_device(target)
        dev_iface = await self._get_interface(path, _DEVICE_IFACE)
        try:
            await dev_iface.call_disconnect()
        except Exception as exc:
            if "notconnected" not in str(exc).lower():
                raise _map_dbus_error(exc, "disconnect", target) from exc
        return await self._read_device(path, target)

    async def trust(self, address: str, trusted: bool = True) -> BluetoothDevice:
        target = normalize_mac(address)
        path, _existing = await self._find_device(target)
        try:
            prop_iface = await self._get_interface(path, _PROP_IFACE)
            await prop_iface.call_set(_DEVICE_IFACE, "Trusted", _make_variant("b", bool(trusted)))
        except Exception as exc:
            raise _map_dbus_error(exc, "trust", target) from exc
        return await self._read_device(path, target)

    async def remove(self, address: str) -> None:
        target = normalize_mac(address)
        adapter_path, _props, objects = await self._require_adapter()
        prefix = adapter_path.rstrip("/") + "/"
        device_path: str | None = None
        for path, ifaces in objects.items():
            if not path.startswith(prefix) or _DEVICE_IFACE not in ifaces:
                continue
            if self._device_from_props(ifaces[_DEVICE_IFACE]).address == target:
                device_path = path
                break
        if device_path is None:
            raise DeviceNotFoundError(f"Bluetooth device {target} not found")
        try:
            adapter_iface = await self._get_interface(adapter_path, _ADAPTER_IFACE)
            await adapter_iface.call_remove_device(device_path)
        except Exception as exc:
            raise _map_dbus_error(exc, "remove", target) from exc
