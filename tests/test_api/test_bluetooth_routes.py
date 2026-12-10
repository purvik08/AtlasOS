"""Tests for the /v1/bluetooth and /v1/apps routes using fake services."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from httpx import ASGITransport, AsyncClient

from atlas.api import create_api_app
from atlas.auth.models import LoginRequest, Role
from atlas.bluetooth.errors import (
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)
from atlas.config.settings import AtlasConfig
from atlas.runtime.application import AtlasApplication

ADDR = "AA:BB:CC:DD:EE:FF"


@dataclass
class _Obj:
    data: dict

    def to_dict(self) -> dict:
        return dict(self.data)


class FakeBluetooth:
    def __init__(self) -> None:
        self.powered = True

    async def status(self):
        return _Obj({"available": True, "powered": self.powered})

    async def set_power(self, on):
        self.powered = on
        return _Obj({"available": True, "powered": on})

    async def list_devices(self, paired_only=False):
        return [_Obj({"address": ADDR, "name": "Speaker", "paired": True})]

    async def scan(self, duration):
        return [_Obj({"address": ADDR, "name": "Speaker", "paired": False})]

    async def pair(self, addr):
        return _Obj({"address": addr, "paired": True})

    async def connect(self, addr):
        if addr == "00:00:00:00:00:01":
            raise DeviceNotFoundError("unknown device")
        if addr == "00:00:00:00:00:02":
            raise BluetoothOperationError("connection refused")
        if addr == "00:00:00:00:00:03":
            raise BluetoothUnavailableError("no adapter")
        return _Obj({"address": addr, "connected": True})

    async def disconnect(self, addr):
        return _Obj({"address": addr, "connected": False})

    async def trust(self, addr):
        return _Obj({"address": addr, "trusted": True})

    async def remove(self, addr):
        return None


class FakeRuntime:
    async def list_apps(self):
        return [{"id": "spotify", "name": "Spotify", "running": False}]

    async def get_app(self, app_id):
        return {"id": "spotify", "name": "Spotify", "running": False} if app_id == "spotify" else None

    async def launch(self, app_id):
        return {"id": app_id, "running": True}

    async def stop(self, app_id):
        return {"id": app_id, "running": False}


@pytest.fixture
def fastapi_app(tmp_path):
    for sub in ("data", "models", "plugins"):
        (tmp_path / sub).mkdir()
    config = AtlasConfig(
        data_dir=str(tmp_path / "data"),
        models_dir=str(tmp_path / "models"),
        plugins_dir=str(tmp_path / "plugins"),
    )
    api = create_api_app(AtlasApplication(config))
    api.state.bluetooth_service = FakeBluetooth()
    api.state.app_runtime = FakeRuntime()
    mgr = api.state.local_auth_manager
    mgr.create_user("btadmin", "adminpass123", Role.ADMIN)
    mgr.create_user("btuser", "userpass1234", Role.USER)
    return api


@pytest.fixture
async def client(fastapi_app):
    tok = fastapi_app.state.local_auth_manager.authenticate(
        LoginRequest(username="btadmin", password="adminpass123")
    ).access_token
    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {tok}"},
    ) as ac:
        yield ac


async def test_status_and_power(client):
    assert (await client.get("/v1/bluetooth/status")).json()["powered"] is True
    r = await client.post("/v1/bluetooth/power", json={"on": False})
    assert r.status_code == 200 and r.json()["powered"] is False


async def test_devices_and_scan(client):
    assert (await client.get("/v1/bluetooth/devices")).json()["count"] == 1
    assert (await client.post("/v1/bluetooth/scan", json={"duration": 5})).status_code == 200
    assert (await client.post("/v1/bluetooth/scan", json={"duration": 99})).status_code == 422


async def test_device_actions(client):
    for action in ("pair", "connect", "disconnect", "trust"):
        r = await client.post(f"/v1/bluetooth/devices/{ADDR}/{action}")
        assert r.status_code == 200, action
    assert (await client.delete(f"/v1/bluetooth/devices/{ADDR}")).json() == {"removed": ADDR}


async def test_error_mapping(client):
    assert (await client.post("/v1/bluetooth/devices/00:00:00:00:00:01/connect")).status_code == 404
    assert (await client.post("/v1/bluetooth/devices/00:00:00:00:00:02/connect")).status_code == 409
    assert (await client.post("/v1/bluetooth/devices/00:00:00:00:00:03/connect")).status_code == 503
    assert (await client.post("/v1/bluetooth/devices/not-a-mac/connect")).status_code == 422


async def test_service_missing_returns_503(fastapi_app, client):
    del fastapi_app.state.bluetooth_service
    assert (await client.get("/v1/bluetooth/status")).status_code == 503


async def test_apps_routes(client, fastapi_app):
    assert (await client.get("/v1/apps")).json()["count"] == 1
    assert (await client.post("/v1/apps/spotify/launch")).json()["running"] is True
    assert (await client.post("/v1/apps/spotify/stop")).json()["running"] is False
    assert (await client.get("/v1/apps/nope")).status_code == 404
    del fastapi_app.state.app_runtime
    assert (await client.get("/v1/apps")).status_code == 503


async def test_bluetooth_and_apps_rbac_enforced(fastapi_app):
    user_tok = fastapi_app.state.local_auth_manager.authenticate(
        LoginRequest(username="btuser", password="userpass1234")
    ).access_token
    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://test",
    ) as anon:
        assert (await anon.get("/v1/bluetooth/status")).status_code == 401
        assert (await anon.get("/v1/apps")).status_code == 401

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {user_tok}"},
    ) as user_client:
        assert (await user_client.get("/v1/bluetooth/status")).status_code == 200
        assert (await user_client.get("/v1/apps")).status_code == 200
        assert (await user_client.post("/v1/bluetooth/power", json={"on": False})).status_code == 403
        assert (await user_client.post(f"/v1/bluetooth/devices/{ADDR}/connect")).status_code == 403
        assert (await user_client.post("/v1/apps/spotify/launch")).status_code == 403
