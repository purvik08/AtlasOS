"""Tests for BluetoothService, PipeWireAudioRouter, and SystemBluetoothBackend."""

from __future__ import annotations

import json
import platform

import pytest

from atlas.bluetooth.backend import BluetoothBackend
from atlas.bluetooth.errors import BluetoothUnavailableError, DeviceNotFoundError
from atlas.bluetooth.models import AdapterStatus, BluetoothDevice
from atlas.bluetooth.pipewire import PipeWireAudioRouter
from atlas.bluetooth.service import BluetoothService
from atlas.bluetooth.system_backend import (
    SystemBluetoothBackend,
    _parse_bluetoothctl_devices,
    _parse_bluetoothctl_info,
    _parse_bluetoothctl_show,
)

SPEAKER_MAC = "AA:BB:CC:DD:EE:FF"
KEYBOARD_MAC = "11:22:33:44:55:66"


class _FakeBackend(BluetoothBackend):
    def __init__(self, *, available: bool = True) -> None:
        self._available = available
        self._powered = True
        self._devices: dict[str, BluetoothDevice] = {
            SPEAKER_MAC: BluetoothDevice(
                address=SPEAKER_MAC,
                name="Studio Speaker",
                paired=False,
                connected=False,
                uuids=["0000110b-0000-1000-8000-00805f9b34fb"],
            ),
            KEYBOARD_MAC: BluetoothDevice(
                address=KEYBOARD_MAC,
                name="BT Keyboard",
                paired=True,
                connected=False,
                uuids=["00001124-0000-1000-8000-00805f9b34fb"],
            ),
        }

    async def is_available(self) -> bool:
        return self._available

    async def status(self) -> AdapterStatus:
        return AdapterStatus(available=self._available, powered=self._powered, backend="fake")

    async def set_power(self, on: bool) -> AdapterStatus:
        self._powered = on
        return await self.status()

    async def list_devices(self, paired_only: bool = False) -> list[BluetoothDevice]:
        devs = list(self._devices.values())
        return [d for d in devs if d.paired] if paired_only else devs

    async def scan(self, duration: int = 8) -> list[BluetoothDevice]:
        return await self.list_devices()

    async def pair(self, address: str) -> BluetoothDevice:
        dev = self._devices.get(address)
        if dev is None:
            raise DeviceNotFoundError(address)
        dev.paired = True
        return dev

    async def connect(self, address: str) -> BluetoothDevice:
        dev = self._devices.get(address)
        if dev is None:
            raise DeviceNotFoundError(address)
        dev.connected = True
        return dev

    async def disconnect(self, address: str) -> BluetoothDevice:
        dev = self._devices.get(address)
        if dev is None:
            raise DeviceNotFoundError(address)
        dev.connected = False
        return dev

    async def trust(self, address: str, trusted: bool = True) -> BluetoothDevice:
        dev = self._devices.get(address)
        if dev is None:
            raise DeviceNotFoundError(address)
        dev.trusted = trusted
        return dev

    async def remove(self, address: str) -> None:
        if address not in self._devices:
            raise DeviceNotFoundError(address)
        del self._devices[address]


@pytest.mark.asyncio
async def test_pipewire_router_switches_default_sink_and_a2dp():
    calls: list[list[str]] = []
    dump_payload = json.dumps(
        [
            {
                "id": 41,
                "type": "PipeWire:Interface:Device",
                "info": {
                    "props": {
                        "media.class": "Audio/Device",
                        "api.bluez5.address": SPEAKER_MAC,
                    },
                    "params": {
                        "Profile": [{"index": 1, "name": "headset-head-unit"}],
                        "EnumProfile": [
                            {"index": 0, "name": "off"},
                            {"index": 2, "name": "a2dp-sink"},
                        ],
                    },
                },
            },
            {
                "id": 77,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {
                        "media.class": "Audio/Sink",
                        "node.name": "bluez_output.AA_BB_CC_DD_EE_FF.1",
                        "node.description": "Studio Speaker",
                        "api.bluez5.address": SPEAKER_MAC,
                    }
                },
            },
        ]
    )

    async def runner(cmd: list[str], **_kwargs):
        calls.append(cmd)
        if cmd[0] == "pw-dump":
            return 0, dump_payload, ""
        if cmd[:2] == ["wpctl", "set-profile"]:
            return 0, "", ""
        if cmd[:2] == ["wpctl", "set-default"]:
            return 0, "", ""
        return 1, "", "unexpected command"

    router = PipeWireAudioRouter(runner=runner)
    routed = await router.route_output(SPEAKER_MAC, retries=1, delay=0)

    assert routed == "bluez_output.AA_BB_CC_DD_EE_FF.1"
    assert ["wpctl", "set-profile", "41", "2"] in calls
    assert ["wpctl", "set-default", "77"] in calls


