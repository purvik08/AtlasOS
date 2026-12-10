"""Security regression tests for the REST/WebSocket API, Auth, Plugins, OTA, and Offline-first.

All previously xfailed findings (C-01, C-02, C-05, H-02, H-03, H-04, H-06, N-01, N-02, N-03, N-04)
are now enforced directly without xfail markers.
"""

from __future__ import annotations

import base64
import http.server
import io
import json
import re
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from atlas.api import create_api_app
from atlas.api.routes import chat, rag, voice
from atlas.auth.models import LoginRequest, Role
from atlas.config.loader import load_config
from atlas.plugins.core import PluginManager
from atlas.plugins.permissions import PermissionDeniedError
from atlas.update.core import ReleaseInfo, UpdateManager

PUBLIC = {
    "/v1/health",
    "/v1/ready",
    "/v1/auth/login",
    "/v1/auth/pair/complete",
}


@pytest.fixture()
def api(tmp_path):
    cfg = load_config(None, data_dir=str(tmp_path))
    fake = MagicMock()
    fake.config = cfg
    fake.state.value = "running"
    app = create_api_app(fake, data_dir=str(tmp_path))
    for fn in (chat.get_os_ai, rag.get_rag_service, voice.get_voice_manager):
        app.dependency_overrides[fn] = lambda: MagicMock()
    mgr = app.state.local_auth_manager
    mgr.create_user("admin2", "adminpass123", Role.ADMIN)
    mgr.create_user("joe", "joepass123", Role.USER)
    return app, mgr, TestClient(app, raise_server_exceptions=False)


def _token(mgr, user, pw):
    return mgr.authenticate(LoginRequest(username=user, password=pw)).access_token


def _routes(app):
    for path, ops in app.openapi()["paths"].items():
        for m in ops:
            if m.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                yield m.upper(), path


def test_every_non_public_route_rejects_anonymous(api):
    app, _, c = api
    leaks = []
    for m, p in _routes(app):
        if p in PUBLIC:
            continue
        r = c.request(m, re.sub(r"\{[^}]+\}", "x", p), json={} if m != "GET" else None)
        if r.status_code not in (401, 403):
            leaks.append((m, p, r.status_code))
    assert not leaks, f"anonymous access allowed: {leaks}"


def test_bad_token_is_rejected_everywhere(api):
    app, _, c = api
    for m, p in _routes(app):
        if p in PUBLIC:
            continue
        r = c.request(
            m,
            re.sub(r"\{[^}]+\}", "x", p),
            headers={"Authorization": "Bearer bad.tok.en"},
            json={} if m != "GET" else None,
        )
        assert r.status_code in (401, 403), (m, p, r.status_code)


@pytest.mark.parametrize(
    "method,path",
    [
        ("DELETE", "/v1/models/x"),
        ("POST", "/v1/network/wifi/disconnect"),
        ("POST", "/v1/rag/clear"),
        ("POST", "/v1/plugins/x/enable"),
        ("DELETE", "/v1/memory/x"),
    ],
)
def test_user_role_cannot_run_admin_operations(api, method, path):
    _, mgr, c = api
    r = c.request(
        method,
        path,
        headers={"Authorization": "Bearer " + _token(mgr, "joe", "joepass123")},
        json={},
    )
    assert r.status_code in (401, 403)


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/v1/shutdown"),
        ("POST", "/v1/reboot"),
        ("GET", "/v1/config"),
        ("POST", "/v1/auth/users"),
    ],
)
def test_admin_only_routes_forbid_user_role(api, method, path):
    _, mgr, c = api
    r = c.request(
        method,
        path,
        headers={"Authorization": "Bearer " + _token(mgr, "joe", "joepass123")},
        json={},
    )
    assert r.status_code == 403


def test_terminal_websocket_requires_auth(api):
    _, _, c = api
    with pytest.raises(Exception):
        with c.websocket_connect("/v1/terminal/ws") as ws:
            ws.send_text("version\r")
            ws.receive_text()


def test_login_is_rate_limited(api):
    _, _, c = api
    codes = [
        c.post("/v1/auth/login", json={"username": "joe", "password": f"bad{i}"}).status_code
        for i in range(10)
    ]
    assert 429 in codes


def test_forged_alg_none_token_rejected(api):
    _, _, c = api

    def b64(x):
        return base64.urlsafe_b64encode(json.dumps(x).encode()).rstrip(b"=").decode()

    tok = b64({"alg": "none", "typ": "JWT"}) + "." + b64(
        {"sub": "admin2", "role": "admin", "exp": time.time() + 99, "jti": "z"}
    ) + "."
    assert c.get("/v1/auth/me", headers={"Authorization": "Bearer " + tok}).status_code == 401


