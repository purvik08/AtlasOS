"""Separate-process plugin worker host launched by :mod:`atlas.plugins.sandbox`.

Speaks newline-delimited JSON-RPC over stdin/stdout so every plugin runs
in its own OS process rather than inside the Atlas OS API/AI process.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from atlas.helper.daemon import AtlasHelperClient
from atlas.plugins.permissions import Permission, PermissionDeniedError


class PluginWorkerContext:
    """Sandboxed capability bridge exposed to a running out-of-process plugin."""

    def __init__(
        self,
        *,
        plugin_name: str,
        plugin_dir: Path,
        data_dir: Path,
        permissions: set[str],
        helper_endpoint: str | None = None,
    ) -> None:
        self.plugin_name = plugin_name
        self.plugin_dir = plugin_dir
        self.data_dir = data_dir
        self.permissions = set(permissions)
        self.helper_endpoint = helper_endpoint
        self._helper = AtlasHelperClient(helper_endpoint) if helper_endpoint else None

    def has_permission(self, permission: Permission | str) -> bool:
        val = permission.value if isinstance(permission, Permission) else str(permission)
        return val in self.permissions

    def require_permission(self, permission: Permission | str) -> None:
        val = permission.value if isinstance(permission, Permission) else str(permission)
        if val not in self.permissions:
            raise PermissionDeniedError(self.plugin_name, val)

    async def helper_call(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        confirmation_id: str | None = None,
    ) -> dict[str, Any]:
        """Request a privileged machine action via ``atlas-helper``."""
        if self._helper is None:
            return {"ok": False, "error": "atlas-helper endpoint is not configured"}
        return await self._helper.call(
            plugin=self.plugin_name,
            action=action,
            params=params,
            confirmation_id=confirmation_id,
        )


def _load_plugin_instance(plugin_dir: Path, plugin_name: str, entry_point: str) -> Any:
    if ":" in entry_point:
        module_name, class_name = entry_point.split(":", 1)
    else:
        module_name, class_name = entry_point, "Plugin"
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", module_name):
        raise ValueError(f"Unsafe entry_point module: {module_name!r}")
    entry_file = (plugin_dir / f"{module_name}.py").resolve()
    if not entry_file.is_relative_to(plugin_dir.resolve()):
        raise ValueError(f"entry_point escapes plugin directory: {entry_file}")

    if str(plugin_dir) not in sys.path:
        sys.path.insert(0, str(plugin_dir))

    spec = importlib.util.spec_from_file_location(f"atlas_plugin_worker.{plugin_name}.{module_name}", entry_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load plugin module {entry_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    cls = getattr(module, class_name)
    return cls()


async def _call_maybe_async(fn: Any, *args: Any, **kwargs: Any) -> Any:
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return res


async def _dispatch_rpc(
    instance: Any,
    context: PluginWorkerContext,
    req: dict[str, Any],
) -> dict[str, Any]:
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = dict(req.get("params") or {})

    try:
        if method == "ping":
            return {"id": req_id, "ok": True, "result": {"status": "alive", "pid": os.getpid()}}

        if method == "invoke_tool":
            handler_name = str(params.get("handler", params.get("tool", "")))
            args = dict(params.get("arguments") or {})
            if hasattr(instance, "invoke_tool"):
                res = await _call_maybe_async(instance.invoke_tool, handler_name, args, context)
                return {"id": req_id, "ok": True, "result": res}
            fn = getattr(instance, handler_name, None)
            if callable(fn):
                res = await _call_maybe_async(fn, **args)
                return {"id": req_id, "ok": True, "result": res}
            raise AttributeError(f"Tool handler '{handler_name}' not found on plugin '{context.plugin_name}'")

        if method == "handle_route":
            handler_name = str(params.get("handler", ""))
            payload = dict(params.get("payload") or {})
            if hasattr(instance, "handle_route"):
                res = await _call_maybe_async(
                    instance.handle_route,
                    params.get("http_method", "GET"),
                    params.get("path", "/"),
                    payload,
                    context,
                )
                return {"id": req_id, "ok": True, "result": res}
            fn = getattr(instance, handler_name, None)
            if callable(fn):
                res = await _call_maybe_async(fn, **payload)
                return {"id": req_id, "ok": True, "result": res}
            raise AttributeError(f"Route handler '{handler_name}' not found on plugin")

        if method == "shutdown":
            if hasattr(instance, "shutdown"):
                await _call_maybe_async(instance.shutdown)
            return {"id": req_id, "ok": True, "result": {"stopped": True}}

        return {"id": req_id, "ok": False, "error": f"Unknown RPC method: {method}"}
    except Exception as exc:
        return {"id": req_id, "ok": False, "error": str(exc)}


def _prepare_worker_context(args: argparse.Namespace) -> tuple[Path, PluginWorkerContext]:
    plugin_dir = Path(args.plugin_dir)
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    perms = set(json.loads(args.permissions_json or "[]"))
    context = PluginWorkerContext(
        plugin_name=args.plugin_name,
        plugin_dir=plugin_dir,
        data_dir=data_dir,
        permissions=perms,
        helper_endpoint=args.helper_endpoint or None,
    )
    return plugin_dir, context


async def _worker_loop(args: argparse.Namespace) -> int:
    plugin_dir, context = _prepare_worker_context(args)

    instance = _load_plugin_instance(plugin_dir, args.plugin_name, args.entry_point)
    if hasattr(instance, "initialize"):
        await _call_maybe_async(instance.initialize, context)

    # Emit ready banner on stdout
    sys.stdout.write(json.dumps({"event": "ready", "plugin": args.plugin_name, "pid": os.getpid()}) + "\n")
    sys.stdout.flush()

    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = await _dispatch_rpc(instance, context, req)
        sys.stdout.write(json.dumps(resp, default=str) + "\n")
        sys.stdout.flush()
        if req.get("method") == "shutdown":
            break
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Atlas OS isolated plugin worker")
    parser.add_argument("--plugin-name", required=True)
    parser.add_argument("--plugin-dir", required=True)
    parser.add_argument("--entry-point", default="main:Plugin")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--permissions-json", default="[]")
    parser.add_argument("--helper-endpoint", default="")
    args = parser.parse_args(argv)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(_worker_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())
