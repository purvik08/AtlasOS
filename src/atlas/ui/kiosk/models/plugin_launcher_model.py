"""Qt/QML bridge for the Kiosk App Launcher grid, Consent dialog, and AI Confirmation dialog."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from atlas.plugins.permissions import PermissionDeniedError
from atlas.plugins.runtime import PluginRuntime

logger = logging.getLogger(__name__)

_DEFAULT_PLUGINS_DIR = Path(__file__).resolve().parents[4] / "plugins"
_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[4] / "data"


def _run_coro(coro: Any) -> Any:
    """Execute an async runtime coroutine synchronously from Qt UI slots."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class PluginLauncherModel(QObject):
    """Exposes installed plugins, full-screen QML launch, consent prompts, and confirmations."""

    appsChanged = Signal()
    pendingConsentsChanged = Signal()
    pendingConfirmationsChanged = Signal()
    activeAppChanged = Signal()
    statusMessage = Signal(str)
    routeResult = Signal(str, str, str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        plugins_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
        runtime: PluginRuntime | None = None,
        poll_interval_ms: int = 1500,
    ) -> None:
        super().__init__(parent)
        p_dir = Path(plugins_dir or os.environ.get("ATLAS_PLUGINS_DIR", str(_DEFAULT_PLUGINS_DIR)))
        d_dir = Path(data_dir or os.environ.get("ATLAS_DATA_DIR", str(_DEFAULT_DATA_DIR)))
        self._runtime = runtime or PluginRuntime(plugins_dir=p_dir, data_dir=d_dir)
        self._apps: list[dict[str, Any]] = []
        self._pending_consents: list[dict[str, Any]] = []
        self._pending_confirmations: list[dict[str, Any]] = []
        self._active_app: dict[str, Any] = {}
        self._pending_launch_id: str | None = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(poll_interval_ms)
        self._poll_timer.timeout.connect(self.refresh)
        self._poll_timer.start()

        self.refresh()

    @Property("QVariantList", notify=appsChanged)
    def apps(self) -> list[dict[str, Any]]:
        return self._apps

    @Property("QVariantList", notify=pendingConsentsChanged)
    def pendingConsents(self) -> list[dict[str, Any]]:  # noqa: N802
        return self._pending_consents

    @Property("QVariantList", notify=pendingConfirmationsChanged)
    def pendingConfirmations(self) -> list[dict[str, Any]]:  # noqa: N802
        return self._pending_confirmations

    @Property("QVariantMap", notify=activeAppChanged)
    def activeApp(self) -> dict[str, Any]:  # noqa: N802
        return self._active_app

    @Slot()
    def refresh(self) -> None:
        """Refresh installed apps, pending consents, and pending AI confirmations."""
        try:
            apps = _run_coro(self._runtime.list_apps())
        except Exception as exc:
            logger.debug("PluginLauncherModel list_apps failed: %s", exc)
            apps = []
        if apps != self._apps:
            self._apps = apps
            self.appsChanged.emit()

        consents = self._runtime.consent.list_pending()
        if consents != self._pending_consents:
            self._pending_consents = consents
            self.pendingConsentsChanged.emit()

        confirmations = []
        for req in self._runtime.confirmations.list_pending():
            item = req.to_dict()
            item["argumentsJson"] = json.dumps(req.arguments, indent=2, default=str)
            confirmations.append(item)
        if confirmations != self._pending_confirmations:
            self._pending_confirmations = confirmations
            self.pendingConfirmationsChanged.emit()

    @Slot(str)
    def launchApp(self, app_id: str) -> None:  # noqa: N802
        """Launch a plugin app; prompts for permission consent first if needed."""
        try:
            app_rec = _run_coro(self._runtime.launch(app_id, auto_enable=True))
            self._pending_launch_id = None
            if app_rec.get("qml_url"):
                self._active_app = app_rec
                self.activeAppChanged.emit()
            else:
                self.statusMessage.emit(f"Started background plugin '{app_rec.get('name', app_id)}'")
            self.refresh()
        except PermissionDeniedError:
            self._pending_launch_id = app_id
            self.refresh()
        except Exception as exc:
            logger.warning("Failed to launch app '%s': %s", app_id, exc)
            self.statusMessage.emit(f"Launch error: {exc}")

    @Slot()
    def closeApp(self) -> None:  # noqa: N802
        """Close the active full-screen plugin QML app and return to launcher."""
        app_id = self._active_app.get("id")
        self._active_app = {}
        self.activeAppChanged.emit()
        if app_id:
            try:
                _run_coro(self._runtime.stop(str(app_id)))
            except Exception as exc:
                logger.debug("Error stopping app '%s' on close: %s", app_id, exc)
        self.refresh()

    @Slot(str, bool)
    def approveConsent(self, plugin_name: str, confirm_dangerous: bool = False) -> None:  # noqa: N802
        """Grant permission consent from the Kiosk UI dialog."""
        try:
            self._runtime.approve_consent(
                plugin_name,
                actor="kiosk",
                confirm_dangerous=confirm_dangerous,
            )
            self.refresh()
            if self._pending_launch_id == plugin_name:
                self._pending_launch_id = None
                self.launchApp(plugin_name)
        except Exception as exc:
            self.statusMessage.emit(str(exc))
            self.refresh()

    @Slot(str)
    def denyConsent(self, plugin_name: str) -> None:  # noqa: N802
        """Deny permission consent from the Kiosk UI dialog."""
        self._pending_launch_id = None
        self._runtime.deny_consent(plugin_name, actor="kiosk", reason="Denied on kiosk screen")
        self.statusMessage.emit(f"Denied permissions for '{plugin_name}'")
        self.refresh()

    @Slot(str)
    def approveConfirmation(self, confirmation_id: str) -> None:  # noqa: N802
        """Approve a pending high-risk AI action on screen."""
        try:
            self._runtime.confirmations.approve(confirmation_id, actor="kiosk")
            self.statusMessage.emit("High-risk action confirmed")
        except Exception as exc:
            self.statusMessage.emit(str(exc))
        self.refresh()

    @Slot(str)
    def denyConfirmation(self, confirmation_id: str) -> None:  # noqa: N802
        """Deny a pending high-risk AI action on screen."""
        try:
            self._runtime.confirmations.deny(confirmation_id, actor="kiosk", reason="Denied on kiosk screen")
            self.statusMessage.emit("High-risk action denied")
        except Exception as exc:
            self.statusMessage.emit(str(exc))
        self.refresh()

    @Slot(str, str, str, str, str)
    def callRouteAsync(  # noqa: N802
        self,
        request_id: str,
        plugin_id: str,
        method: str,
        path: str,
        payload_json: str = "{}",
    ) -> None:
        """Invoke a plugin-declared route asynchronously inside its sandbox worker."""
        try:
            payload = json.loads(payload_json) if payload_json.strip() else {}
            if not isinstance(payload, dict):
                payload = {}
        except json.JSONDecodeError:
            payload = {}

        def _worker() -> None:
            try:
                res = asyncio.run(
                    self._runtime.invoke_route(
                        plugin_id,
                        method,
                        path,
                        payload=payload,
                        is_admin=True,
                    )
                )
                self.routeResult.emit(request_id, json.dumps(res, default=str), "")
            except Exception as exc:
                self.routeResult.emit(request_id, "{}", str(exc))

        threading.Thread(target=_worker, daemon=True).start()
