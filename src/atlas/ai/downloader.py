"""Model downloader for Atlas OS (hardened N-03 / H-06).

Handles fetching GGUF model files from allow-listed HTTPS sources (Hugging Face
Hub) into ``models_dir`` with:
- Filename sanitization & path-traversal prevention
- URL scheme/host allow-list + DNS private/loopback IP SSRF blocking
- Redirect target re-validation
- Optional SHA-256 verification and atomic file placement
- Respect for the ``ATLAS_OFFLINE=1`` egress kill-switch
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, int], Awaitable[None]]

_DEFAULT_ALLOWED_HOSTS = frozenset({
    "huggingface.co",
    "hf.co",
    "cdn-lfs.huggingface.co",
    "cdn-lfs-us-1.huggingface.co",
    "cdn-lfs-eu-1.huggingface.co",
})
_MAX_REDIRECTS = 5
_DEFAULT_MAX_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB


@dataclass
class DownloadResult:
    """Result of a completed (or failed) download attempt."""

    model_id: str
    success: bool
    path: Path = field(default_factory=Path)
    error: str = ""
    bytes_downloaded: int = 0
    sha256: str = ""


class DownloadError(Exception):
    """Raised when a download cannot be completed or fails security checks."""


def _is_disallowed_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _validate_source_url(url: str, allowed_hosts: frozenset[str]) -> None:
    """Ensure *url* is HTTPS, on an allow-listed host, and resolves only to public IPs."""
    if os.environ.get("ATLAS_OFFLINE", "").strip() == "1":
        raise DownloadError("Network downloads are disabled (ATLAS_OFFLINE=1)")

    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise DownloadError(f"Only HTTPS download URLs are allowed (got {parsed.scheme!r})")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise DownloadError("Download URL is missing a hostname")

    host_ok = hostname in allowed_hosts or any(
        hostname.endswith(f".{h}") for h in allowed_hosts
    )
    if not host_ok:
        raise DownloadError(f"Download host {hostname!r} is not in the allow-list")

    try:
        ipaddress.ip_address(hostname)
        if _is_disallowed_ip(hostname):
            raise DownloadError(f"Direct IP {hostname!r} is not permitted")
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise DownloadError(f"DNS resolution failed for {hostname!r}: {exc}") from exc
        for info in infos:
            ip_val = str(info[4][0]).split("%", 1)[0]
            if _is_disallowed_ip(ip_val):
                raise DownloadError(f"Host {hostname!r} resolved to disallowed IP {ip_val}") from None
    except DownloadError:
        raise


def _sanitize_destination(models_dir: Path, filename: str) -> Path:
    """Resolve destination path safely inside *models_dir* (N-03)."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        # Allow Path(filename).name only if caller did not attempt directory traversal
        if any(sep in filename for sep in ("/", "\\")) or ".." in filename:
            raise DownloadError(f"Unsafe filename rejected: {filename!r}")
    safe_name = Path(filename).name
    if not safe_name or safe_name in {".", ".."}:
        raise DownloadError(f"Invalid filename: {filename!r}")

    root = models_dir.resolve()
    dest = (root / safe_name).resolve()
    if not dest.is_relative_to(root):
        raise DownloadError(f"Destination escapes models_dir: {filename!r}")
    return dest


