"""Tests for the Phase 4 Spotify plugin (OAuth/Secrets, Web API, LRCLIB, AI tools, UI)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from atlas.ai.os_ai import AtlasOSAI
from atlas.ai.tools import create_default_tool_registry
from atlas.plugins.manifest import PluginManifest
from atlas.plugins.runtime import PluginRuntime

SPOTIFY_PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "spotify"
if str(SPOTIFY_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(SPOTIFY_PLUGIN_DIR))

from lyrics import LrclibClient, active_lyric_index, parse_lrc  # noqa: E402
from main import Plugin as SpotifyPlugin  # noqa: E402
from spotify_api import SpotifyOAuthPKCE, SpotifyTokenStore, SpotifyWebClient  # noqa: E402


def test_lrc_parser_and_active_line_highlighting():
    raw_lrc = """[ar:Example Artist]
[ti:Example Song]
[00:05.00]First line
[00:12.50][00:45.00]Chorus hook
[00:20.250]Middle verse
"""
    lines = parse_lrc(raw_lrc)
    assert [line.time_ms for line in lines] == [5000, 12500, 20250, 45000]
    assert lines[1].text == "Chorus hook"
    assert lines[3].text == "Chorus hook"

    assert active_lyric_index(lines, 1000) == -1
    assert active_lyric_index(lines, 5000) == 0
    assert active_lyric_index(lines, 15000) == 1
    assert active_lyric_index(lines, 20250) == 2
    assert active_lyric_index(lines, 90000) == 3


@pytest.mark.asyncio
async def test_lrclib_client_fetch_fallback_and_cache():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/get":
            return httpx.Response(404, json={"message": "not found"})
        if request.url.path == "/api/search":
            return httpx.Response(
                200,
                json=[
                    {
                        "trackName": "Starlight",
                        "artistName": "Muse",
                        "syncedLyrics": "[00:02.00]Hold you in my arms\n[00:10.00]Our hopes and expectations",
                    }
                ],
            )
        return httpx.Response(404)

    client = LrclibClient(transport=httpx.MockTransport(handler))
    res = await client.get_lyrics(track="Starlight", artist="Muse", duration_ms=240000)
    assert res.synced is True
    assert len(res.lines) == 2
    assert res.to_dict(progress_ms=11000)["active_index"] == 1

    # Second call served cleanly from cache
    prev_calls = len(calls)
    res2 = await client.get_lyrics(track="Starlight", artist="Muse", duration_ms=240000)
    assert res2.lines == res.lines
    assert len(calls) == prev_calls


@pytest.mark.asyncio
async def test_oauth_pkce_secrets_persistence_and_auto_refresh(tmp_path, monkeypatch):
    from atlas.secrets import core as secrets_core

    sdir = tmp_path / "secrets"
    monkeypatch.setattr(secrets_core, "SECRETS_DIR", sdir)
    monkeypatch.setattr(secrets_core, "SECRETS_FILE", sdir / "vault.enc")
    monkeypatch.setattr(secrets_core, "KEYS_INDEX_FILE", sdir / "keys.json")
    monkeypatch.setattr(secrets_core, "SALT_FILE", sdir / "salt")
    monkeypatch.setattr(secrets_core, "MASTER_KEY_FILE", sdir / "master.key")

    mgr = secrets_core.SecretsManager(master_password="test-master-password")
    mgr._keyring_available = False  # exercise local Fernet encrypted vault
    store = SpotifyTokenStore(secrets_manager=mgr)

    seen_auth_headers: list[str] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com" and request.url.path == "/api/token":
            body = request.content.decode("utf-8")
            if "grant_type=authorization_code" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok_initial",
                        "refresh_token": "ref_tok_1",
                        "expires_in": 1,  # expires immediately to exercise refresh
                        "scope": "user-read-playback-state",
                    },
                )
            if "grant_type=refresh_token" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "tok_refreshed",
                        "expires_in": 3600,
                    },
                )
        if request.url.host == "api.spotify.com" and request.url.path == "/v1/me":
            seen_auth_headers.append(request.headers.get("Authorization", ""))
            return httpx.Response(200, json={"id": "purvik", "display_name": "Purvik", "product": "premium"})
        return httpx.Response(404)

    transport = httpx.MockTransport(transport_handler)
    oauth = SpotifyOAuthPKCE(transport=transport)
    verifier, challenge = oauth.generate_pkce_pair()
    auth_url = oauth.build_authorize_url(
        client_id="client_123",
        redirect_uri="http://127.0.0.1:8000/callback",
        code_challenge=challenge,
        state="st1",
    )
    assert "code_challenge_method=S256" in auth_url
    assert "client_id=client_123" in auth_url

    tokens = await oauth.exchange_code(
        client_id="client_123",
        code="auth_code_xyz",
        redirect_uri="http://127.0.0.1:8000/callback",
        code_verifier=verifier,
    )
    # Mark expired so WebClient triggers refresh on first request
    tokens["expires_at"] = 1.0
    store.save(tokens)

    # Reload via fresh store -> proves persistence inside SecretsManager
    reloaded_store = SpotifyTokenStore(secrets_manager=mgr)
    assert reloaded_store.load()["refresh_token"] == "ref_tok_1"

    web = SpotifyWebClient(token_store=reloaded_store, oauth=oauth, transport=transport)
    me = await web.get_me()
    assert me["id"] == "purvik"
    assert me["product"] == "premium"
    assert seen_auth_headers == ["Bearer tok_refreshed"]
    assert reloaded_store.load()["access_token"] == "tok_refreshed"


@pytest.mark.asyncio
async def test_spotify_plugin_all_routes_tools_and_bluetooth_devices(tmp_path):
    actions: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        m = request.method
        actions.append((m, p, str(request.url.query)))
        if m == "GET" and p == "/v1/me/player":
            return httpx.Response(
                200,
                json={
                    "is_playing": True,
                    "progress_ms": 14000,
                    "shuffle_state": True,
                    "repeat_state": "context",
                    "device": {"id": "raspotify-1", "name": "Atlas OS", "type": "Speaker", "volume_percent": 65},
                    "item": {
                        "id": "tr1",
                        "uri": "spotify:track:tr1",
                        "name": "Time",
                        "duration_ms": 250000,
                        "artists": [{"name": "Pink Floyd"}],
                        "album": {"name": "DSOTM", "uri": "spotify:album:a1", "images": [{"url": "https://img/a.jpg"}]},
                    },
                },
            )
        if m == "GET" and p == "/v1/me/player/recently-played":
            return httpx.Response(200, json={"items": [{"track": {"id": "tr1", "uri": "spotify:track:tr1", "name": "Time", "artists": [{"name": "Pink Floyd"}], "album": {"name": "DSOTM", "images": []}}}]})
        if m == "GET" and p == "/v1/me/top/tracks":
            return httpx.Response(200, json={"items": []})
        if m == "GET" and p == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [{"id": "pl1", "uri": "spotify:playlist:pl1", "name": "Focus Mix", "tracks": {"total": 12}, "owner": {"display_name": "Atlas"}}]})
        if m == "GET" and p == "/v1/playlists/pl1/tracks":
            return httpx.Response(200, json={"items": [{"track": {"id": "tr2", "uri": "spotify:track:tr2", "name": "Echoes", "artists": [{"name": "Pink Floyd"}], "album": {"name": "Meddle", "images": []}}}]})
        if m == "GET" and p == "/v1/me/tracks":
            return httpx.Response(200, json={"items": []})
        if m == "GET" and p == "/v1/me/albums":
            return httpx.Response(200, json={"items": []})
        if m == "GET" and p == "/v1/me/player/queue":
            return httpx.Response(200, json={"currently_playing": None, "queue": [{"id": "tr3", "uri": "spotify:track:tr3", "name": "Breathe", "artists": [{"name": "Pink Floyd"}], "album": {"name": "DSOTM", "images": []}}]})
        if m == "GET" and p == "/v1/search":
            return httpx.Response(
                200,
                json={
                    "tracks": {"items": [{"id": "tr9", "uri": "spotify:track:tr9", "name": "Starlight", "artists": [{"name": "Muse"}], "album": {"name": "BH&R", "images": []}}]},
                    "albums": {"items": []},
                    "artists": {"items": []},
                    "playlists": {"items": []},
                },
            )
        if m == "GET" and p == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": [{"id": "raspotify-1", "name": "Atlas OS", "type": "Speaker", "is_active": True, "volume_percent": 65}]})
        if p.startswith("/v1/me/player"):
            return httpx.Response(204)
        return httpx.Response(200, json={})

    def lrc_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "trackName": "Time",
                "artistName": "Pink Floyd",
                "syncedLyrics": "[00:05.00]Ticking away\n[00:12.00]Fritter and waste the hours",
            },
        )

    mem_mgr = MagicMock()
    mem_mgr.get_secret.return_value = json.dumps(
        {"client_id": "cid", "access_token": "tok", "refresh_token": "rt", "expires_at": 9999999999.0}
    )

    fake_bt_dev = MagicMock()
    fake_bt_dev.to_dict.return_value = {"address": "AA:BB:CC:DD:EE:FF", "name": "JBL Flip", "connected": True}
    fake_bt = MagicMock()
    fake_bt.status = pytest.importorskip("unittest.mock").AsyncMock(return_value=MagicMock(available=True, powered=True))
    fake_bt.list_devices = pytest.importorskip("unittest.mock").AsyncMock(return_value=[fake_bt_dev])
    fake_bt.connect = pytest.importorskip("unittest.mock").AsyncMock(return_value=fake_bt_dev)

    plugin = SpotifyPlugin(
        spotify_client=SpotifyWebClient(
            token_store=SpotifyTokenStore(secrets_manager=mem_mgr),
            transport=httpx.MockTransport(handler),
        ),
        lyrics_client=LrclibClient(transport=httpx.MockTransport(lrc_handler)),
        bluetooth_service=fake_bt,
    )

    # All 7 AI tools
    wp = await plugin.tool_whats_playing()
    assert wp["track"]["name"] == "Time"
    assert wp["current_lyric"] == "Fritter and waste the hours"
    assert wp["lyrics_synced"] is True

    assert (await plugin.tool_play(query="Starlight"))["uri"] == "spotify:track:tr9"
    assert (await plugin.tool_pause())["paused"] is True
    assert (await plugin.tool_skip("next"))["skipped"] == "next"
    assert (await plugin.tool_search("Starlight"))["tracks"][0]["name"] == "Starlight"
    assert (await plugin.tool_queue(query="Starlight"))["queued"] is True
    assert (await plugin.tool_volume(75))["volume_percent"] == 75

    # UI Routes (Home, Playlists, Queue, Devices + BT, Now Playing)
    assert len((await plugin.handle_route("GET", "/home"))["recently_played"]) == 1
    assert (await plugin.handle_route("POST", "/playlist-tracks", {"playlist_id": "pl1"}))["tracks"][0]["name"] == "Echoes"
    devices = await plugin.handle_route("GET", "/devices")
    assert devices["spotify_devices"][0]["name"] == "Atlas OS"
    assert devices["bluetooth"]["devices"][0]["name"] == "JBL Flip"
    bt_conn = await plugin.handle_route("POST", "/bluetooth/connect", {"address": "AA:BB:CC:DD:EE:FF"})
    assert bt_conn["connected"] is True


@pytest.mark.asyncio
async def test_spotify_manifest_auto_registration_and_qml_load(tmp_path):
    manifest = PluginManifest.from_yaml(SPOTIFY_PLUGIN_DIR / "atlas-plugin.yaml")
    assert manifest.manifest_version == 2
    assert manifest.ui is not None and manifest.ui.name == "Atlas Music"
    assert {t.name for t in manifest.ai_tools} == {
        "spotify_play",
        "spotify_pause",
        "spotify_skip",
        "spotify_search",
        "spotify_queue",
        "spotify_volume",
        "spotify_whats_playing",
    }

    # Verify auto-registration + intent matching using real plugins/ dir in temp workspace copy
    import shutil

    p_root = tmp_path / "plugins"
    shutil.copytree(SPOTIFY_PLUGIN_DIR, p_root / "spotify")
    rt = PluginRuntime(plugins_dir=p_root, data_dir=tmp_path / "data")
    rt.discover()
    rt.manager.enable("spotify")
    rt.approve_consent("spotify", actor="test")

    registry = create_default_tool_registry(plugin_runtime=rt)
    for name in ("spotify_play", "spotify_pause", "spotify_skip", "spotify_search", "spotify_queue", "spotify_volume", "spotify_whats_playing"):
        assert registry.get(name) is not None

    ai = AtlasOSAI(tool_registry=registry, plugin_runtime=rt)
    assert ai._match_system_intent("what's playing") == ("spotify_whats_playing", {})
    assert ai._match_system_intent("pause music") == ("spotify_pause", {})
    assert ai._match_system_intent("skip song") == ("spotify_skip", {"direction": "next"})
    assert ai._match_system_intent("play bohemian rhapsody") == ("spotify_play", {"query": "bohemian rhapsody"})
    assert ai._match_system_intent("set spotify volume to 55") == ("spotify_volume", {"level": 55})
    assert ai._match_system_intent("add starlight to queue") == ("spotify_queue", {"query": "starlight"})


def test_spotify_qml_loads_cleanly(tmp_path):
    """Verify plugins/spotify/ui/Main.qml loads cleanly with zero QML errors/warnings."""
    import shutil
    import subprocess

    p_root = tmp_path / "plugins"
    shutil.copytree(SPOTIFY_PLUGIN_DIR, p_root / "spotify")

    qml_probe = f"""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_QUICK_CONTROLS_STYLE'] = 'Basic'
os.environ['ATLAS_PLUGINS_DIR'] = {str(p_root)!r}
os.environ['ATLAS_DATA_DIR'] = {str(tmp_path / 'data')!r}
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from atlas.ui.kiosk.main import create_engine

app = QGuiApplication([])
engine = create_engine(app)
warnings = []
engine.warnings.connect(warnings.extend)
engine.load(QUrl.fromLocalFile(str(Path({str((p_root / 'spotify' / 'ui' / 'Main.qml').resolve())!r}))))
assert len(engine.rootObjects()) > 0, [w.toString() for w in warnings]
assert not warnings, [w.toString() for w in warnings]
for obj in engine.rootObjects():
    obj.deleteLater()
app.processEvents()
print('SPOTIFY_QML_OK')
"""
    res = subprocess.run([sys.executable, "-c", qml_probe], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"Spotify QML load failed:\n{res.stdout}\n{res.stderr}"
    assert "SPOTIFY_QML_OK" in res.stdout