@pytest.mark.asyncio
async def test_pipewire_router_pactl_fallback():
    calls: list[list[str]] = []

    async def runner(cmd: list[str], **_kwargs):
        calls.append(cmd)
        if cmd[0] == "pw-dump":
            return 1, "", "pw-dump missing"
        if cmd == ["pactl", "list", "short", "sinks"]:
            return 0, "12\tbluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink\tPipeWire\ts16le\n", ""
        if cmd == ["wpctl", "set-default", "12"]:
            return 1, "", "wpctl unavailable"
        if cmd == ["pactl", "set-default-sink", "bluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink"]:
            return 0, "", ""
        return 1, "", ""

    router = PipeWireAudioRouter(runner=runner)
    routed = await router.route_output(SPEAKER_MAC, retries=1, delay=0)
    assert routed == "bluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink"
    assert ["pactl", "set-default-sink", "bluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink"] in calls


@pytest.mark.asyncio
async def test_bluetooth_service_auto_routes_speaker_only():
    calls: list[list[str]] = []
    dump_payload = json.dumps(
        [
            {
                "id": 91,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {
                        "media.class": "Audio/Sink",
                        "node.name": "bluez_output.AA_BB_CC_DD_EE_FF.2",
                        "api.bluez5.address": SPEAKER_MAC,
                    }
                },
            }
        ]
    )

    async def runner(cmd: list[str], **_kwargs):
        calls.append(cmd)
        if cmd[0] == "pw-dump":
            return 0, dump_payload, ""
        if cmd == ["wpctl", "set-default", "91"]:
            return 0, "", ""
        return 1, "", ""

    svc = BluetoothService(
        backend=_FakeBackend(available=True),
        audio_router=PipeWireAudioRouter(runner=runner),
    )

    # Pair + connect speaker -> routes to PipeWire
    speaker = await svc.pair_and_connect(SPEAKER_MAC)
    assert speaker.paired is True
    assert speaker.trusted is True
    assert speaker.connected is True
    assert speaker.audio_routed is True
    assert speaker.audio_sink == "bluez_output.AA_BB_CC_DD_EE_FF.2"

    # Connect HID keyboard -> does NOT invoke PipeWire routing
    calls.clear()
    kb = await svc.connect(KEYBOARD_MAC)
    assert kb.connected is True
    assert kb.audio_routed is False
    assert calls == []


@pytest.mark.asyncio
async def test_bluetooth_service_fallback_and_unavailable():
    primary = _FakeBackend(available=False)
    fallback = _FakeBackend(available=True)
    svc = BluetoothService(backend=primary, fallback_backend=fallback)

    assert await svc.is_available() is True
    assert svc.backend is fallback

    unavail = BluetoothService(backend=_FakeBackend(available=False))
    st = await unavail.status()
    assert st.available is False
    with pytest.raises(BluetoothUnavailableError):
        await unavail.connect(SPEAKER_MAC)


def test_bluetoothctl_parsers():
    show_out = """Controller DC:A6:32:11:22:33 (public)
\tName: atlas-os
\tAlias: Atlas Pi
\tPowered: yes
\tDiscoverable: no
\tPairable: yes
\tDiscovering: no
"""
    st = _parse_bluetoothctl_show(show_out)
    assert st.available is True
    assert st.powered is True
    assert st.address == "DC:A6:32:11:22:33"

    devs = _parse_bluetoothctl_devices("Device AA:BB:CC:DD:EE:FF JBL Speaker\n")
    assert devs == [("AA:BB:CC:DD:EE:FF", "JBL Speaker")]

    info = _parse_bluetoothctl_info(
        SPEAKER_MAC,
        """Device AA:BB:CC:DD:EE:FF (public)
\tName: JBL Speaker
\tAlias: JBL Speaker
\tPaired: yes
\tTrusted: yes
\tBlocked: no
\tConnected: yes
\tClass: 0x00240414
\tIcon: audio-card
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
""",
    )
    assert info.paired is True
    assert info.connected is True
    assert info.is_audio is True