class ModelDownloader:
    """Downloads model files from allow-listed HTTPS sources into ``models_dir``."""

    def __init__(
        self,
        models_dir: str | Path = "./models",
        *,
        allowed_hosts: frozenset[str] | None = None,
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        self._models_dir = Path(models_dir)
        self._allowed_hosts = allowed_hosts if allowed_hosts is not None else _DEFAULT_ALLOWED_HOSTS
        self._max_bytes = max_bytes
        logger.debug("ModelDownloader initialised; target=%s", self._models_dir)

    async def download(
        self,
        model_id: str,
        source_url: str,
        *,
        filename: str | None = None,
        progress_callback: ProgressCallback | None = None,
        overwrite: bool = False,
        expected_sha256: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> DownloadResult:
        """Download a model file from *source_url* into ``models_dir``."""
        raw_filename = filename or self._filename_from_url(source_url, model_id)
        dest_path = _sanitize_destination(self._models_dir, raw_filename)
        _validate_source_url(source_url, self._allowed_hosts)

        self._models_dir.mkdir(parents=True, exist_ok=True)

        if dest_path.exists() and not overwrite:
            logger.info("ModelDownloader: '%s' already exists at %s; skipping.", model_id, dest_path)
            return DownloadResult(
                model_id=model_id,
                success=True,
                path=dest_path,
                bytes_downloaded=dest_path.stat().st_size,
            )

        logger.info("ModelDownloader: downloading '%s' from %s -> %s", model_id, source_url, dest_path)

        try:
            result = await self._stream_download(
                model_id=model_id,
                source_url=source_url,
                dest_path=dest_path,
                progress_callback=progress_callback,
                expected_sha256=expected_sha256,
                headers=headers,
            )
        except DownloadError:
            raise
        except Exception as exc:
            logger.error("ModelDownloader: download of '%s' failed: %s", model_id, exc)
            raise DownloadError(str(exc)) from exc

        return result

    async def download_from_huggingface(
        self,
        repo_id: str,
        filename: str,
        *,
        token: str | None = None,
        progress_callback: ProgressCallback | None = None,
        overwrite: bool = False,
        expected_sha256: str | None = None,
    ) -> DownloadResult:
        """Download a GGUF file from Hugging Face Hub."""
        if ".." in repo_id or repo_id.startswith("/"):
            raise DownloadError(f"Invalid Hugging Face repo_id: {repo_id!r}")
        safe_file = Path(filename).name
        if safe_file != filename:
            raise DownloadError(f"Unsafe Hugging Face filename: {filename!r}")

        url = f"https://huggingface.co/{repo_id}/resolve/main/{safe_file}"
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        model_id = Path(safe_file).stem
        return await self.download(
            model_id=model_id,
            source_url=url,
            filename=safe_file,
            progress_callback=progress_callback,
            overwrite=overwrite,
            expected_sha256=expected_sha256,
            headers=headers,
        )

    async def _stream_download(
        self,
        model_id: str,
        source_url: str,
        dest_path: Path,
        progress_callback: ProgressCallback | None,
        expected_sha256: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> DownloadResult:
        import httpx

        chunk_size = 1024 * 1024
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        hasher = hashlib.sha256()
        downloaded = 0

        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(connect=30.0, read=300.0, write=30.0, pool=30.0),
        ) as client:
            current_url = source_url
            for _ in range(_MAX_REDIRECTS + 1):
                _validate_source_url(current_url, self._allowed_hosts)
                req_headers = headers if current_url == source_url else None
                async with client.stream("GET", current_url, headers=req_headers) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise DownloadError("Redirect missing Location header")
                        current_url = str(response.url.join(location))
                        continue

                    response.raise_for_status()
                    total_bytes = int(response.headers.get("content-length", 0))
                    if total_bytes > self._max_bytes:
                        raise DownloadError(f"Remote file size {total_bytes} exceeds max_bytes")

                    try:
                        with open(tmp_path, "wb") as f:  # noqa: ASYNC230
                            async for chunk in response.aiter_bytes(chunk_size=chunk_size):
                                downloaded += len(chunk)
                                if downloaded > self._max_bytes:
                                    raise DownloadError("Downloaded data exceeds max_bytes limit")
                                hasher.update(chunk)
                                f.write(chunk)
                                if progress_callback:
                                    await progress_callback(model_id, downloaded, total_bytes)
                    except Exception:
                        tmp_path.unlink(missing_ok=True)
                        raise
                    break
            else:
                raise DownloadError("Exceeded maximum HTTP redirects")

        digest = hasher.hexdigest()
        if expected_sha256 and digest.lower() != expected_sha256.lower():
            tmp_path.unlink(missing_ok=True)
            raise DownloadError(
                f"SHA-256 mismatch for {dest_path.name}: expected {expected_sha256}, got {digest}"
            )

        os.replace(str(tmp_path), str(dest_path))
        return DownloadResult(
            model_id=model_id,
            success=True,
            path=dest_path,
            bytes_downloaded=downloaded,
            sha256=digest,
        )

    @staticmethod
    def _filename_from_url(url: str, model_id: str) -> str:
        segment = urlparse(url).path.rstrip("/").split("/")[-1]
        if segment and "." in segment:
            return segment
        return f"{model_id}.gguf"

    def __repr__(self) -> str:
        return f"ModelDownloader(models_dir={self._models_dir!r})"
