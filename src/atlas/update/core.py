"""Update system for Atlas OS (hardened C-05).

Provides GitHub releases checking, fail-closed checksum & Ed25519 signature
verification, downgrade refusal, and atomic installation.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import platform
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)


@dataclass
class ReleaseInfo:
    """GitHub release information."""

    version: str
    tag_name: str
    name: str
    body: str
    published_at: str
    prerelease: bool
    draft: bool
    assets: list[dict[str, Any]]
    html_url: str

    @classmethod
    def from_github_api(cls, data: dict[str, Any]) -> ReleaseInfo:
        return cls(
            version=data.get("tag_name", "").lstrip("v"),
            tag_name=data.get("tag_name", ""),
            name=data.get("name", ""),
            body=data.get("body", ""),
            published_at=data.get("published_at", ""),
            prerelease=data.get("prerelease", False),
            draft=data.get("draft", False),
            assets=data.get("assets", []),
            html_url=data.get("html_url", ""),
        )


@dataclass
class ReleaseAsset:
    """Release asset with metadata."""

    name: str
    size: int
    download_url: str
    content_type: str
    checksum: str | None = None
    checksum_type: str = "sha256"


class UpdateManager:
    """Manages opt-in Atlas OS updates from signed GitHub releases."""

    def __init__(
        self,
        repo: str = "purvik08/AtlasOS",
        current_version: str = "0.1.0",
        install_dir: str | Path | None = None,
        trusted_public_key_b64: str | None = None,
    ) -> None:
        self.repo = repo
        self.current_version = current_version
        self.install_dir = Path(install_dir) if install_dir else Path(sys.prefix)
        self.trusted_public_key_b64 = trusted_public_key_b64 or os.environ.get("ATLAS_UPDATE_PUBLIC_KEY", "")
        self.api_base = f"https://api.github.com/repos/{repo}"
        self.releases_url = f"{self.api_base}/releases"

    def _assert_online(self) -> None:
        if os.environ.get("ATLAS_OFFLINE", "").strip() == "1":
            raise RuntimeError("Updates are disabled in offline mode (ATLAS_OFFLINE=1)")

    async def check_for_updates(self, include_prerelease: bool = False) -> ReleaseInfo | None:
        self._assert_online()
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(f"{self.releases_url}/latest")
                if response.status_code == 404:
                    return None
                response.raise_for_status()
                release = ReleaseInfo.from_github_api(response.json())

                if release.prerelease and not include_prerelease:
                    return None
                if self._version_compare(release.version, self.current_version) <= 0:
                    return None
                return release
        except Exception:
            logger.exception("Failed to check for updates")
            return None

    async def list_releases(
        self, limit: int = 10, include_prerelease: bool = False
    ) -> list[ReleaseInfo]:
        self._assert_online()
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(self.releases_url, params={"per_page": limit})
                response.raise_for_status()
                releases = []
                for release_data in response.json():
                    release = ReleaseInfo.from_github_api(release_data)
                    if release.prerelease and not include_prerelease:
                        continue
                    releases.append(release)
                return releases
        except Exception:
            logger.exception("Failed to list releases")
            return []

    def _version_compare(self, v1: str, v2: str) -> int:
        def parse(v: str) -> list[int]:
            return [int(x) for x in v.split(".") if x.isdigit()]

        p1, p2 = parse(v1), parse(v2)
        for a, b in zip(p1, p2, strict=False):
            if a > b:
                return 1
            if a < b:
                return -1
        if len(p1) > len(p2):
            return 1
        if len(p1) < len(p2):
            return -1
        return 0

    def _get_platform_asset_name(self) -> str:
        system = platform.system().lower()
        machine = platform.machine().lower()
        if system == "linux":
            if "aarch64" in machine or "arm64" in machine:
                return "atlas-os-linux-arm64"
            return "atlas-os-linux-amd64"
        if system == "darwin":
            if "arm64" in machine:
                return "atlas-os-macos-arm64"
            return "atlas-os-macos-amd64"
        if system == "windows":
            return "atlas-os-windows-amd64.exe"
        return "atlas-os"

    async def download_release(
        self,
        release: ReleaseInfo,
        target_dir: str | Path | None = None,
        verify_checksum: bool = True,
        require_signature: bool = True,
    ) -> Path:
        """Download release asset with downgrade check, fail-closed checksum, and signature verification."""
        self._assert_online()

        if self._version_compare(release.version, self.current_version) <= 0:
            raise ValueError(
                f"Refusing downgrade or identical version: {release.version} <= {self.current_version}"
            )

        asset_name = self._get_platform_asset_name()
        asset: ReleaseAsset | None = None
        for a in release.assets:
            if asset_name in a.get("name", ""):
                safe_name = Path(a["name"]).name
                if not safe_name or safe_name != a["name"]:
                    raise ValueError(f"Unsafe release asset name: {a['name']!r}")
                asset = ReleaseAsset(
                    name=safe_name,
                    size=a["size"],
                    download_url=a["browser_download_url"],
                    content_type=a["content_type"],
                )
                break

        if not asset:
            raise ValueError(f"No suitable asset found for platform: {asset_name}")

        dest_dir = Path(target_dir) if target_dir else Path(tempfile.gettempdir()) / "atlas-update"
        dest_dir.mkdir(parents=True, exist_ok=True)
        resolved_dir = dest_dir.resolve()
        target_path = (resolved_dir / asset.name).resolve()
        if not target_path.is_relative_to(resolved_dir):
            raise ValueError(f"Target path escapes update dir: {asset.name!r}")

        logger.info("Downloading %s (%d bytes)", asset.name, asset.size)

        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                async with client.stream("GET", asset.download_url) as response:
                    response.raise_for_status()
                    with target_path.open("wb") as f:
                        async for chunk in response.aiter_bytes(chunk_size=8192):
                            f.write(chunk)

                if verify_checksum:
                    checksum_file = None
                    for a in release.assets:
                        if a["name"] in {f"{asset.name}.sha256", "SHA256SUMS"}:
                            checksum_file = a
                            break
                    if not checksum_file:
                        raise ValueError(f"Missing required checksum asset for {asset.name}")
                    await self._verify_checksum(target_path, checksum_file, client)

                if require_signature:
                    await self._verify_signature(target_path, release, client)
        except Exception:
            target_path.unlink(missing_ok=True)
            raise

        return target_path

    async def _verify_checksum(
        self,
        file_path: Path,
        checksum_asset: dict[str, Any],
        client: httpx.AsyncClient,
    ) -> None:
        """Fail-closed SHA-256 verification."""
        async with client.stream("GET", checksum_asset["browser_download_url"]) as response:
            response.raise_for_status()
            checksum_content = (await response.aread()).decode("utf-8").strip()

        expected_hash: str | None = None
        for line in checksum_content.splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            if len(parts) == 1 and checksum_asset["name"] == f"{file_path.name}.sha256":
                expected_hash = parts[0]
                break
            if len(parts) >= 2 and Path(parts[-1].lstrip("*")).name == file_path.name:
                expected_hash = parts[0]
                break

        if not expected_hash:
            raise ValueError(f"Checksum entry for {file_path.name} missing from {checksum_asset['name']}")

        hasher = hashlib.sha256()
        with file_path.open("rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        actual_hash = hasher.hexdigest()

        if actual_hash.lower() != expected_hash.lower():
            raise ValueError(
                f"Checksum mismatch for {file_path.name}: expected {expected_hash}, got {actual_hash}"
            )
        logger.info("Checksum verified for %s", file_path.name)

    async def _verify_signature(
        self,
        file_path: Path,
        release: ReleaseInfo,
        client: httpx.AsyncClient,
    ) -> None:
        """Verify Ed25519 signature asset against trusted release public key (C-05)."""
        if not self.trusted_public_key_b64:
            raise ValueError("No trusted OTA public key configured; refusing unauthenticated update")

        sig_asset = None
        for a in release.assets:
            if a.get("name") in {f"{file_path.name}.sig", f"{file_path.name}.ed25519"}:
                sig_asset = a
                break
        if not sig_asset:
            raise ValueError(f"Missing required signature asset for {file_path.name}")

        async with client.stream("GET", sig_asset["browser_download_url"]) as response:
            response.raise_for_status()
            sig_raw = (await response.aread()).strip()

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        pub_bytes = base64.b64decode(self.trusted_public_key_b64)
        pub_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
        try:
            sig_bytes = base64.b64decode(sig_raw)
        except Exception:
            sig_bytes = sig_raw
        data = await asyncio.to_thread(file_path.read_bytes)
        pub_key.verify(sig_bytes, data)
        logger.info("Ed25519 signature verified for %s", file_path.name)

    def install_release(self, asset_path: Path) -> bool:
        system = platform.system().lower()
        try:
            if system in {"linux", "darwin"}:
                return self._install_unix(asset_path)
            if system == "windows":
                return self._install_windows(asset_path)
            logger.error("Unsupported platform for installation: %s", system)
            return False
        except Exception:
            logger.exception("Installation failed")
            return False

    def _install_unix(self, asset_path: Path) -> bool:
        """Install atomically within writable install_dir with rollback backup (no blanket sudo)."""
        target = self.install_dir / "bin" / "atlas"
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_suffix(".new")
        backup = target.with_suffix(".bak")

        shutil.copy2(asset_path, staging)
        staging.chmod(0o755)
        if target.exists():
            shutil.copy2(target, backup)
        os.replace(str(staging), str(target))
        logger.info("Atomically installed update to %s (rollback saved at %s)", target, backup)
        return True

    def _install_windows(self, asset_path: Path) -> bool:
        install_str = str(self.install_dir)
        target_dir = self.install_dir / "Scripts" if "Scripts" in install_str else self.install_dir
        target = target_dir / "atlas.exe"
        target_dir.mkdir(parents=True, exist_ok=True)
        staging = target.with_suffix(".new")
        shutil.copy2(asset_path, staging)
        os.replace(str(staging), str(target))
        logger.info("Installed to %s", target)
        return True

    async def update(self, include_prerelease: bool = False) -> bool:
        release = await self.check_for_updates(include_prerelease=include_prerelease)
        if not release:
            logger.info("Already up to date (%s)", self.current_version)
            return False
        asset_path = await self.download_release(release)
        return self.install_release(asset_path)


async def check_github_releases(repo: str, current_version: str) -> ReleaseInfo | None:
    """Quick check for updates."""
    manager = UpdateManager(repo=repo, current_version=current_version)
    return await manager.check_for_updates()


async def download_and_install(
    repo: str,
    current_version: str,
    version: str | None = None,
) -> bool:
    """Download and install a specific or latest signed release."""
    manager = UpdateManager(repo=repo, current_version=current_version)
    manager._assert_online()

    if version:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(f"{manager.releases_url}/tags/v{version}")
            response.raise_for_status()
            release = ReleaseInfo.from_github_api(response.json())
    else:
        release = await manager.check_for_updates()

    if not release:
        return False

    asset_path = await manager.download_release(release)
    return manager.install_release(asset_path)
