"""Unit tests for BlueZBackend over D-Bus (in-memory D-Bus test double)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from atlas.bluetooth.bluez_backend import BlueZBackend
from atlas.bluetooth.errors import (
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)


@dataclass
class _FakeVariant:
    signature: str
    value: Any


class _FakeDBusError(RuntimeError):
    pass


class _FakeIface:
    def __init__(self, bus: FakeBlueZBus, path: str, iface_name: str) -> None:
        self._bus = bus
        self._path = path
        self._iface = iface_name

    async def call_get_managed_objects(self) -> dict[str, Any]:
        return self._bus.objects

    async def call_set(self, iface: str, prop: str, variant: Any) -> None:
        val = variant.value if hasattr(variant, "value") else variant
        obj = self._bus.objects[self._path]
        if prop == "Powered" and self._bus.block_power:
            raise _FakeDBusError("org.bluez.Error.Blocked: rfkill soft-blocked")
        obj[iface][prop] = _FakeVariant("b", val)

    async def call_start_discovery(self) -> None:
        self._bus.discovery_started += 1
        adapter = self._bus.objects[self._path]["org.bluez.Adapter1"]
        if not adapter["Powered"].value:
            raise _FakeDBusError("org.bluez.Error.NotReady: Resource Not Ready")
        adapter["Discovering"] = _FakeVariant("b", True)
        if self._bus.discovered_on_scan:
            self._bus.objects.update(self._bus.discovered_on_scan)

    async def call_stop_discovery(self) -> None:
        self._bus.discovery_stopped += 1
        adapter = self._bus.objects[self._path]["org.bluez.Adapter1"]
        adapter["Discovering"] = _FakeVariant("b", False)

    async def call_pair(self) -> None:
        dev = self._bus.objects[self._path]["org.bluez.Device1"]
        if self._bus.fail_pair:
            raise _FakeDBusError("org.bluez.Error.AuthenticationFailed: PIN rejected")
        dev["Paired"] = _FakeVariant("b", True)

    async def call_connect(self) -> None:
        dev = self._bus.objects[self._path]["org.bluez.Device1"]
        addr = dev["Address"].value
        if addr in self._bus.fail_connect_addrs:
            raise _FakeDBusError("org.bluez.Error.Failed: br-connection-create-socket")
        dev["Connected"] = _FakeVariant("b", True)

    async def call_disconnect(self) -> None:
        dev = self._bus.objects[self._path]["org.bluez.Device1"]
        dev["Connected"] = _FakeVariant("b", False)

    async def call_remove_device(self, dev_path: str) -> None:
        if dev_path not in self._bus.objects:
            raise _FakeDBusError("org.bluez.Error.DoesNotExist: unknown device")
        del self._bus.objects[dev_path]

    async def call_register_agent(self, _path: str, _cap: str) -> None:
        self._bus.agent_registered = True

    async def call_request_default_agent(self, _path: str) -> None:
        return None


class _FakeProxy:
    def __init__(self, bus: FakeBlueZBus, path: str) -> None:
        self._bus = bus
        self._path = path

    def get_interface(self, iface_name: str) -> _FakeIface:
        return _FakeIface(self._bus, self._path, iface_name)


class FakeBlueZBus:
    def __init__(self) -> None:
        self.discovery_started = 0
        self.discovery_stopped = 0
        self.agent_registered = False
        self.block_power = False
        self.fail_pair = False
        self.fail_connect_addrs: set[str] = set()
        self.discovered_on_scan: dict[str, Any] = {}
        self.objects: dict[str, dict[str, dict[str, Any]]] = {
            "/org/bluez/hci0": {
                "org.bluez.Adapter1": {
                    "Address": _FakeVariant("s", "DC:A6:32:11:22:33"),
                    "Name": _FakeVariant("s", "atlas-os"),
                    "Alias": _FakeVariant("s", "Atlas Pi"),
                    "Powered": _FakeVariant("b", True),
                    "Discovering": _FakeVariant("b", False),
                    "Discoverable": _FakeVariant("b", False),
                    "Pairable": _FakeVariant("b", True),
                }
            },
            "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF": {
                "org.bluez.Device1": {
                    "Address": _FakeVariant("s", "AA:BB:CC:DD:EE:FF"),
                    "Name": _FakeVariant("s", "JBL Flip 6"),
                    "Alias": _FakeVariant("s", "JBL Flip 6"),
                    "Paired": _FakeVariant("b", False),
                    "Connected": _FakeVariant("b", False),
                    "Trusted": _FakeVariant("b", False),
                    "Blocked": _FakeVariant("b", False),
                    "Icon": _FakeVariant("s", "audio-card"),
                    "RSSI": _FakeVariant("n", -52),
                    "UUIDs": _FakeVariant(
                        "as",
                        ["0000110b-0000-1000-8000-00805f9b34fb"],
                    ),
                }
            },
        }

    async def introspect(self, _bus_name: str, _path: str) -> object:
        return object()

    def get_proxy_object(self, _bus_name: str, path: str, _intro: object) -> _FakeProxy:
        return _FakeProxy(self, path)


@pytest.mark.asyncio
async def test_bluez_status_and_power():
    bus = FakeBlueZBus()
    backend = BlueZBackend(bus=bus)

    assert await backend.is_available() is True
    st = await backend.status()
    assert st.available is True
    assert st.powered is True
    assert st.address == "DC:A6:32:11:22:33"
    assert st.backend == "bluez"

    st_off = await backend.set_power(False)
    assert st_off.powered is False

    bus.block_power = True
    with pytest.raises(BluetoothOperationError):
        await backend.set_power(True)


@pytest.mark.asyncio
async def test_bluez_scan_pair_connect_trust_remove_lifecycle():
    bus = FakeBlueZBus()
    bus.discovered_on_scan = {
        "/org/bluez/hci0/dev_11_22_33_44_55_66": {
            "org.bluez.Device1": {
                "Address": _FakeVariant("s", "11:22:33:44:55:66"),
                "Name": _FakeVariant("s", "Keychron K2"),
                "Paired": _FakeVariant("b", False),
                "Connected": _FakeVariant("b", False),
                "Trusted": _FakeVariant("b", False),
                "Icon": _FakeVariant("s", "input-keyboard"),
                "UUIDs": _FakeVariant("as", ["00001124-0000-1000-8000-00805f9b34fb"]),
            }
        }
    }
    backend = BlueZBackend(bus=bus)

    # Reduce sleep duration to 1s so test stays fast
    found = await backend.scan(duration=1)
    assert bus.discovery_started == 1
    assert bus.discovery_stopped == 1
    assert {d.address for d in found} == {"AA:BB:CC:DD:EE:FF", "11:22:33:44:55:66"}

    speaker = next(d for d in found if d.address == "AA:BB:CC:DD:EE:FF")
    keyboard = next(d for d in found if d.address == "11:22:33:44:55:66")
    assert speaker.is_audio is True
    assert keyboard.is_audio is False

    paired = await backend.pair("aa:bb:cc:dd:ee:ff")
    assert paired.paired is True
    assert (await backend.list_devices(paired_only=True))[0].address == "AA:BB:CC:DD:EE:FF"

    trusted = await backend.trust("AA:BB:CC:DD:EE:FF", True)
    assert trusted.trusted is True

    connected = await backend.connect("AA:BB:CC:DD:EE:FF")
    assert connected.connected is True

    disconnected = await backend.disconnect("AA:BB:CC:DD:EE:FF")
    assert disconnected.connected is False

    await backend.remove("AA:BB:CC:DD:EE:FF")
    assert all(d.address != "AA:BB:CC:DD:EE:FF" for d in await backend.list_devices())


@pytest.mark.asyncio
async def test_bluez_error_mapping_and_missing_adapter():
    bus = FakeBlueZBus()
    backend = BlueZBackend(bus=bus)

    with pytest.raises(DeviceNotFoundError):
        await backend.connect("99:88:77:66:55:44")

    bus.fail_connect_addrs.add("AA:BB:CC:DD:EE:FF")
    with pytest.raises(BluetoothOperationError):
        await backend.connect("AA:BB:CC:DD:EE:FF")

    bus.objects.clear()
    st = await backend.status()
    assert st.available is False
    assert await backend.is_available() is False
    with pytest.raises(BluetoothUnavailableError):
        await backend.set_power(True)
