"""Atlas Music (Spotify Connect + Web API + LRCLIB + Bluetooth) plugin implementation."""

from __future__ import annotations

import logging
import secrets
from typing import Any

try:
    from lyrics import LrclibClient
    from spotify_api import SpotifyAuthError, SpotifyOAuthPKCE, SpotifyTokenStore, SpotifyWebClient
except ImportError:  # pragma: no cover - package import form
    from plugins.spotify.lyrics import LrclibClient
    from plugins.spotify.spotify_api import (
        SpotifyAuthError,
        SpotifyOAuthPKCE,
        SpotifyTokenStore,
        SpotifyWebClient,
    )

logger = logging.getLogger(__name__)


class Plugin:
    """Out-of-process Atlas OS Spotify plugin."""

    def __init__(
        self,
        *,
        spotify_client: SpotifyWebClient | None = None,
        lyrics_client: LrclibClient | None = None,
        bluetooth_service: Any | None = None,
    ) -> None:
        self.name = "spotify"
        self.version = "0.1.0"
        self.ctx: Any = None
        self.spotify = spotify_client or SpotifyWebClient(
            token_store=SpotifyTokenStore(),
            oauth=SpotifyOAuthPKCE(),
        )
        self.lyrics = lyrics_client or LrclibClient()
        self._bluetooth = bluetooth_service
        self._pending_pkce: dict[str, dict[str, str]] = {}

    async def initialize(self, context: Any = None) -> None:
        self.ctx = context

    async def shutdown(self) -> None:
        return None

    def _get_bluetooth(self) -> Any | None:
        if self._bluetooth is not None:
            return self._bluetooth
        try:
            from atlas.bluetooth import BluetoothService

            self._bluetooth = BluetoothService()
        except Exception as exc:
            logger.debug("BluetoothService unavailable inside spotify plugin: %s", exc)
            return None
        return self._bluetooth

    async def _raspotify_status(self) -> dict[str, Any]:
        if self.ctx is None:
            return {"unit": "raspotify.service", "active": False, "state": "unknown"}
        try:
            res = await self.ctx.helper_call("service.status", {"unit": "raspotify.service"})
            if res.get("ok") and isinstance(res.get("data"), dict):
                return dict(res["data"])
            return {"unit": "raspotify.service", "active": False, "state": res.get("error", "unavailable")}
        except Exception as exc:
            return {"unit": "raspotify.service", "active": False, "state": str(exc)}

    # ------------------------------------------------------------------
    # AI Tools (exposed cleanly via Manifest v2 ai_tools)
    # ------------------------------------------------------------------

    async def tool_play(self, query: str = "", uri: str = "") -> dict[str, Any]:
        clean_uri = (uri or "").strip()
        clean_q = (query or "").strip()
        if clean_uri:
            if ":track:" in clean_uri:
                await self.spotify.play(uris=[clean_uri])
            else:
                await self.spotify.play(context_uri=clean_uri)
            return {"playing": True, "uri": clean_uri}

        if clean_q:
            res = await self.spotify.search(clean_q, types="track,playlist,album", limit=5)
            tracks = res.get("tracks") or []
            if tracks:
                top = tracks[0]
                await self.spotify.play(uris=[top["uri"]])
                return {"playing": True, "track": top["name"], "artist": top["artist"], "uri": top["uri"]}
            playlists = res.get("playlists") or []
            if playlists:
                pl = playlists[0]
                await self.spotify.play(context_uri=pl["uri"])
                return {"playing": True, "playlist": pl["name"], "uri": pl["uri"]}
            return {"playing": False, "error": f"No Spotify match found for {clean_q!r}"}

        await self.spotify.play()
        return {"playing": True, "resumed": True}

    async def tool_pause(self) -> dict[str, Any]:
        await self.spotify.pause()
        return {"paused": True}

    async def tool_skip(self, direction: str = "next") -> dict[str, Any]:
        if str(direction).lower().startswith("prev"):
            await self.spotify.previous_track()
            return {"skipped": "previous"}
        await self.spotify.next_track()
        return {"skipped": "next"}

    async def tool_search(self, query: str, limit: int = 8) -> dict[str, Any]:
        return await self.spotify.search(query, limit=int(limit))

    async def tool_queue(self, query: str = "", uri: str = "") -> dict[str, Any]:
        clean_uri = (uri or "").strip()
        clean_q = (query or "").strip()
        if clean_uri:
            await self.spotify.add_to_queue(clean_uri)
            return {"queued": True, "uri": clean_uri}
        if clean_q:
            res = await self.spotify.search(clean_q, types="track", limit=3)
            tracks = res.get("tracks") or []
            if not tracks:
                return {"queued": False, "error": f"No track found for {clean_q!r}"}
            top = tracks[0]
            await self.spotify.add_to_queue(top["uri"])
            return {"queued": True, "track": top["name"], "artist": top["artist"], "uri": top["uri"]}
        return await self.spotify.get_queue()

    async def tool_volume(self, level: int) -> dict[str, Any]:
        vol = max(0, min(100, int(level)))
        await self.spotify.set_volume(vol)
        return {"volume_percent": vol}

    async def tool_whats_playing(self) -> dict[str, Any]:
        state = await self.spotify.get_playback_state()
        if not state.get("active") or not state.get("track"):
            return {"active": False, "is_playing": False, "message": "Nothing is playing on Spotify right now."}
        tr = state["track"]
        lyr = await self.lyrics.get_lyrics(
            track=tr.get("name", ""),
            artist=tr.get("artist", ""),
            album=tr.get("album", ""),
            duration_ms=int(tr.get("duration_ms", 0) or 0),
        )
        lyr_dict = lyr.to_dict(progress_ms=int(state.get("progress_ms", 0) or 0))
        active_idx = lyr_dict.get("active_index", -1)
        current_line = (
            lyr_dict["lines"][active_idx]["text"]
            if 0 <= active_idx < len(lyr_dict["lines"])
            else ""
        )
        return {
            **state,
            "current_lyric": current_line,
            "lyrics_synced": lyr_dict["synced"],
        }

    # ------------------------------------------------------------------
    # Route Dispatcher (invoked by PluginRuntime / Kiosk UI)
    # ------------------------------------------------------------------

    async def handle_route(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        _context: Any = None,
    ) -> Any:
        data = dict(payload or {})
        key = f"{method.upper()}:{path}"

        if key == "GET:/status":
            authed = self.spotify.is_authenticated()
            profile = None
            if authed:
                try:
                    profile = await self.spotify.get_me()
                except SpotifyAuthError:
                    authed = False
                except Exception:
                    profile = None
            return {
                "authenticated": authed,
                "profile": profile,
                "raspotify": await self._raspotify_status(),
            }

        if key == "POST:/auth/start":
            client_id = str(data.get("client_id", "")).strip()
            redirect_uri = str(data.get("redirect_uri", "http://127.0.0.1:8000/callback")).strip()
            if not client_id:
                raise ValueError("Spotify client_id is required to start OAuth PKCE")
            verifier, challenge = self.spotify.oauth.generate_pkce_pair()
            state = secrets.token_urlsafe(16)
            self._pending_pkce[state] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            }
            url = self.spotify.oauth.build_authorize_url(
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=challenge,
                state=state,
            )
            return {"authorize_url": url, "state": state, "redirect_uri": redirect_uri}

        if key == "POST:/auth/complete":
            code = str(data.get("code", "")).strip()
            state = str(data.get("state", "")).strip()
            if not code:
                raise ValueError("Authorization code is required")
            saved = self._pending_pkce.pop(state, None) if state else None
            client_id = str(data.get("client_id") or (saved or {}).get("client_id") or "").strip()
            redirect_uri = str(data.get("redirect_uri") or (saved or {}).get("redirect_uri") or "http://127.0.0.1:8000/callback").strip()
            verifier = str(data.get("code_verifier") or (saved or {}).get("code_verifier") or "").strip()
            if not client_id or not verifier:
                raise ValueError("Missing PKCE verifier or client_id for OAuth completion")
            tokens = await self.spotify.oauth.exchange_code(
                client_id=client_id,
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=verifier,
            )
            self.spotify.tokens.save(tokens)
            return {"authenticated": True, "scope": tokens.get("scope", "")}

        if key == "POST:/auth/logout":
            self.spotify.tokens.clear()
            return {"authenticated": False}

        if key == "GET:/home":
            if not self.spotify.is_authenticated():
                return {"authenticated": False, "recently_played": [], "top_tracks": [], "playlists": []}
            recent = await self.spotify.get_recently_played(limit=10)
            top = await self.spotify.get_top_tracks(limit=10)
            playlists = await self.spotify.get_playlists(limit=12)
            return {
                "authenticated": True,
                "recently_played": recent,
                "top_tracks": top,
                "playlists": playlists,
            }

        if key == "GET:/search":
            q = str(data.get("q") or data.get("query") or "").strip()
            if not q:
                return {"tracks": [], "albums": [], "artists": [], "playlists": []}
            return await self.spotify.search(q, limit=int(data.get("limit", 12)))

        if key == "GET:/library":
            return {
                "tracks": await self.spotify.get_saved_tracks(limit=25),
                "albums": await self.spotify.get_saved_albums(limit=20),
            }

        if key == "GET:/playlists":
            return {"playlists": await self.spotify.get_playlists(limit=30)}

        if key == "POST:/playlist-tracks":
            pid = str(data.get("playlist_id", "")).strip()
            if not pid:
                raise ValueError("playlist_id is required")
            return {"playlist_id": pid, "tracks": await self.spotify.get_playlist_tracks(pid)}

        if key == "GET:/queue":
            return await self.spotify.get_queue()

        if key == "POST:/queue/add":
            uri = str(data.get("uri", "")).strip()
            if not uri:
                raise ValueError("Track uri is required")
            await self.spotify.add_to_queue(uri, device_id=data.get("device_id"))
            return {"queued": True, "uri": uri}

        if key == "GET:/devices":
            spotify_devs: list[dict[str, Any]] = []
            if self.spotify.is_authenticated():
                try:
                    spotify_devs = await self.spotify.get_devices()
                except Exception as exc:
                    logger.debug("Spotify devices fetch failed: %s", exc)
            bt_info: dict[str, Any] = {"available": False, "powered": False, "devices": []}
            bt = self._get_bluetooth()
            if bt is not None:
                try:
                    st = await bt.status()
                    devs = await bt.list_devices(paired_only=False) if st.available else []
                    bt_info = {
                        "available": st.available,
                        "powered": st.powered,
                        "devices": [d.to_dict() for d in devs],
                    }
                except Exception as exc:
                    bt_info["error"] = str(exc)
            return {
                "spotify_devices": spotify_devs,
                "raspotify": await self._raspotify_status(),
                "bluetooth": bt_info,
            }

        if key == "POST:/devices/transfer":
            dev_id = str(data.get("device_id", "")).strip()
            if not dev_id:
                raise ValueError("device_id is required")
            await self.spotify.transfer_playback(dev_id, play=bool(data.get("play", True)))
            return {"transferred": True, "device_id": dev_id}

        if key == "POST:/bluetooth/connect":
            addr = str(data.get("address", "")).strip()
            if not addr:
                raise ValueError("Bluetooth MAC address is required")
            bt = self._get_bluetooth()
            if bt is None:
                raise RuntimeError("Bluetooth service is unavailable")
            dev = await bt.connect(addr)
            return dev.to_dict()

        if key == "GET:/now-playing":
            if not self.spotify.is_authenticated():
                return {"authenticated": False, "active": False, "is_playing": False, "track": {}, "lyrics": None}
            state = await self.spotify.get_playback_state()
            tr = state.get("track") or {}
            lyr_payload = None
            if tr.get("name") and tr.get("artist"):
                lyr = await self.lyrics.get_lyrics(
                    track=str(tr["name"]),
                    artist=str(tr["artist"]),
                    album=str(tr.get("album", "")),
                    duration_ms=int(tr.get("duration_ms", 0) or 0),
                )
                lyr_payload = lyr.to_dict(progress_ms=int(state.get("progress_ms", 0) or 0))
            return {"authenticated": True, **state, "lyrics": lyr_payload}

        if key == "GET:/lyrics":
            lyr = await self.lyrics.get_lyrics(
                track=str(data.get("track", "")),
                artist=str(data.get("artist", "")),
                album=str(data.get("album", "")),
                duration_ms=int(data.get("duration_ms", 0) or 0),
            )
            return lyr.to_dict(progress_ms=int(data.get("progress_ms", 0) or 0))

        if key == "POST:/player/play":
            uris = data.get("uris")
            context_uri = data.get("context_uri")
            await self.spotify.play(
                uris=list(uris) if isinstance(uris, list) else None,
                context_uri=str(context_uri) if context_uri else None,
                device_id=data.get("device_id"),
            )
            return {"playing": True}

        if key == "POST:/player/pause":
            await self.spotify.pause(device_id=data.get("device_id"))
            return {"paused": True}

        if key == "POST:/player/next":
            await self.spotify.next_track(device_id=data.get("device_id"))
            return {"skipped": "next"}

        if key == "POST:/player/previous":
            await self.spotify.previous_track(device_id=data.get("device_id"))
            return {"skipped": "previous"}

        if key == "POST:/player/seek":
            await self.spotify.seek(int(data.get("position_ms", 0)), device_id=data.get("device_id"))
            return {"seek_ms": int(data.get("position_ms", 0))}

        if key == "POST:/player/shuffle":
            state_val = bool(data.get("state", True))
            await self.spotify.set_shuffle(state_val, device_id=data.get("device_id"))
            return {"shuffle": state_val}

        if key == "POST:/player/repeat":
            rep = str(data.get("state", "off"))
            await self.spotify.set_repeat(rep, device_id=data.get("device_id"))
            return {"repeat": rep}

        if key == "POST:/player/volume":
            vol = int(data.get("volume_percent", 50))
            await self.spotify.set_volume(vol, device_id=data.get("device_id"))
            return {"volume_percent": max(0, min(100, vol))}

        if key == "POST:/raspotify/restart":
            if self.ctx is None:
                raise RuntimeError("Plugin helper context is unavailable")
            return await self.ctx.helper_call(
                "service.control",
                {"unit": "raspotify.service", "verb": "restart"},
                confirmation_id=data.get("confirmation_id"),
            )

        raise LookupError(f"Unsupported Spotify route: {key}")
