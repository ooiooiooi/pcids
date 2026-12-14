import os
from pathlib import Path
import shutil
import subprocess

import pytest

from backend.scripts.injections.storage_full import build_remote_script


def run_storage(tmp_path, blocks, **overrides):
    location = (tmp_path / "test volume").as_posix()
    if os.name == "nt":
        shell = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
        if not shell.exists():
            pytest.skip("requires Git Bash on Windows")
        location = "/" + location[0].lower() + location[2:]
    else:
        shell = shutil.which("sh")
    config = {"location": "custom", "custom_location": location, "strategy": "manual", **overrides}
    # Only substitute df. Exercise the real split, dd and cleanup in a tiny test directory.
    mock_df = """
df() {
  [ "$1" = "-Pk" ] && [ "$2" = "$LOCATION" ] || return 1
  printf 'Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/test %s 0%% /test\n' "$TEST_BLOCKS"
}
"""
    return subprocess.run(
        [shell, "-c", mock_df + build_remote_script(config, "42")],
        cwd=tmp_path, env={**os.environ, "TEST_BLOCKS": blocks},
        capture_output=True, encoding="utf-8", timeout=15,
    )


@pytest.mark.parametrize(("method", "size", "expected_kib"), [
    ("single", "50%", [1600]),
    ("multi", 80, [560] * 5),
    ("multi", 11, [8] * 5),
])
def test_fills_only_gap_using_used_blocks_not_reserved_space(tmp_path, method, size, expected_kib):
    result = run_storage(tmp_path, "4000 400 3400", method=method, size=size)
    assert result.returncode == 0, result.stdout + result.stderr
    files = (tmp_path / "test volume").glob(".pcids_storage_full_42.*.bin")
    assert sorted(f.stat().st_size for f in files) == [n * 1024 for n in expected_kib]


@pytest.mark.parametrize("used", [500, 700, 1000])
def test_already_at_target_skips_writes(tmp_path, used):
    result = run_storage(tmp_path, f"1000 {used} {1000 - used}", size=50)
    assert result.returncode == 0 and "无需填充" in result.stdout
    assert not list(tmp_path.rglob("*.bin"))


@pytest.mark.parametrize(("blocks", "code"), [("1000 100 350", 23), ("1000 - 900", 22), ("0 0 0", 22)])
def test_unavailable_or_invalid_space_stops_before_writing(tmp_path, blocks, code):
    result = run_storage(tmp_path, blocks, size=50)
    assert result.returncode == code
    assert not list(tmp_path.rglob("*.bin"))


def test_custom_target_auto_cleanup(tmp_path):
    result = run_storage(tmp_path, "1000 401 599", size="custom", custom_size=63, method="multi", strategy="auto")
    assert result.returncode == 0 and "本次需填充 229 KiB" in result.stdout
    assert not list(tmp_path.rglob("*.bin"))


@pytest.mark.parametrize("size", [0, 100, 12.5, "invalid"])
def test_invalid_target_rejected(size):
    with pytest.raises(ValueError, match="目标占用率"):
        build_remote_script({"size": size}, "42")
