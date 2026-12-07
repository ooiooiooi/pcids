"""Persist the latest observed execution phase for operator diagnostics."""
import json
import os
from pathlib import Path
import tempfile

from backend.utils.app_paths import get_app_data_root


def checkpoint_path(task_id: int) -> Path:
    return get_app_data_root() / "task_checkpoints" / f"{task_id:d}.json"


def save_checkpoint(task_id, event):
    path = checkpoint_path(task_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {"stage": event.stage, "status": event.status, "timestamp_ms": event.ts_ms}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_checkpoint(task_id):
    try:
        data = json.loads(checkpoint_path(task_id).read_text(encoding="utf-8"))
        if (
            isinstance(data, dict)
            and isinstance(data.get("stage"), str)
            and isinstance(data.get("status"), str)
            and type(data.get("timestamp_ms")) is int
        ):
            return {key: data[key] for key in ("stage", "status", "timestamp_ms")}
    except (OSError, ValueError):
        pass
    return None
