from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Optional


class DownloadProgress:
    def __init__(self):
        self._lock = Lock()
        self._stage = "connecting"
        self._received_bytes = 0
        self._expected_bytes = None
        self._total_bytes = None
        self._browser_download_dir = None

    def update(self, stage: str, received_bytes: int = 0, total_bytes: Optional[int] = None) -> None:
        with self._lock:
            self._stage = stage
            self._received_bytes = received_bytes
            self._total_bytes = total_bytes

    def watch_browser_download(self, directory: Path) -> None:
        with self._lock:
            self._stage = "browser"
            self._browser_download_dir = directory

    def set_expected_bytes(self, expected_bytes: Optional[int]) -> None:
        with self._lock:
            self._expected_bytes = expected_bytes if expected_bytes and expected_bytes > 0 else None

    def snapshot(self) -> dict:
        with self._lock:
            browser_directory = self._browser_download_dir if self._stage == "browser" else None

        if browser_directory is not None:
            # Playwright owns the download. Chromium writes its partial file in this per-request directory.
            observed = 0
            try:
                for file in browser_directory.iterdir():
                    try:
                        if file.is_file():
                            observed = max(observed, file.stat().st_size)
                    except OSError:
                        pass  # Chromium may rename the partial file while it is being polled.
            except OSError:
                pass
            with self._lock:
                if self._stage == "browser" and self._browser_download_dir == browser_directory:
                    self._received_bytes = max(self._received_bytes, observed)

        with self._lock:
            stage = self._stage
            received = self._received_bytes
            total = self._total_bytes
            expected = self._expected_bytes
        estimated = total is None and expected is not None and stage in {"browser", "downloading"}
        return {
            "stage": "downloading" if stage == "browser" and received else stage,
            "received_bytes": received,
            "total_bytes": expected if estimated else total,
            "estimated_total": estimated,
        }


_active_downloads: dict[tuple[int, str], DownloadProgress] = {}
_downloads_lock = Lock()


class DownloadProgressAlreadyTracked(RuntimeError):
    pass


@contextmanager
def track_download(user_id: int, progress_id: str):
    key = (user_id, progress_id)
    progress = DownloadProgress()
    with _downloads_lock:
        if key in _active_downloads:
            raise DownloadProgressAlreadyTracked()
        _active_downloads[key] = progress
    try:
        yield progress
    finally:
        with _downloads_lock:
            _active_downloads.pop(key, None)


def get_download_progress(user_id: int, progress_id: str) -> Optional[dict]:
    with _downloads_lock:
        progress = _active_downloads.get((user_id, progress_id))
    return progress.snapshot() if progress is not None else None
