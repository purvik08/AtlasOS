"""Tests for ModelDownloader (hermetic/offline + traversal & SSRF checks)."""

from __future__ import annotations

import hashlib
import socket
from pathlib import Path

import httpx
import pytest

from atlas.ai.downloader import DownloadError, DownloadResult, ModelDownloader


def _mock_public_dns(monkeypatch, ip: str = "93.184.216.34") -> None:
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


@pytest.fixture
def downloader(tmp_path):
    return ModelDownloader(models_dir=tmp_path)


async def test_download_creates_file_with_mock_http(downloader, tmp_path, monkeypatch):
    _mock_public_dns(monkeypatch)
    payload = b"GGUF-MOCK-PAYLOAD"

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            content=payload,
            headers={"content-length": str(len(payload))},
        )
    )
    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

    result = await downloader.download(
        model_id="test-model",
        source_url="https://huggingface.co/org/repo/resolve/main/test-model.gguf",
        expected_sha256=hashlib.sha256(payload).hexdigest(),
    )
    assert isinstance(result, DownloadResult)
    assert result.success is True
    assert result.model_id == "test-model"
    assert result.path.exists()
    assert result.path.name == "test-model.gguf"
    assert result.bytes_downloaded == len(payload)


async def test_download_invokes_progress_callback(downloader, monkeypatch):
    _mock_public_dns(monkeypatch)
    payload = b"0123456789" * 10
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            content=payload,
            headers={"content-length": str(len(payload))},
        )
    )
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: orig_client(*a, transport=transport, **kw))

    progress_calls = []

    async def _on_progress(model_id, downloaded, total):
        progress_calls.append((model_id, downloaded, total))

    result = await downloader.download(
        model_id="progress-model",
        source_url="https://huggingface.co/org/repo/resolve/main/model.gguf",
        progress_callback=_on_progress,
    )
    assert result.success is True
    assert len(progress_calls) > 0
    assert progress_calls[-1][1] == progress_calls[-1][2]


async def test_download_skips_existing_file_when_overwrite_false(downloader, tmp_path, monkeypatch):
    _mock_public_dns(monkeypatch)
    dest = tmp_path / "existing.gguf"
    dest.write_bytes(b"\x00" * 50)

    result = await downloader.download(
        model_id="existing",
        source_url="https://huggingface.co/org/repo/resolve/main/existing.gguf",
        overwrite=False,
    )
    assert result.success is True
    assert result.bytes_downloaded == 50


async def test_download_from_huggingface_wrapper(downloader, monkeypatch):
    _mock_public_dns(monkeypatch)
    payload = b"GGUF-HF"
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            content=payload,
            headers={"content-length": str(len(payload))},
        )
    )
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: orig_client(*a, transport=transport, **kw))

    result = await downloader.download_from_huggingface(
        repo_id="TheBloke/Llama-2-7B-GGUF",
        filename="llama-2-7b.Q4_K_M.gguf",
    )
    assert result.success is True
    assert result.model_id == "llama-2-7b.Q4_K_M"
    assert result.path.name == "llama-2-7b.Q4_K_M.gguf"


async def test_download_rejects_traversal_and_ssrf(downloader, tmp_path):
    with pytest.raises(DownloadError):
        await downloader.download(
            model_id="x",
            source_url="https://huggingface.co/org/repo/resolve/main/a.gguf",
            filename="../escaped.gguf",
        )
    assert not (tmp_path.parent / "escaped.gguf").exists()

    with pytest.raises(DownloadError):
        await downloader.download(
            model_id="x",
            source_url="http://127.0.0.1:8000/a.gguf",
        )
