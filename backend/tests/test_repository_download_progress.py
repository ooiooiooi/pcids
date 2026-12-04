import asyncio
import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.routers import repositories
from backend.utils.repository_download_progress import DownloadProgress


@pytest.mark.parametrize("target", ["local", "server"])
def test_download_reports_progress_only_to_the_request_owner(monkeypatch, target):
    app = FastAPI()
    app.include_router(repositories.router, prefix="/api/repositories")

    def current_user(request: Request):
        return SimpleNamespace(id=int(request.headers.get("x-user-id", "1")), get_permissions=lambda: ["all"])

    app.dependency_overrides[repositories.get_current_user] = current_user
    app.dependency_overrides[repositories.get_db] = lambda: None
    started, finish = Event(), Event()

    async def simulate_download(*_args, download_progress):
        download_progress.update("downloading", 200, 800)
        started.set()
        assert await asyncio.to_thread(finish.wait, 5)
        return {"code": 0, "message": "success", "data": {"size": 800}}

    monkeypatch.setattr(repositories, "_download_codearts_artifact", simulate_download)
    progress_id = uuid.uuid4().hex
    progress_url = f"/api/repositories/codearts/download/progress/{progress_id}"
    download_url = "/api/repositories/codearts/download/server"
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(client.post, download_url, json={"target": target, "progress_id": progress_id})
        try:
            assert started.wait(5)
            response = client.get(progress_url)
            assert response.headers["Cache-Control"] == "no-store"
            assert response.json()["data"] == {
                "stage": "downloading", "received_bytes": 200, "total_bytes": 800, "estimated_total": False,
            }
            assert client.get(progress_url, headers={"x-user-id": "2"}).json()["data"] is None
        finally:
            finish.set()
        assert pending.result(timeout=5).json()["data"]["size"] == 800
        assert client.get(progress_url).json()["data"] is None


@pytest.mark.parametrize("transport", ["ssh", "http", "local"])
def test_server_download_reports_transfer_stage_only_when_transferring(monkeypatch, tmp_path, transport):
    progress = DownloadProgress()
    progress.set_expected_bytes(8)
    artifact = tmp_path / "firmware.bin.pcenc"
    artifact.write_bytes(b"PCIDSENC1 payload")
    stored = SimpleNamespace(plaintext_size=8, md5="m", sha256="s")
    server_root = str(tmp_path / "server")

    async def download_context(*_args, **_kwargs):
        return {}, ""

    def assert_transfer_stage():
        assert progress.snapshot() == {
            "stage": "transferring", "received_bytes": 0, "total_bytes": None, "estimated_total": False,
        }

    def transfer_ssh(*_args):
        assert_transfer_stage()
        return f"{server_root}/firmware.bin.pcenc", "192.0.2.1:22"

    def transfer_http(request, *, timeout):
        assert_transfer_stage()
        assert artifact.read_bytes() in request.data
        return nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(repositories, "_ensure_project_member_seed", lambda *_: None)
    monkeypatch.setattr(repositories, "_require_project_permission", lambda *_: None)
    monkeypatch.setattr(repositories, "_build_codearts_download_context_async", download_context)
    monkeypatch.setattr(repositories, "_resolve_codearts_download_auth",
                        lambda *_: {"mode": "public", "token": None, "username": None, "password": None})
    monkeypatch.setattr(repositories, "_get_repository_download_root", lambda: tmp_path)
    monkeypatch.setattr(repositories, "build_encrypted_artifact_path", lambda *_: str(artifact))
    monkeypatch.setattr(repositories, "_encrypt_remote_artifact_to_storage", lambda **_: stored)
    monkeypatch.setattr(repositories, "_get_repository_download_config", lambda: {})
    monkeypatch.setattr(repositories, "_get_repository_server_storage_root", lambda: server_root)
    monkeypatch.setattr(repositories, "_get_repository_server_transport_config", lambda: {
        "transport": transport, "host": "192.0.2.1", "port": 22, "username": "user", "server_os": "linux",
    })
    monkeypatch.setattr(repositories, "_transfer_repository_artifact_via_ssh", transfer_ssh)
    monkeypatch.setattr(repositories.urllib.request, "urlopen", transfer_http)

    result = asyncio.run(repositories._download_codearts_artifact(
        {"project_id": "test", "download_uri": "https://example.invalid/firmware.bin", "target": "server"},
        None, SimpleNamespace(id=1), download_progress=progress,
    ))
    assert result["data"]["location_state"]["storage_location"] == ("local" if transport == "local" else "server")
    assert progress.snapshot()["stage"] == ("saving" if transport == "local" else "finalizing")


def test_remote_download_counts_bytes_read_from_the_source(monkeypatch):
    upstream = io.BytesIO(b"abcdefgh")
    upstream.headers = {"Content-Length": "8"}
    progress = DownloadProgress()
    monkeypatch.setattr(repositories, "_open_remote_download_stream", lambda *_args, **_kwargs: upstream)

    def encrypt(source, _path, *, original_name, on_progress):
        assert source.read(2) == b"ab"
        on_progress(2)
        assert progress.snapshot()["received_bytes"] == 2
        assert progress.snapshot()["total_bytes"] == 8
        assert source.read() == b"cdefgh"
        on_progress(8)
        return "stored"

    monkeypatch.setattr(repositories, "store_encrypted_artifact", encrypt)
    assert repositories._encrypt_remote_artifact_to_storage(
        download_uri="https://example.invalid/file", destination_path="file.pcenc", original_name="file",
        download_progress=progress,
    ) == "stored"
    assert progress.snapshot()["received_bytes"] == 8
    assert upstream.closed


def test_browser_download_keeps_observed_bytes_when_the_partial_file_moves(tmp_path):
    progress = DownloadProgress()
    progress.set_expected_bytes(800)
    progress.watch_browser_download(tmp_path)
    assert progress.snapshot()["stage"] == "browser"
    partial = tmp_path / "incoming.crdownload"
    partial.write_bytes(b"a" * 200)
    assert progress.snapshot() == {
        "stage": "downloading", "received_bytes": 200, "total_bytes": 800, "estimated_total": True,
    }
    partial.unlink()
    assert progress.snapshot()["received_bytes"] == 200
