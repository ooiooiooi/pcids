from backend.utils.task_checkpoint import checkpoint_path, read_checkpoint, save_checkpoint
from backend.utils.task_execution import ExecutionMonitor


def test_checkpoint_survives_monitor_and_keeps_only_phase_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("PCIDS_DATA_DIR", str(tmp_path))
    monitor = ExecutionMonitor(17, checkpoint=lambda event: save_checkpoint(17, event))
    monitor.record("prepare", "running", "preparing", password="sensitive")
    monitor.record("script", "running", "starting")
    del monitor
    checkpoint = read_checkpoint(17)
    assert checkpoint["stage"] == "script"
    assert checkpoint["status"] == "running"
    assert "sensitive" not in checkpoint_path(17).read_text()
    assert read_checkpoint(18) is None


def test_invalid_checkpoint_and_failed_write_keep_execution_available(tmp_path, monkeypatch):
    monkeypatch.setenv("PCIDS_DATA_DIR", str(tmp_path))
    path = checkpoint_path(17)
    path.parent.mkdir()
    path.write_text("{")
    assert read_checkpoint(17) is None

    def unavailable(event):
        raise OSError("unavailable")

    monitor = ExecutionMonitor(17, checkpoint=unavailable)
    monitor.record("prepare", "running", "preparing")
    assert "preparing" in monitor.render()
