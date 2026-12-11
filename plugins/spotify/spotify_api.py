"""Spotify Web API + OAuth 2.0 PKCE client with Atlas OS secrets storage."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

logger = logging.getLogger(__name__)

_ACCOUNTS_BASE = "https://accounts.spotify.com"
_API_BASE = "https://api.spotify.com/v1"
_SECRET_KEY = "spotify.oauth"

SPOTIFY_SCOPES: tuple[str, ...] = (
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
    "user-read-recently-played",
    "user-top-read",
    "user-library-read",
    "playlist-read-private",
    "playlist-read-collaborative",
)


class SpotifyAuthError(RuntimeError):
    """Raised when Spotify OAuth tokens are missing, expired, or invalid."""


class SpotifyAPIError(RuntimeError):
    """Raised when Spotify Web API returns an error (e.g., 403 Premium required, 404)."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class SpotifyTokenStore:
    """Encrypted OAuth token store backed by :class:`atlas.secrets.SecretsManager`."""

    def __init__(self, secrets_manager: Any | None = None, *, secret_key: str = _SECRET_KEY) -> None:
        self._secrets = secrets_manager
        self._key = secret_key

    def _mgr(self) -> Any:
        if self._secrets is None:
            from atlas.secrets.core import SecretsManager

            self._secrets = SecretsManager()
        return self._secrets

    def load(self) -> dict[str, Any] | None:
        raw = self._mgr().get_secret(self._key)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return dict(data) if isinstance(data, dict) else None
        except Exception:
            return None

    def save(self, token_data: dict[str, Any]) -> None:
        payload = json.dumps(token_data, sort_keys=True)
        if not self._mgr().set_secret(self._key, payload):
            raise RuntimeError("Failed to persist Spotify OAuth tokens in secrets store")

    def clear(self) -> bool:
        return bool(self._mgr().delete_secret(self._key))