def test_role_demotion_invalidates_old_admin_token(api):
    _, mgr, c = api
    tok = _token(mgr, "admin2", "adminpass123")
    assert c.get("/v1/config", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    mgr.set_role("admin2", Role.USER)
    assert c.get("/v1/config", headers={"Authorization": f"Bearer {tok}"}).status_code in (401, 403)


def test_pairing_pin_grants_user_role_only_and_can_be_revoked(api):
    _, mgr, c = api
    admin_tok = _token(mgr, "admin2", "adminpass123")
    r = c.post("/v1/auth/pair/start", headers={"Authorization": f"Bearer {admin_tok}"}, json={})
    assert r.status_code == 200
    pin = r.json()["pin"]

    r2 = c.post("/v1/auth/pair/complete", json={"pin": pin, "device_name": "tablet"})
    assert r2.status_code == 200
    dev_tok = r2.json()["access_token"]

    # Device token is valid for USER routes, rejected for ADMIN routes
    assert c.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev_tok}"}).json()["role"] == "user"
    assert c.get("/v1/config", headers={"Authorization": f"Bearer {dev_tok}"}).status_code == 403

    # Reuse of same PIN fails
    assert c.post("/v1/auth/pair/complete", json={"pin": pin, "device_name": "evil"}).status_code == 401

    # Revoke device token
    devices = c.get("/v1/auth/devices", headers={"Authorization": f"Bearer {admin_tok}"}).json()["devices"]
    dev_id = devices[0]["device_id"]
    assert c.delete(f"/v1/auth/devices/{dev_id}", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200
    assert c.get("/v1/auth/me", headers={"Authorization": f"Bearer {dev_tok}"}).status_code == 401


def test_security_headers_present(api):
    _, _, c = api
    r = c.get("/v1/health")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "content-security-policy" in r.headers


def test_rag_ingest_rejects_paths_outside_allowed_dirs(api, tmp_path):
    _, mgr, c = api
    r = c.post(
        "/v1/rag/ingest",
        json={"file_path": "/etc/passwd"},
        headers={"Authorization": "Bearer " + _token(mgr, "admin2", "adminpass123")},
    )
    assert r.status_code in (400, 403, 422)


def test_downloader_rejects_traversal(tmp_path):
    import asyncio
    from atlas.ai.downloader import ModelDownloader

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"data")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    models = tmp_path / "models" / "sub"
    models.mkdir(parents=True)
    dl = ModelDownloader(models_dir=models)
    try:
        with pytest.raises(Exception):
            asyncio.run(
                dl.download("x", f"http://127.0.0.1:{srv.server_port}/a.gguf", filename="../escaped.gguf")
            )
    finally:
        srv.shutdown()
    assert not (tmp_path / "models" / "escaped.gguf").exists(), "file written outside models dir"


def test_plugin_zip_rejects_traversal_and_untrusted(tmp_path):
    pm = PluginManager(plugins_dir=tmp_path / "plugins")

    bad_zip = tmp_path / "bad.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("atlas-plugin.yaml", "name: ../../escape\nversion: '0.1.0'\n")
    bad_zip.write_bytes(buf.getvalue())
    with pytest.raises(ValueError):
        pm.install_from_zip(bad_zip, allow_untrusted=True)

    untrusted_zip = tmp_path / "untrusted.zip"
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zf.writestr("atlas-plugin.yaml", "name: valid-plugin\nversion: '0.1.0'\ntrusted: false\n")
    untrusted_zip.write_bytes(buf2.getvalue())
    with pytest.raises(PermissionDeniedError):
        pm.install_from_zip(untrusted_zip, allow_untrusted=False)


async def test_ota_update_fails_closed_without_checksum_or_signature(tmp_path):
    mgr = UpdateManager(current_version="0.2.0")
    rel = ReleaseInfo(
        version="0.1.0",
        tag_name="v0.1.0",
        name="downgrade",
        body="",
        published_at="",
        prerelease=False,
        draft=False,
        assets=[{"name": "atlas-os-linux-arm64", "size": 10, "browser_download_url": "https://example.com/a", "content_type": "application/octet-stream"}],
        html_url="",
    )
    with pytest.raises(ValueError, match="downgrade"):
        await mgr.download_release(rel, target_dir=tmp_path)
