"""Bluetooth routes for Atlas OS API (hardened with fail-closed auth & RBAC)."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel

from atlas.api.auth import require_admin_access, require_auth
from atlas.bluetooth.errors import (
    BluetoothError,
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)

router = APIRouter(prefix="/bluetooth", tags=["bluetooth"])

_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

Address = Annotated[str, Path(description="Device MAC address, e.g. AA:BB:CC:DD:EE:FF")]


class PowerRequest(BaseModel):
    on: bool


class ScanRequest(BaseModel):
    duration: int = 8


def get_service(request: Request) -> Any:
    service = getattr(request.app.state, "bluetooth_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Bluetooth service is not available")
    return service


def _check_address(address: str) -> str:
    if not _MAC_RE.match(address):
        raise HTTPException(status_code=422, detail="Invalid Bluetooth address")
    return address.upper()


async def _run(coro: Any) -> Any:
    """Await a service call and translate Bluetooth errors to HTTP errors."""
    try:
        return await coro
    except BluetoothUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except DeviceNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BluetoothOperationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BluetoothError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _devices(items: list[Any]) -> dict[str, Any]:
    return {"count": len(items), "devices": [d.to_dict() for d in items]}


@router.get("/status")
async def bluetooth_status(
    _auth: Any = Depends(require_auth),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Adapter state: availability, power and discoverability."""
    return dict((await _run(service.status())).to_dict())


@router.post("/power")
async def set_power(
    body: PowerRequest,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Turn the Bluetooth adapter on or off (admin only)."""
    return dict((await _run(service.set_power(body.on))).to_dict())


@router.get("/devices")
async def list_devices(
    paired_only: bool = Query(False),
    _auth: Any = Depends(require_auth),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Known devices (paired and recently discovered)."""
    return _devices(await _run(service.list_devices(paired_only=paired_only)))


@router.post("/scan")
async def scan(
    body: ScanRequest | None = None,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Scan for nearby devices for 1-30 seconds (admin only)."""
    duration = body.duration if body else 8
    if not 1 <= duration <= 30:
        raise HTTPException(status_code=422, detail="duration must be between 1 and 30")
    return _devices(await _run(service.scan(duration)))


@router.post("/devices/{address}/pair")
async def pair_device(
    address: Address,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    return dict((await _run(service.pair(_check_address(address)))).to_dict())


@router.post("/devices/{address}/connect")
async def connect_device(
    address: Address,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    return dict((await _run(service.connect(_check_address(address)))).to_dict())


@router.post("/devices/{address}/disconnect")
async def disconnect_device(
    address: Address,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    return dict((await _run(service.disconnect(_check_address(address)))).to_dict())


@router.post("/devices/{address}/trust")
async def trust_device(
    address: Address,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Mark a device trusted so it can reconnect automatically (admin only)."""
    return dict((await _run(service.trust(_check_address(address)))).to_dict())


@router.delete("/devices/{address}")
async def remove_device(
    address: Address,
    _admin: Any = Depends(require_admin_access),
    service: Any = Depends(get_service),
) -> dict[str, Any]:
    """Unpair and forget a device (admin only)."""
    await _run(service.remove(_check_address(address)))
    return {"removed": address.upper()}
