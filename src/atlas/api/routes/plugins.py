"""Plugin management, consent, audit, and sandboxed route dispatch for Atlas OS API."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from atlas.api.auth import require_admin_access, require_auth
from atlas.plugins.core import PluginManager
from atlas.plugins.permissions import PermissionDeniedError
from atlas.plugins.runtime import PluginRuntime
from atlas.runtime.application import AtlasApplication

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/plugins", tags=["plugins"])


class ConsentRequest(BaseModel):
    approve: bool
    confirm_dangerous: bool = False
    reason: str = "Denied by administrator"


def get_app(request: Request) -> AtlasApplication:
    return request.app.state.atlas_app


def _get_runtime(request: Request) -> PluginRuntime:
    rt = getattr(request.app.state, "plugin_runtime", None) or getattr(
        request.app.state, "app_runtime", None
    )
    if isinstance(rt, PluginRuntime):
        return rt
    app = request.app.state.atlas_app
    rt = PluginRuntime(plugins_dir=app.config.plugins_dir, data_dir=app.config.data_dir)
    request.app.state.plugin_runtime = rt
    return rt


@router.get("")
async def list_plugins(
    request: Request,
    app: AtlasApplication = Depends(get_app),
    api_key: Any = Depends(require_auth),
) -> dict[str, Any]:
    """List all discovered plugins, Manifest v2 metadata, consent state, and permissions."""
    rt = getattr(request.app.state, "plugin_runtime", None)
    if isinstance(rt, PluginRuntime):
        items = await rt.list_apps()
        return {"count": len(items), "plugins": items}

    pm = PluginManager(plugins_dir=app.config.plugins_dir)
    plugins = pm.discover()
    return {
        "count": len(plugins),
        "plugins": [
            {
                "name": p.manifest.name,
                "version": p.manifest.version,
                "manifest_version": p.manifest.manifest_version,
                "description": p.manifest.description,
                "author": p.manifest.author,
                "enabled": p.enabled,
                "loaded": p.loaded,
                "permissions": p.manifest.permissions,
                "ai_tools": [t.to_dict() for t in p.manifest.ai_tools],
                "api_routes": [r.to_dict() for r in p.manifest.api_routes],
                "ui": p.manifest.ui.to_dict() if p.manifest.ui else None,
                "services": [s.to_dict() for s in p.manifest.services],
                "error": p.error,
            }
            for p in plugins.values()
        ],
    }


@router.get("/audit")
async def plugin_audit_log(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    plugin: str | None = Query(None),
    _admin: Any = Depends(require_admin_access),
) -> dict[str, Any]:
    """Read recent plugin security/tool/helper audit log entries (admin only)."""
    rt = _get_runtime(request)
    entries = rt.audit.read_recent(limit=limit, plugin=plugin)
    return {"count": len(entries), "entries": entries}


@router.post("/{plugin_name}/enable")
async def enable_plugin(
    plugin_name: str,
    request: Request,
    api_key: Any = Depends(require_admin_access),
    app: AtlasApplication = Depends(get_app),
) -> dict[str, Any]:
    """Enable a plugin, queue permission consent if needed, and sync AI tools."""
    rt = _get_runtime(request)
    plugins = rt.discover()
    info = plugins.get(plugin_name)
    if not info or not rt.manager.enable(plugin_name):
        raise HTTPException(status_code=400, detail=f"Failed to enable plugin '{plugin_name}'.")
    needs_consent = rt.consent.needs_consent(info.manifest)
    if needs_consent:
        rt.consent.request_consent(info.manifest, requested_by="enable")
    return {
        "success": True,
        "message": f"Plugin '{plugin_name}' enabled.",
        "needs_consent": needs_consent,
        "ai_tools": [t.name for t in info.manifest.ai_tools],
    }


@router.post("/{plugin_name}/disable")
async def disable_plugin(
    plugin_name: str,
    request: Request,
    api_key: Any = Depends(require_admin_access),
    app: AtlasApplication = Depends(get_app),
) -> dict[str, Any]:
    """Disable a plugin and stop any running sandbox worker."""
    rt = _get_runtime(request)
    rt.discover()
    await rt.processes.stop_plugin(plugin_name)
    ok = rt.manager.disable(plugin_name)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Failed to disable plugin '{plugin_name}'.")
    return {"success": True, "message": f"Plugin '{plugin_name}' disabled."}


@router.post("/{plugin_name}/consent")
async def decide_plugin_consent(
    plugin_name: str,
    body: ConsentRequest,
    request: Request,
    _admin: Any = Depends(require_admin_access),
) -> dict[str, Any]:
    """Approve or deny declared permissions for ``plugin_name`` (admin only)."""
    rt = _get_runtime(request)
    if body.approve:
        try:
            grant = rt.approve_consent(
                plugin_name,
                actor="api_admin",
                confirm_dangerous=body.confirm_dangerous,
            )
            return {"consented": True, "grant": grant}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionDeniedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    rt.deny_consent(plugin_name, actor="api_admin", reason=body.reason)
    return {"consented": False, "plugin": plugin_name}


async def _dispatch_plugin_route_impl(
    plugin_name: str,
    subpath: str,
    request: Request,
    payload: dict[str, Any] | None,
    auth: Any,
) -> dict[str, Any]:
    rt = _get_runtime(request)
    scopes = getattr(auth, "scopes", set())
    is_admin = "admin" in scopes
    try:
        res = await rt.invoke_route(
            plugin_name,
            request.method,
            f"/{subpath.lstrip('/')}",
            payload=payload or dict(request.query_params),
            is_admin=is_admin,
        )
        return {"plugin": plugin_name, "result": res}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/{plugin_name}/routes/{subpath:path}")
async def dispatch_plugin_get_route(
    plugin_name: str,
    subpath: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> dict[str, Any]:
    """Forward a plugin-declared GET route to its isolated sandbox worker process."""
    return await _dispatch_plugin_route_impl(plugin_name, subpath, request, None, auth)


@router.post("/{plugin_name}/routes/{subpath:path}")
async def dispatch_plugin_post_route(
    plugin_name: str,
    subpath: str,
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
    auth: Any = Depends(require_auth),
) -> dict[str, Any]:
    """Forward a plugin-declared POST route to its isolated sandbox worker process."""
    return await _dispatch_plugin_route_impl(plugin_name, subpath, request, payload, auth)