class SpotifyOAuthPKCE:
    """OAuth 2.0 Authorization Code Flow with PKCE for Spotify."""

    def __init__(
        self,
        *,
        accounts_base: str = _ACCOUNTS_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.accounts_base = accounts_base.rstrip("/")
        self._transport = transport

    @staticmethod
    def generate_pkce_pair() -> tuple[str, str]:
        """Return ``(code_verifier, S256 code_challenge)``."""
        verifier = secrets.token_urlsafe(64)[:96]
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return verifier, challenge

    def build_authorize_url(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        state: str,
        scopes: tuple[str, ...] = SPOTIFY_SCOPES,
    ) -> str:
        params = {
            "response_type": "code",
            "client_id": client_id,
            "scope": " ".join(scopes),
            "redirect_uri": redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": code_challenge,
            "state": state,
        }
        return f"{self.accounts_base}/authorize?{urlencode(params)}"

    async def exchange_code(
        self,
        *,
        client_id: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(
            base_url=self.accounts_base,
            transport=self._transport,
            timeout=15.0,
        ) as client:
            resp = await client.post(
                "/api/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "code_verifier": code_verifier,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code >= 400:
                raise SpotifyAuthError(f"OAuth token exchange failed ({resp.status_code}): {resp.text}")
            data = dict(resp.json())
            data["client_id"] = client_id
            data["expires_at"] = time.time() + float(data.get("expires_in", 3600))
            return data

    async def refresh(self, *, client_id: str, refresh_token: str) -> dict[str, Any]:
        async with httpx.AsyncClient(
            base_url=self.accounts_base,
            transport=self._transport,
            timeout=15.0,
        ) as client:
            resp = await client.post(
                "/api/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code >= 400:
                raise SpotifyAuthError(f"OAuth token refresh failed ({resp.status_code}): {resp.text}")
            data = dict(resp.json())
            data.setdefault("refresh_token", refresh_token)
            data["client_id"] = client_id
            data["expires_at"] = time.time() + float(data.get("expires_in", 3600))
            return data


def _format_track(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    album = raw.get("album") or {}
    images = album.get("images") or []
    artists = [str(a.get("name", "")) for a in (raw.get("artists") or []) if a.get("name")]
    return {
        "id": str(raw.get("id", "")),
        "uri": str(raw.get("uri", "")),
        "name": str(raw.get("name", "")),
        "artist": ", ".join(artists),
        "artists": artists,
        "album": str(album.get("name", "")),
        "album_uri": str(album.get("uri", "")),
        "album_art": str(images[0].get("url", "")) if images else "",
        "duration_ms": int(raw.get("duration_ms", 0) or 0),
        "explicit": bool(raw.get("explicit", False)),
    }


def _format_album(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    images = raw.get("images") or []
    artists = [str(a.get("name", "")) for a in (raw.get("artists") or []) if a.get("name")]
    return {
        "id": str(raw.get("id", "")),
        "uri": str(raw.get("uri", "")),
        "name": str(raw.get("name", "")),
        "artist": ", ".join(artists),
        "album_art": str(images[0].get("url", "")) if images else "",
        "total_tracks": int(raw.get("total_tracks", 0) or 0),
        "release_date": str(raw.get("release_date", "")),
    }


def _format_playlist(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    images = raw.get("images") or []
    owner = (raw.get("owner") or {}).get("display_name", "")
    tracks_info = raw.get("tracks") or {}
    return {
        "id": str(raw.get("id", "")),
        "uri": str(raw.get("uri", "")),
        "name": str(raw.get("name", "")),
        "description": str(raw.get("description", "")),
        "owner": str(owner),
        "image": str(images[0].get("url", "")) if images else "",
        "tracks_total": int(tracks_info.get("total", 0) or 0),
    }


class SpotifyWebClient:
    """Async Spotify Web API client with automatic Secrets-backed OAuth refresh."""

    def __init__(
        self,
        *,
        token_store: SpotifyTokenStore | None = None,
        oauth: SpotifyOAuthPKCE | None = None,
        api_base: str = _API_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.tokens = token_store or SpotifyTokenStore()
        self.oauth = oauth or SpotifyOAuthPKCE(transport=transport)
        self.api_base = api_base.rstrip("/")
        self._transport = transport
        self._refresh_lock = asyncio.Lock()

    def is_authenticated(self) -> bool:
        data = self.tokens.load()
        return bool(data and (data.get("access_token") or data.get("refresh_token")))

    async def _ensure_access_token(self, *, force_refresh: bool = False) -> str:
        async with self._refresh_lock:
            tok = self.tokens.load()
            if not tok:
                raise SpotifyAuthError("Spotify account is not connected; complete OAuth sign-in first.")
            access = str(tok.get("access_token", ""))
            expires_at = float(tok.get("expires_at", 0.0) or 0.0)
            refresh_tok = str(tok.get("refresh_token", ""))
            client_id = str(tok.get("client_id", ""))
            needs_refresh = force_refresh or not access or (expires_at > 0 and time.time() >= expires_at - 60.0)
            if needs_refresh:
                if not refresh_tok or not client_id:
                    raise SpotifyAuthError("Spotify access token expired and no refresh token is available.")
                refreshed = await self.oauth.refresh(client_id=client_id, refresh_token=refresh_tok)
                tok.update(refreshed)
                self.tokens.save(tok)
                access = str(tok["access_token"])
            return access

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        token = await self._ensure_access_token()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        async with httpx.AsyncClient(
            base_url=self.api_base,
            transport=self._transport,
            timeout=12.0,
        ) as client:
            resp = await client.request(
                method.upper(),
                path,
                params=clean_params or None,
                json=json_body,
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code == 401:
                token = await self._ensure_access_token(force_refresh=True)
                resp = await client.request(
                    method.upper(),
                    path,
                    params=clean_params or None,
                    json=json_body,
                    headers={"Authorization": f"Bearer {token}"},
                )

        if resp.status_code == 204 or not resp.content:
            if resp.status_code >= 400:
                raise SpotifyAPIError(f"Spotify API error {resp.status_code}", status_code=resp.status_code)
            return None
        if resp.status_code >= 400:
            detail = resp.text
            try:
                err_obj = resp.json().get("error")
                if isinstance(err_obj, dict):
                    detail = str(err_obj.get("message", detail))
            except Exception:
                pass
            raise SpotifyAPIError(f"Spotify API error ({resp.status_code}): {detail}", status_code=resp.status_code)
        return resp.json()

    async def get_me(self) -> dict[str, Any]:
        data = await self._request("GET", "/me") or {}
        return {
            "id": data.get("id", ""),
            "display_name": data.get("display_name", ""),
            "product": data.get("product", ""),
            "country": data.get("country", ""),
        }

    async def get_recently_played(self, limit: int = 12) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/player/recently-played", params={"limit": limit}) or {}
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        for row in data.get("items", []):
            tr = _format_track(row.get("track"))
            if tr and tr.get("uri") not in seen:
                seen.add(str(tr.get("uri")))
                items.append(tr)
        return items

    async def get_top_tracks(self, limit: int = 12) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/top/tracks", params={"limit": limit, "time_range": "short_term"}) or {}
        return [_format_track(t) for t in data.get("items", [])]

    async def search(
        self,
        query: str,
        *,
        types: str = "track,album,artist,playlist",
        limit: int = 12,
    ) -> dict[str, Any]:
        data = await self._request(
            "GET",
            "/search",
            params={"q": query, "type": types, "limit": max(1, min(50, limit))},
        ) or {}
        return {
            "tracks": [_format_track(t) for t in (data.get("tracks") or {}).get("items", [])],
            "albums": [_format_album(a) for a in (data.get("albums") or {}).get("items", [])],
            "artists": [
                {
                    "id": str(ar.get("id", "")),
                    "uri": str(ar.get("uri", "")),
                    "name": str(ar.get("name", "")),
                    "genres": list(ar.get("genres") or []),
                }
                for ar in (data.get("artists") or {}).get("items", [])
            ],
            "playlists": [_format_playlist(p) for p in (data.get("playlists") or {}).get("items", []) if p],
        }

    async def get_saved_tracks(self, limit: int = 25) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/tracks", params={"limit": limit}) or {}
        return [_format_track(it.get("track")) for it in data.get("items", []) if it.get("track")]

    async def get_saved_albums(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/albums", params={"limit": limit}) or {}
        return [_format_album(it.get("album")) for it in data.get("items", []) if it.get("album")]

    async def get_playlists(self, limit: int = 25) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/playlists", params={"limit": limit}) or {}
        return [_format_playlist(p) for p in data.get("items", []) if p]

    async def get_playlist_tracks(self, playlist_id: str, limit: int = 50) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/playlists/{playlist_id}/tracks",
            params={"limit": limit},
        ) or {}
        return [_format_track(it.get("track")) for it in data.get("items", []) if it.get("track")]

    async def get_queue(self) -> dict[str, Any]:
        data = await self._request("GET", "/me/player/queue") or {}
        return {
            "currently_playing": _format_track(data.get("currently_playing")),
            "queue": [_format_track(t) for t in (data.get("queue") or [])],
        }

    async def add_to_queue(self, uri: str, device_id: str | None = None) -> None:
        await self._request(
            "POST",
            "/me/player/queue",
            params={"uri": uri, "device_id": device_id},
        )

    async def get_devices(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/me/player/devices") or {}
        return [
            {
                "id": str(d.get("id", "")),
                "name": str(d.get("name", "")),
                "type": str(d.get("type", "")),
                "is_active": bool(d.get("is_active", False)),
                "is_restricted": bool(d.get("is_restricted", False)),
                "volume_percent": int(d.get("volume_percent", 0) or 0),
            }
            for d in data.get("devices", [])
        ]

    async def transfer_playback(self, device_id: str, *, play: bool = True) -> None:
        await self._request(
            "PUT",
            "/me/player",
            json_body={"device_ids": [device_id], "play": play},
        )

    async def get_playback_state(self) -> dict[str, Any]:
        data = await self._request("GET", "/me/player")
        if not data:
            return {"active": False, "is_playing": False, "track": {}}
        item = _format_track(data.get("item"))
        dev = data.get("device") or {}
        return {
            "active": True,
            "is_playing": bool(data.get("is_playing", False)),
            "progress_ms": int(data.get("progress_ms", 0) or 0),
            "shuffle_state": bool(data.get("shuffle_state", False)),
            "repeat_state": str(data.get("repeat_state", "off")),
            "track": item,
            "device": {
                "id": str(dev.get("id", "")),
                "name": str(dev.get("name", "")),
                "type": str(dev.get("type", "")),
                "volume_percent": int(dev.get("volume_percent", 0) or 0),
            },
        }

    async def play(
        self,
        *,
        uris: list[str] | None = None,
        context_uri: str | None = None,
        device_id: str | None = None,
    ) -> None:
        body: dict[str, Any] | None = None
        if uris:
            body = {"uris": uris}
        elif context_uri:
            body = {"context_uri": context_uri}
        await self._request("PUT", "/me/player/play", params={"device_id": device_id}, json_body=body)

    async def pause(self, device_id: str | None = None) -> None:
        await self._request("PUT", "/me/player/pause", params={"device_id": device_id})

    async def next_track(self, device_id: str | None = None) -> None:
        await self._request("POST", "/me/player/next", params={"device_id": device_id})

    async def previous_track(self, device_id: str | None = None) -> None:
        await self._request("POST", "/me/player/previous", params={"device_id": device_id})

    async def seek(self, position_ms: int, device_id: str | None = None) -> None:
        await self._request(
            "PUT",
            "/me/player/seek",
            params={"position_ms": max(0, int(position_ms)), "device_id": device_id},
        )

    async def set_shuffle(self, state: bool, device_id: str | None = None) -> None:
        await self._request(
            "PUT",
            "/me/player/shuffle",
            params={"state": "true" if state else "false", "device_id": device_id},
        )

    async def set_repeat(self, state: str, device_id: str | None = None) -> None:
        if state not in ("track", "context", "off"):
            raise ValueError("repeat state must be 'track', 'context', or 'off'")
        await self._request("PUT", "/me/player/repeat", params={"state": state, "device_id": device_id})

    async def set_volume(self, volume_percent: int, device_id: str | None = None) -> None:
        vol = max(0, min(100, int(volume_percent)))
        await self._request(
            "PUT",
            "/me/player/volume",
            params={"volume_percent": vol, "device_id": device_id},
        )
