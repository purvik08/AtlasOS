"""Atlas OS REST + WebSocket API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

API_PREFIX = "/v1"


def _wire_composition_root(atlas_app: Any, config: Any, data_dir: str) -> None:
    """Ensure core subsystems are registered on real DependencyContainer instances (N-05)."""
    from atlas.runtime.container import DependencyContainer

    container = getattr(atlas_app, "container", None)
    if not isinstance(container, DependencyContainer):
        return

    if not container.is_registered("config") and config is not None:
        container.register_instance("config", config)
    for attr, key in (
        ("health_monitor", "health_monitor"),
        ("heartbeat", "heartbeat_service"),
        ("tasks", "task_manager"),
        ("registry", "service_registry"),
        ("_lifecycle", "lifecycle_manager"),
    ):
        if not container.is_registered(key) and hasattr(atlas_app, attr):
            container.register_instance(key, getattr(atlas_app, attr))

    if not container.is_registered("ai_manager") and config is not None:
        from atlas.ai.manager import AIManager
        container.register_instance("ai_manager", AIManager(config))

    if not container.is_registered("memory_service"):
        from atlas.memory import MemoryService
        mem_dir = Path(data_dir)
        mem_dir.mkdir(parents=True, exist_ok=True)
        container.register_instance("memory_service", MemoryService(persist_path=mem_dir / "memories.json"))

    if not container.is_registered("rag_service"):
        from atlas.rag.service import RAGService
        container.register_instance("rag_service", RAGService(data_dir=data_dir))

    if not container.is_registered("voice_manager"):
        from atlas.voice.core import VoiceManager
        container.register_instance("voice_manager", VoiceManager())

    if not container.is_registered("bluetooth_service"):
        from atlas.bluetooth import BluetoothService
        container.register_instance("bluetooth_service", BluetoothService())

    if not container.is_registered("plugin_runtime"):
        from atlas.plugins.runtime import PluginRuntime
        plugins_dir = getattr(config, "plugins_dir", "./plugins") if config is not None else "./plugins"
        container.register_instance(
            "plugin_runtime",
            PluginRuntime(plugins_dir=plugins_dir, data_dir=data_dir),
        )


def create_api_app(atlas_app: Any, *, data_dir: str | None = None) -> FastAPI:
    """Build the FastAPI application, wire security middleware, and mount routers under ``/v1``."""
    from atlas.api import routes as r
    from atlas.api.auth import AuthManager, require_auth, set_auth_manager
    from atlas.auth.manager import LocalAuthManager

    config = getattr(atlas_app, "config", None)
    data = data_dir or str(getattr(config, "data_dir", "./data"))
    api_cfg = getattr(config, "api", None)
    cors_origins: list[str] = list(
        getattr(api_cfg, "cors_origins", ["http://localhost:8000", "http://127.0.0.1:8000"])
    )
    max_body_bytes: int = int(getattr(api_cfg, "max_body_bytes", 1_048_576))
    tls_enabled: bool = bool(getattr(api_cfg, "tls_enabled", False))

    _wire_composition_root(atlas_app, config, data)

    app = FastAPI(title="Atlas OS API", version="0.1.0")
    app.state.atlas_app = atlas_app
    app.state.local_auth_manager = LocalAuthManager(data)

    bt_svc = getattr(atlas_app, "bluetooth_service", None)
    if bt_svc is None:
        container = getattr(atlas_app, "container", None)
        if container is not None and hasattr(container, "is_registered") and container.is_registered("bluetooth_service"):
            bt_svc = container.resolve("bluetooth_service")
        else:
            from atlas.bluetooth import BluetoothService
            bt_svc = BluetoothService()
    app.state.bluetooth_service = bt_svc

    plugin_rt = getattr(atlas_app, "plugin_runtime", None)
    if plugin_rt is None:
        container = getattr(atlas_app, "container", None)
        if container is not None and hasattr(container, "is_registered") and container.is_registered("plugin_runtime"):
            plugin_rt = container.resolve("plugin_runtime")
        else:
            from atlas.plugins.runtime import PluginRuntime
            plugins_dir = getattr(config, "plugins_dir", "./plugins") if config is not None else "./plugins"
            plugin_rt = PluginRuntime(plugins_dir=plugins_dir, data_dir=data)
    app.state.plugin_runtime = plugin_rt
    app.state.app_runtime = plugin_rt
    if config is not None:
        api_keys = AuthManager(config)
        app.state.auth_manager = api_keys
        set_auth_manager(api_keys)

    # Explicit CORS policy (N-04)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    # Security headers + request size cap middleware (N-04)
    class _SecurityAndLimitMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next: Any) -> Any:
            if request.method in {"POST", "PUT", "PATCH"}:
                content_length = request.headers.get("content-length")
                if content_length is not None:
                    try:
                        if int(content_length) > max_body_bytes:
                            return JSONResponse(
                                {"detail": "Request body exceeds configured limit"},
                                status_code=413,
                            )
                    except ValueError:
                        return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)

            response = await call_next(request)
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'"
            )
            if tls_enabled or request.url.scheme == "https":
                response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            return response

    app.add_middleware(_SecurityAndLimitMiddleware)

    web_index = Path(__file__).parent / "web" / "index.html"

    @app.get("/", include_in_schema=False, response_model=None)
    async def root(request: Request) -> HTMLResponse | JSONResponse:
        if "text/html" in request.headers.get("accept", "") and web_index.exists():
            return HTMLResponse(web_index.read_text(encoding="utf-8"))
        return JSONResponse({"name": "Atlas OS", "api": API_PREFIX, "docs": "/docs"})

    @app.get("/ui", include_in_schema=False, response_model=None)
    async def web_ui() -> HTMLResponse | JSONResponse:
        if web_index.exists():
            return HTMLResponse(web_index.read_text(encoding="utf-8"))
        return JSONResponse({"detail": "web UI not installed"}, status_code=404)

    # Public/self-authenticating routers (health/ready/login are public inside these)
    app.include_router(r.auth_router, prefix=API_PREFIX)
    app.include_router(r.system_router, prefix=API_PREFIX)
    app.include_router(r.terminal_router, prefix=API_PREFIX)

    # Router-level default auth dependency so no route can ever be left open accidentally (C-02/N-05)
    auth_deps = [Depends(require_auth)]
    for name in (
        "models_router",
        "providers_router",
        "chat_router",
        "openai_router",
        "sessions_router",
        "network_router",
        "voice_router",
        "memory_router",
        "plugins_router",
        "rag_router",
        "bluetooth_router",
        "apps_router",
        "confirmations_router",
    ):
        app.include_router(getattr(r, name), prefix=API_PREFIX, dependencies=auth_deps)

    web_dir = Path(__file__).parent / "web"
    if (web_dir / "index.html").exists():
        from fastapi.staticfiles import StaticFiles
        app.mount("/console", StaticFiles(directory=web_dir, html=True), name="console")

    return app


__all__ = ["API_PREFIX", "create_api_app"]
