"""LRCLIB client and LRC synced-lyrics parser for Atlas OS Music (Spotify plugin).

Spotify's Web API does not expose lyrics, so we fetch free synced LRC
timestamps (and plain-text fallback) from ``https://lrclib.net/api``.
"""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_LRCLIB_BASE = "https://lrclib.net/api"
_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_META_TAG_RE = re.compile(r"^\[[a-zA-Z]+:.*\]$")


@dataclass(frozen=True)
class LyricLine:
    """A single timestamped lyric line (``time_ms`` in milliseconds)."""

    time_ms: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"time_ms": self.time_ms, "text": self.text}


@dataclass
class LyricsResult:
    """Resolved lyrics payload with synced lines when available."""

    track: str
    artist: str
    synced: bool = False
    lines: list[LyricLine] = field(default_factory=list)
    plain_lyrics: str = ""
    source: str = "lrclib"
    instrumental: bool = False

    def to_dict(self, progress_ms: int = 0) -> dict[str, Any]:
        idx = active_lyric_index(self.lines, progress_ms) if self.synced else -1
        return {
            "track": self.track,
            "artist": self.artist,
            "synced": self.synced,
            "instrumental": self.instrumental,
            "source": self.source,
            "active_index": idx,
            "lines": [line.to_dict() for line in self.lines],
            "plain_lyrics": self.plain_lyrics,
        }


def parse_lrc(lrc_text: str) -> list[LyricLine]:
    """Parse LRC formatted text into chronologically sorted :class:`LyricLine` objects."""
    if not lrc_text or not lrc_text.strip():
        return []

    parsed: list[LyricLine] = []
    for raw_line in lrc_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(_TIMESTAMP_RE.finditer(line))
        if not matches:
            if _META_TAG_RE.match(line):
                continue
            continue
        lyric_body = _TIMESTAMP_RE.sub("", line).strip()
        if not lyric_body:
            lyric_body = "\u266A"
        for m in matches:
            minutes = int(m.group(1))
            seconds = int(m.group(2))
            frac_str = m.group(3) or "0"
            if len(frac_str) == 1:
                millis = int(frac_str) * 100
            elif len(frac_str) == 2:
                millis = int(frac_str) * 10
            else:
                millis = int(frac_str[:3])
            total_ms = (minutes * 60 + seconds) * 1000 + millis
            parsed.append(LyricLine(time_ms=total_ms, text=lyric_body))

    parsed.sort(key=lambda item: item.time_ms)
    return parsed


def active_lyric_index(lines: list[LyricLine], progress_ms: int) -> int:
    """Return index of the currently sung line for ``progress_ms`` (or ``-1``)."""
    if not lines or progress_ms < 0:
        return -1
    timestamps = [line.time_ms for line in lines]
    pos = bisect_right(timestamps, progress_ms) - 1
    return pos if pos >= 0 else -1


class LrclibClient:
    """Async client for ``lrclib.net`` with in-memory per-track caching."""

    def __init__(
        self,
        *,
        base_url: str = _LRCLIB_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._cache: dict[tuple[str, str, int], LyricsResult] = {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            transport=self._transport,
            timeout=8.0,
            headers={"User-Agent": "AtlasOS-Music/0.1 (https://github.com/purvik08/AtlasOS)"},
        )

    @staticmethod
    def _from_payload(track: str, artist: str, data: dict[str, Any]) -> LyricsResult:
        synced_raw = str(data.get("syncedLyrics") or "").strip()
        plain_raw = str(data.get("plainLyrics") or "").strip()
        instrumental = bool(data.get("instrumental", False))
        lines = parse_lrc(synced_raw)
        if not plain_raw and lines:
            plain_raw = "\n".join(line.text for line in lines)
        elif not lines and plain_raw and not synced_raw:
            lines = [LyricLine(time_ms=0, text=t) for t in plain_raw.splitlines() if t.strip()]
        return LyricsResult(
            track=str(data.get("trackName") or track),
            artist=str(data.get("artistName") or artist),
            synced=bool(synced_raw and len(lines) > 0),
            lines=lines,
            plain_lyrics=plain_raw,
            instrumental=instrumental,
        )

    async def get_lyrics(
        self,
        *,
        track: str,
        artist: str,
        album: str = "",
        duration_ms: int = 0,
    ) -> LyricsResult:
        """Fetch synced or plain lyrics from LRCLIB for a track."""
        clean_track = track.strip()
        clean_artist = artist.strip()
        duration_s = max(0, round(duration_ms / 1000)) if duration_ms > 0 else 0
        if not clean_track or not clean_artist:
            return LyricsResult(track=track, artist=artist)

        cache_key = (clean_artist.lower(), clean_track.lower(), duration_s)
        if cache_key in self._cache:
            return self._cache[cache_key]

        params: dict[str, Any] = {
            "track_name": clean_track,
            "artist_name": clean_artist,
        }
        if album.strip():
            params["album_name"] = album.strip()
        if duration_s > 0:
            params["duration"] = duration_s

        result = LyricsResult(track=clean_track, artist=clean_artist)
        try:
            async with self._client() as client:
                resp = await client.get("/get", params=params)
                if resp.status_code == 200:
                    payload = resp.json()
                    if isinstance(payload, dict) and (payload.get("syncedLyrics") or payload.get("plainLyrics") or payload.get("instrumental")):
                        result = self._from_payload(clean_track, clean_artist, payload)
                if not result.synced and not result.plain_lyrics and not result.instrumental:
                    s_resp = await client.get(
                        "/search",
                        params={"track_name": clean_track, "artist_name": clean_artist},
                    )
                    if s_resp.status_code == 200:
                        items = s_resp.json()
                        if isinstance(items, list) and items:
                            # Prefer entry with syncedLyrics
                            best = next((it for it in items if it.get("syncedLyrics")), items[0])
                            result = self._from_payload(clean_track, clean_artist, best)
        except Exception as exc:
            logger.debug("LRCLIB lookup failed for %s - %s: %s", clean_artist, clean_track, exc)
            return result

        if len(self._cache) >= 256:
            oldest = next(iter(self._cache))
            del self._cache[oldest]
        self._cache[cache_key] = result
        return result