@pytest.mark.asyncio
async def test_system_backend_linux_bluetoothctl_flow():
    async def runner(cmd: list[str], **_kwargs):
        if cmd == ["bluetoothctl", "show"]:
            return 0, "Controller DC:A6:32:11:22:33 (public)\n\tPowered: yes\n", ""
        if cmd == ["bluetoothctl", "devices"]:
            return 0, f"Device {SPEAKER_MAC} Studio Speaker\n", ""
        if cmd == ["bluetoothctl", "info", SPEAKER_MAC]:
            return (
                0,
                f"Device {SPEAKER_MAC} (public)\n\tName: Studio Speaker\n\tPaired: yes\n\tConnected: yes\n\tIcon: audio-card\n",
                "",
            )
        if cmd == ["bluetoothctl", "connect", SPEAKER_MAC]:
            return 0, "Connection successful\n", ""
        return 0, "", ""

    backend = SystemBluetoothBackend(runner=runner, system_name="linux")
    assert await backend.is_available() is True
    devices = await backend.list_devices()
    assert len(devices) == 1
    assert devices[0].is_audio is True
    connected = await backend.connect(SPEAKER_MAC)
    assert connected.connected is True


@pytest.mark.asyncio
async def test_system_backend_real_host_status_does_not_crash():
    """Smoke check on current PC host (real OS query, never mock)."""
    backend = SystemBluetoothBackend()
    status = await backend.status()
    assert status.backend != ""
    assert isinstance(status.available, bool)
    if platform.system().lower() == "windows":
        assert status.backend == "windows-winrt"


@pytest.mark.asyncio
async def test_api_end_to_end_with_bluez_and_pipewire(tmp_path):
    """Full API -> BluetoothService -> BlueZBackend -> PipeWireAudioRouter flow."""
    from httpx import ASGITransport, AsyncClient

    from atlas.api import create_api_app
    from atlas.auth.models import LoginRequest, Role
    from atlas.bluetooth.bluez_backend import BlueZBackend
    from atlas.config.settings import AtlasConfig
    from atlas.runtime.application import AtlasApplication
    from tests.test_bluetooth.test_bluez_backend import FakeBlueZBus

    for sub in ("data", "models", "plugins"):
        (tmp_path / sub).mkdir()
    config = AtlasConfig(
        data_dir=str(tmp_path / "data"),
        models_dir=str(tmp_path / "models"),
        plugins_dir=str(tmp_path / "plugins"),
    )
    api = create_api_app(AtlasApplication(config))
    # Verify create_api_app auto-wired a real BluetoothService instance
    assert isinstance(api.state.bluetooth_service, BluetoothService)

    dump_payload = json.dumps(
        [
            {
                "id": 55,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {
                        "media.class": "Audio/Sink",
                        "node.name": "bluez_output.AA_BB_CC_DD_EE_FF.1",
                        "api.bluez5.address": SPEAKER_MAC,
                    }
                },
            }
        ]
    )

    async def pw_runner(cmd: list[str], **_kwargs):
        if cmd[0] == "pw-dump":
            return 0, dump_payload, ""
        if cmd == ["wpctl", "set-default", "55"]:
            return 0, "", ""
        return 1, "", ""

    api.state.bluetooth_service = BluetoothService(
        backend=BlueZBackend(bus=FakeBlueZBus()),
        audio_router=PipeWireAudioRouter(runner=pw_runner),
    )
    mgr = api.state.local_auth_manager
    mgr.create_user("btadmin", "adminpass123", Role.ADMIN)
    tok = mgr.authenticate(LoginRequest(username="btadmin", password="adminpass123")).access_token

    async with AsyncClient(
        transport=ASGITransport(app=api),
        base_url="http://testserver",
        headers={"Authorization": f"Bearer {tok}"},
    ) as client:
        st = (await client.get("/v1/bluetooth/status")).json()
        assert st["available"] is True
        assert st["backend"] == "bluez"

        paired = (await client.post(f"/v1/bluetooth/devices/{SPEAKER_MAC}/pair")).json()
        assert paired["paired"] is True

        connected = (await client.post(f"/v1/bluetooth/devices/{SPEAKER_MAC}/connect")).json()
        assert connected["connected"] is True
        assert connected["audio_routed"] is True
        assert connected["audio_sink"] == "bluez_output.AA_BB_CC_DD_EE_FF.1"
