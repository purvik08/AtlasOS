"""Comprehensive tests for Phase 3 Plugin Platform.

Covers:
1. Manifest v2 parsing & path traversal validation
2. Permission consent (including dangerous `shell` gating) & JSONL audit log
3. Out-of-process worker sandbox (PID isolation, env secret stripping, systemd spec)
4. `atlas-helper` socket daemon & policy enforcement (no raw root shell by default)
5. AI tool auto-registration + high-risk on-screen confirmation enforcement
6. API endpoints (`/v1/apps`, `/v1/plugins`, `/v1/confirmations`, `/v1/plugins/audit`)
7. Kiosk `PluginLauncherModel` + full `Main.qml` load in offscreen PySide6
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from atlas.ai.os_ai import AtlasOSAI
from atlas.ai.tools import create_default_tool_registry
from atlas.api import create_api_app
from atlas.auth.models import LoginRequest, Role
from atlas.config.settings import AtlasConfig
from atlas.helper.daemon import AtlasHelperClient, AtlasHelperDaemon
from atlas.helper.policy import HelperPolicy
from atlas.plugins.manifest import PluginManifest
from atlas.plugins.permissions import PermissionDeniedError
from atlas.plugins.runtime import PluginRuntime
from atlas.plugins.sandbox import build_systemd_run_args, generate_systemd_unit
from atlas.runtime.application import AtlasApplication


def _create_sample_plugin(
    plugins_dir: Path,
    *,
    name: str = "smart-lamp",
    permissions: list[str] | None = None,
    with_ui: bool = True,
) -> Path:
    pdir = plugins_dir / name
    (pdir / "ui").mkdir(parents=True, exist_ok=True)
    perms = ["network", "gpio", "ui.overlay"] if permissions is None else permissions

    manifest = {
        "manifest_version": 2,
        "name": name,
        "version": "1.2.0",
        "description": "Smart Desk Lamp controller",
        "author": "Test Author",
        "entry_point": "main:Plugin",
        "permissions": perms,
        "ui": {
            "name": "Smart Lamp",
            "icon": "\U0001F4A1",
            "qml_entry": "ui/Main.qml",
            "fullscreen": True,
        }
        if with_ui
        else None,
        "ai_tools": [
            {
                "name": f"{name.replace('-', '_')}_pid",
                "description": "Report plugin worker PID and env check",
                "handler": "get_worker_info",
                "permission_level": "read_only",
                "trigger_phrases": ["check lamp worker", "lamp status"],
                "parameters": [],
            },
            {
                "name": f"{name.replace('-', '_')}_toggle",
                "description": "Toggle smart lamp power (high risk / hardware)",
                "handler": "toggle_lamp",
                "permission_level": "confirmation",
                "parameters": [
                    {
                        "name": "on",
                        "type": "boolean",
                        "description": "Lamp power state",
                        "required": True,
                    }
                ],
            },
        ],
        "api_routes": [
            {
                "method": "GET",
                "path": "/state",
                "handler": "get_state",
                "description": "Current lamp state",
                "auth": "user",
            },
            {
                "method": "POST",
                "path": "/admin-reset",
                "handler": "admin_reset",
                "description": "Reset lamp calibration",
                "auth": "admin",
            },
        ],
        "services": [
            {
                "name": "lamp-sync",
                "entry": "main:Plugin",
                "auto_start": True,
            }
        ],
    }
    if manifest["ui"] is None:
        del manifest["ui"]

    (pdir / "atlas-plugin.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )
    (pdir / "main.py").write_text(
        '''from __future__ import annotations
import os

class Plugin:
    def __init__(self) -> None:
        self.ctx = None
        self.on = False

    async def initialize(self, context=None) -> None:
        self.ctx = context

    async def get_worker_info(self) -> dict:
        return {
            "pid": os.getpid(),
            "plugin": self.ctx.plugin_name,
            "leaked_secret": os.environ.get("ATLAS_HOST_SECRET"),
            "state": self.on,
        }

    async def toggle_lamp(self, on: bool = True) -> dict:
        self.on = bool(on)
        return {"on": self.on, "pid": os.getpid()}

    async def get_state(self) -> dict:
        return {"on": self.on}

    async def admin_reset(self) -> dict:
        self.on = False
        return {"reset": True}

    async def shutdown(self) -> None:
        return None
''',
        encoding="utf-8",
    )
    if with_ui:
        (pdir / "ui" / "Main.qml").write_text(
            '''import QtQuick
Rectangle {
    anchors.fill: parent
    color: "#0A0E17"
    Text { anchors.centerIn: parent; text: "Smart Lamp"; color: "#FFFFFF" }
}
''',
            encoding="utf-8",
        )
    return pdir


def test_manifest_v2_parsing_and_traversal_guards(tmp_path):
    pdir = _create_sample_plugin(tmp_path / "plugins")
    m = PluginManifest.from_yaml(pdir / "atlas-plugin.yaml")
    assert m.manifest_version == 2
    assert m.ui is not None and m.ui.name == "Smart Lamp"
    assert len(m.ai_tools) == 2
    assert len(m.api_routes) == 2
    assert len(m.services) == 1

    with pytest.raises(ValueError):
        PluginManifest.from_dict(
            {
                "manifest_version": 2,
                "name": "bad-ui",
                "version": "1.0.0",
                "ui": {"name": "Bad", "qml_entry": "../escape.qml"},
            }
        )


def test_consent_dangerous_shell_and_audit_log(tmp_path):
    plugins_dir = tmp_path / "plugins"
    data_dir = tmp_path / "data"
    pdir = _create_sample_plugin(plugins_dir, name="shell-tester", permissions=["shell", "gpio"])

    rt = PluginRuntime(plugins_dir=plugins_dir, data_dir=data_dir)
    rt.discover()
    rt.manager.enable("shell-tester")
    manifest = PluginManifest.from_yaml(pdir / "atlas-plugin.yaml")

    assert rt.consent.needs_consent(manifest) is True
    # Attempting to approve dangerous `shell` without confirm_dangerous=True must fail
    with pytest.raises(PermissionDeniedError):
        rt.approve_consent("shell-tester", actor="kiosk", confirm_dangerous=False)

    # Approving with explicit confirm_dangerous=True succeeds and logs to audit
    grant = rt.approve_consent("shell-tester", actor="kiosk", confirm_dangerous=True)
    assert "shell" in grant["permissions"]
    assert rt.consent.is_consented(manifest) is True

    events = [e["event"] for e in rt.audit.read_recent(limit=20, plugin="shell-tester")]
    assert "consent.denied" in events
    assert "consent.granted" in events


@pytest.mark.asyncio
async def test_out_of_process_sandbox_isolation_and_systemd_args(tmp_path, monkeypatch):
    plugins_dir = tmp_path / "plugins"
    data_dir = tmp_path / "data"
    _create_sample_plugin(plugins_dir, name="smart-lamp")

    # Simulate sensitive host env var that MUST NOT leak to plugin worker
    monkeypatch.setenv("ATLAS_HOST_SECRET", "top-secret-api-key")

    rt = PluginRuntime(plugins_dir=plugins_dir, data_dir=data_dir)
    rt.discover()
    rt.manager.enable("smart-lamp")
    rt.approve_consent("smart-lamp", actor="test")

    app = await rt.launch("smart-lamp")
    try:
        assert app["running"] is True
        assert app["pid"] != os.getpid()

        info = await rt.invoke_tool("smart-lamp", "get_worker_info", {})
        assert info["pid"] == app["pid"]
        assert info["pid"] != os.getpid()
        assert info["leaked_secret"] is None
    finally:
        await rt.stop("smart-lamp")

    # Verify systemd sandboxing directives
    args = build_systemd_run_args(
        plugin_name="smart-lamp",
        plugin_data_dir=data_dir / "plugin_data" / "smart-lamp",
        permissions=["gpio"],
        worker_cmd=["python", "-m", "atlas.plugins.worker"],
    )
    assert "NoNewPrivileges=yes" in args
    assert "ProtectSystem=strict" in args
    assert "RestrictAddressFamilies=AF_UNIX" in args

    manifest = PluginManifest.from_yaml(plugins_dir / "smart-lamp" / "atlas-plugin.yaml")
    unit = generate_systemd_unit(
        plugin_name="smart-lamp",
        plugin_dir=plugins_dir / "smart-lamp",
        plugin_data_dir=data_dir / "plugin_data" / "smart-lamp",
        manifest=manifest,
    )
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in unit


@pytest.mark.asyncio
async def test_atlas_helper_daemon_policy_gpio_services_and_no_raw_shell(tmp_path):
    data_dir = tmp_path / "data"
    cmds: list[list[str]] = []

    async def fake_runner(cmd: list[str], **_kwargs):
        cmds.append(cmd)
        if cmd[0] == "gpioget":
            return 0, "1\n", ""
        if cmd[0] == "gpioset":
            return 0, "", ""
        if cmd[0] == "systemctl":
            return 0, "active\n", ""
        if cmd[-2:] == ["-c", "echo ok"]:
            return 0, "ok\n", ""
        return 0, "", ""

    perms = {"hw-plugin": {"gpio", "services"}}
    daemon = AtlasHelperDaemon(
        endpoint="tcp://127.0.0.1:0",
        data_dir=data_dir,
        policy=HelperPolicy(allow_shell=False),
        permission_resolver=lambda p: perms.get(p, set()),
        runner=fake_runner,
    )
    endpoint = await daemon.start()
    client = AtlasHelperClient(endpoint)
    try:
        # 1. Consented GPIO read & write allowed
        r1 = await client.call(plugin="hw-plugin", action="gpio.write", params={"pin": 17, "value": 1})
        assert r1["ok"] is True
        assert ["gpioset", "gpiochip0", "17=1"] in cmds

        # 2. Invalid GPIO pin rejected by policy
        r2 = await client.call(plugin="hw-plugin", action="gpio.write", params={"pin": 99, "value": 1})
        assert r2["ok"] is False

        # 3. Protected service cannot be touched
        r3 = await client.call(plugin="hw-plugin", action="service.control", params={"unit": "ssh.service", "verb": "stop"})
        assert r3["ok"] is False

        # 4. Raw shell disabled by default even if plugin asks
        r4 = await client.call(plugin="hw-plugin", action="shell.exec", params={"command": "id"})
        assert r4["ok"] is False
        assert "disabled by policy" in r4["error"].lower()

        # 5. Even when allow_shell=True AND "shell" is granted, requires explicit confirmation token
        perms["hw-plugin"].add("shell")
        daemon.policy.allow_shell = True
        r5 = await client.call(plugin="hw-plugin", action="shell.exec", params={"command": "echo ok"})
        assert r5["ok"] is False
        assert r5["requires_confirmation"] is True
        cid = r5["confirmation_id"]

        daemon.confirmations.approve(cid, actor="kiosk")
        r6 = await client.call(
            plugin="hw-plugin",
            action="shell.exec",
            params={"command": "echo ok"},
            confirmation_id=cid,
        )
        assert r6["ok"] is True
        assert r6["data"]["stdout"].strip() == "ok"

        # Single-use confirmation cannot be replayed
        r7 = await client.call(
            plugin="hw-plugin",
            action="shell.exec",
            params={"command": "echo ok"},
            confirmation_id=cid,
        )
        assert r7["ok"] is False
    finally:
        await daemon.stop()


@pytest.mark.asyncio
async def test_ai_auto_registration_and_on_screen_confirmation(tmp_path):
    plugins_dir = tmp_path / "plugins"
    data_dir = tmp_path / "data"
    _create_sample_plugin(plugins_dir, name="smart-lamp")

    rt = PluginRuntime(plugins_dir=plugins_dir, data_dir=data_dir)
    rt.discover()
    rt.manager.enable("smart-lamp")
    rt.approve_consent("smart-lamp", actor="kiosk")

    registry = create_default_tool_registry(plugin_runtime=rt)
    assert registry.get("smart_lamp_pid") is not None
    assert registry.get("smart_lamp_toggle") is not None

    os_ai = AtlasOSAI(tool_registry=registry, plugin_runtime=rt)
    try:
        # Read-only plugin tool runs via AI intent directly inside isolated subprocess
        r_info = await os_ai.process_message("please check lamp worker")
        assert r_info.tool_used == "smart_lamp_pid"

        # High-risk confirmation tool blocks until on-screen approval
        r_high = await registry.execute("smart_lamp_toggle", on=True)
        assert r_high.success is False
        assert r_high.data["confirmation_required"] is True
        cid = r_high.data["confirmation_id"]
        assert len(rt.confirmations.list_pending()) == 1

        # Approve on screen -> now tool executes in sandbox
        rt.confirmations.approve(cid, actor="kiosk")
        r_ok = await registry.execute("smart_lamp_toggle", on=True, _confirmation_id=cid)
        assert r_ok.success is True
        assert r_ok.data["on"] is True
    finally:
        await rt.processes.stop_all()


@pytest.mark.asyncio
async def test_api_apps_consent_confirmations_and_plugin_routes(tmp_path):
    plugins_dir = tmp_path / "plugins"
    data_dir = tmp_path / "data"
    models_dir = tmp_path / "models"
    models_dir.mkdir(parents=True)
    _create_sample_plugin(plugins_dir, name="smart-lamp")

    config = AtlasConfig(
        data_dir=str(data_dir),
        models_dir=str(models_dir),
        plugins_dir=str(plugins_dir),
    )
    api = create_api_app(AtlasApplication(config), data_dir=str(data_dir))
    mgr = api.state.local_auth_manager
    mgr.create_user("adm", "adminpass123", Role.ADMIN)
    mgr.create_user("usr", "userpass1234", Role.USER)
    adm_tok = mgr.authenticate(LoginRequest(username="adm", password="adminpass123")).access_token
    usr_tok = mgr.authenticate(LoginRequest(username="usr", password="userpass1234")).access_token

    try:
        async with AsyncClient(
            transport=ASGITransport(app=api),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {adm_tok}"},
        ) as admin_c, AsyncClient(
            transport=ASGITransport(app=api),
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {usr_tok}"},
        ) as user_c:
            # List apps shows smart-lamp
            apps_res = (await user_c.get("/v1/apps")).json()
            assert apps_res["count"] == 1
            assert apps_res["apps"][0]["id"] == "smart-lamp"
            assert apps_res["apps"][0]["needs_consent"] is True

            # Enable plugin -> triggers pending consent
            en = (await admin_c.post("/v1/plugins/smart-lamp/enable")).json()
            assert en["needs_consent"] is True

            # Launching before consent returns 403
            assert (await admin_c.post("/v1/apps/smart-lamp/launch")).status_code == 403

            # Approve consent
            c_res = await admin_c.post(
                "/v1/plugins/smart-lamp/consent",
                json={"approve": True, "confirm_dangerous": False},
            )
            assert c_res.status_code == 200
            assert c_res.json()["consented"] is True

            # Launch app -> starts sandbox process
            launch_res = await admin_c.post("/v1/apps/smart-lamp/launch")
            assert launch_res.status_code == 200
            assert launch_res.json()["running"] is True

            # Plugin declared user route works; admin route enforces RBAC
            state_res = await user_c.get("/v1/plugins/smart-lamp/routes/state")
            assert state_res.status_code == 200
            assert state_res.json()["result"]["on"] is False
            assert (await user_c.post("/v1/plugins/smart-lamp/routes/admin-reset")).status_code == 403
            assert (await admin_c.post("/v1/plugins/smart-lamp/routes/admin-reset")).status_code == 200

            # Confirmations endpoint works
            rt: PluginRuntime = api.state.plugin_runtime
            pending = rt.confirmations.create_request(
                tool_name="smart_lamp_toggle",
                plugin_name="smart-lamp",
                arguments={"on": True},
            )
            listed = (await user_c.get("/v1/confirmations")).json()
            assert len(listed["confirmations"]) == 1
            assert (await user_c.post(f"/v1/confirmations/{pending.confirmation_id}/approve")).status_code == 403
            assert (await admin_c.post(f"/v1/confirmations/{pending.confirmation_id}/approve")).status_code == 200

            # Audit endpoint has records
            audit_res = (await admin_c.get("/v1/plugins/audit")).json()
            assert audit_res["count"] >= 2

            # Stop app cleanly
            stop_res = await admin_c.post("/v1/apps/smart-lamp/stop")
            assert stop_res.status_code == 200
            assert stop_res.json()["running"] is False
    finally:
        await api.state.plugin_runtime.processes.stop_all()


def test_kiosk_launcher_model_and_qml_load(tmp_path):
    import asyncio
    import subprocess
    import sys

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuickControls2 import QQuickStyle

    from atlas.ui.kiosk.models.plugin_launcher_model import PluginLauncherModel

    plugins_dir = tmp_path / "plugins"
    data_dir = tmp_path / "data"
    _create_sample_plugin(plugins_dir, name="smart-lamp")

    QQuickStyle.setStyle("Basic")
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    rt = PluginRuntime(plugins_dir=plugins_dir, data_dir=data_dir)
    launcher = PluginLauncherModel(app, runtime=rt, poll_interval_ms=60000)

    try:
        assert len(launcher.apps) == 1
        assert launcher.apps[0]["id"] == "smart-lamp"

        # Tapping app without consent surfaces kiosk consent prompt
        launcher.launchApp("smart-lamp")
        assert len(launcher.pendingConsents) == 1
        assert launcher.activeApp == {}

        # Approving consent opens plugin QML app full-screen
        launcher.approveConsent("smart-lamp", False)
        assert len(launcher.pendingConsents) == 0
        assert launcher.activeApp.get("id") == "smart-lamp"
        assert launcher.activeApp.get("qml_url", "").startswith("file:")

        # Closing returns cleanly
        launcher.closeApp()
        assert launcher.activeApp == {}
    finally:
        asyncio.run(rt.processes.stop_all())

    # Verify full Kiosk Main.qml loads with zero QML warnings in a clean Qt process
    # so kiosk's AtlasUI Theme singleton never collides with dashboard tests in-process.
    qml_probe = f"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_QUICK_CONTROLS_STYLE'] = 'Basic'
os.environ['ATLAS_PLUGINS_DIR'] = {str(plugins_dir)!r}
os.environ['ATLAS_DATA_DIR'] = {str(data_dir)!r}
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from atlas.ui.kiosk.main import create_engine, _QML_DIR

app = QGuiApplication([])
engine = create_engine(app)
warnings = []
engine.warnings.connect(warnings.extend)
engine.load(QUrl.fromLocalFile(str(_QML_DIR / 'Main.qml')))
assert len(engine.rootObjects()) > 0, [w.toString() for w in warnings]
assert not warnings, [w.toString() for w in warnings]
for obj in engine.rootObjects():
    obj.deleteLater()
app.processEvents()
print('KIOSK_QML_OK')
"""
    res = subprocess.run([sys.executable, "-c", qml_probe], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"Kiosk QML load failed:\n{res.stdout}\n{res.stderr}"
    assert "KIOSK_QML_OK" in res.stdout
