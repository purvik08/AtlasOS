"""App launcher routes for Atlas OS API (hardened with fail-closed auth & RBAC)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from atlas.api.auth import require_admin_access, require_auth
from atlas.plugins.permissions import PermissionDeniedError

router = APIRouter(prefix="/apps", tags=["apps"])


def get_runtime(request: Request) -> Any:
    runtime = getattr(request.app.state, "app_runtime", None)
    if runtime is None:
        raise HTTPException(status_code=503, detail="App runtime is not available")
    return runtime


@router.get("")
async def list_apps(
    _auth: Any = Depends(require_auth),
    runtime: Any = Depends(get_runtime),
) -> dict[str, Any]:
    """Installed apps with name, icon, running state and AI tools."""
    apps = await runtime.list_apps()
    return {"count": len(apps), "apps": apps}


@router.get("/{app_id}")
async def get_app(
    app_id: str,
    _auth: Any = Depends(require_auth),
    runtime: Any = Depends(get_runtime),
) -> dict[str, Any]:
    found = await runtime.get_app(app_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"App '{app_id}' not found")
    return dict(found)


@router.post("/{app_id}/launch")
async def launch_app(
    app_id: str,
    _admin: Any = Depends(require_admin_access),
    runtime: Any = Depends(get_runtime),
) -> dict[str, Any]:
    if await runtime.get_app(app_id) is None:
        raise HTTPException(status_code=404, detail=f"App '{app_id}' not found")
    try:
        return dict(await runtime.launch(app_id))
    except PermissionDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{app_id}/stop")
async def stop_app(
    app_id: str,
    _admin: Any = Depends(require_admin_access),
    runtime: Any = Depends(get_runtime),
) -> dict[str, Any]:
    if await runtime.get_app(app_id) is None:
        raise HTTPException(status_code=404, detail=f"App '{app_id}' not found")
    return dict(await runtime.stop(app_id))
