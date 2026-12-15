import asyncio
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import Base, BurningTask, Repository
from backend.routers import tasks
from backend.utils import db as database
from backend.utils.ssh_client import SSHCommandResult, upload_ssh_install_files
from scripts import pcids_install


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/codearts-install/linux-package-install.sh"
BASH = (r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash")) or ""
SHA = "a" * 64


@pytest.mark.parametrize("os_type", ["kylin", "uos"])
@pytest.mark.parametrize("filename,output,error,expected_status", [
    ("app.DEB", "[INSTALL] verified sample-app 1.2.3", "", 2),
    ("app.deb", "[INSTALL] completed", "", 3),
    ("app.deb", "", "dpkg failed", 3),
    ("app.rpm", "[INSTALL] completed", "", 2),
    ("app.rpm", "", "rpm failed", 3),
    ("notes.txt", "", "", 2),
    ("notes.txt", "", "upload failed", 3),
])
def test_ssh_task_records_install_or_upload_result(tmp_path, monkeypatch, os_type, filename, output, error, expected_status):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(tasks, "get_task_runs_root", lambda: tmp_path / "runs")
    monkeypatch.setattr(tasks.asyncio, "sleep", AsyncMock())
    artifact = tmp_path / filename
    artifact.write_bytes(b"package")
    with sessions() as db:
        repo = Repository(name=filename, version="1.2.3", file_url=str(artifact),
                          file_detail_json=json.dumps({"local_exists": True, "local_path": str(artifact)}))
        db.add(repo)
        db.flush()
        task = BurningTask(
            software_name=filename, repository_id=repo.id, task_type="os", status=1, target_ip="192.0.2.2",
            config_json=json.dumps({"os_type": os_type, "install_source": "local", "install_dir": "/apps"}),
        )
        db.add(task)
        db.commit()
        task_id = task.id

    session = MagicMock()
    session.__enter__.return_value = session
    session.run.side_effect = [
        SSHCommandResult(True, "", "", ""),
        SSHCommandResult(not error, output, error, error),
    ]
    if error == "upload failed":
        session.upload.side_effect = OSError(error)
    monkeypatch.setattr(tasks, "SSHClientSession", Mock(return_value=session))
    monkeypatch.setitem(tasks.TASK_ACTIVE_RUN_TOKENS, task_id, "test")
    asyncio.run(tasks.simulate_burning_process(task_id, 0, "tester", None, "test"))
    with sessions() as db:
        task = db.get(BurningTask, task_id)
        assert task.status == expected_status, task.result
        if error:
            assert error in task.last_error
        if filename == "notes.txt":
            session.upload.assert_called_once()
            assert session.upload.call_args.args[1] == "/apps/notes.txt"
            assert session.run.call_count == 1
            assert ("文件推送成功，未执行安装" in task.result) is (not error)
            assert "安装完成。" not in task.result
        else:
            package, script = [call.args[1] for call in session.upload.call_args_list]
            assert package.endswith(artifact.suffix.lower())
            assert f"sh {script}" in session.run.call_args.args[0]
            assert f"rm -f -- {script} {package}" in session.run.call_args.args[0]
            assert "未执行安装" not in task.result
            if filename == "app.deb" and not error:
                assert "未取得目标机的 .deb 应用安装校验结果" in task.last_error
    engine.dispose()


@pytest.mark.parametrize("custom", [True, False])
def test_deb_with_missing_bundled_script_only_runs_explicit_custom_script(monkeypatch, tmp_path, custom):
    artifact = tmp_path / "app.deb"
    artifact.write_bytes(b"package")
    script = SimpleNamespace(content="exit 1", type="sh") if custom else None
    transfer = AsyncMock(return_value=(False, "custom output", "custom failure"))
    monkeypatch.setattr(tasks, "_execute_remote_transfer_with_project_ssh", transfer)
    monkeypatch.setattr(tasks, "_linux_install_script_path", lambda: tmp_path / "missing.sh")
    ok, log, reason = asyncio.run(tasks._execute_os_task(
        SimpleNamespace(id=42, target_ip="192.0.2.2", target_port=22),
        {"os_type": "uos"}, str(artifact), script, {}, 30,
    ))
    assert not ok
    if custom:
        assert transfer.await_args.kwargs["resolved_script"] is script
        assert transfer.await_args.kwargs["bundled_install_script"] is None
        assert reason == "custom failure"
    else:
        transfer.assert_not_called()
        assert "内置 Linux 安装脚本" in reason


def test_repository_metadata_uses_original_name_and_reference_not_task_path():
    repo = SimpleNamespace(name="release.IMG", sha256="b" * 64, file_detail_json=f'{{"checksums": {{"sha256": "{SHA}"}}}}')
    assert tasks._get_repository_image_metadata(repo) == ("release.IMG", "")
    repo.file_detail_json = f'{{"repository_reference_sha256": "{SHA}"}}'
    assert tasks._get_repository_image_metadata(repo) == ("release.IMG", SHA)
    repo.name = "release.deb"
    assert tasks._get_repository_image_metadata(repo) == ("", "")


def test_frozen_script_path_uses_installed_resources(monkeypatch, tmp_path):
    backend = tmp_path / "resources" / "backend" / "pcids_backend.exe"
    monkeypatch.setattr(tasks.sys, "frozen", True, raising=False)
    monkeypatch.setattr(tasks.sys, "executable", str(backend))
    assert tasks._linux_install_script_path() == (
        backend.parent.parent / "install-adapter" / "examples" / SCRIPT.name
    )


@pytest.mark.parametrize("failure", ["", "no-hash", "no-script", "unsupported"])
def test_desktop_ssh_image_does_not_use_upload_only_or_custom_script(monkeypatch, tmp_path, failure):
    artifact = tmp_path / "task-copy-without-extension"
    artifact.write_bytes(b"example")
    transfer = AsyncMock(return_value=(False, "remote stderr", "debugfs is missing on the target"))
    monkeypatch.setattr(tasks, "_execute_remote_transfer_with_project_ssh", transfer)
    if failure == "no-script":
        monkeypatch.setattr(tasks, "_linux_install_script_path", lambda: tmp_path / "missing.sh")
    result = asyncio.run(tasks._execute_os_task(
        SimpleNamespace(id=42, target_ip="192.0.2.2", target_port=22),
        {"os_type": "harmony" if failure == "unsupported" else "kylin"},
        str(artifact), SimpleNamespace(content="custom", type="sh"), {}, 30,
        image_metadata=("release.IMG", "" if failure == "no-hash" else SHA),
    ))
    assert result[0] is False
    if failure:
        transfer.assert_not_called()
        assert result[2]
        return
    assert result[2] == "debugfs is missing on the target"
    request = transfer.await_args.kwargs
    assert request["default_remote_command"] == ""
    assert request["bundled_install_script"] == SCRIPT.read_text(encoding="utf-8").strip()
    assert request["remote_env"]["PCIDS_ARTIFACT_NAME"] == "release.IMG"
    assert request["remote_env"]["PCIDS_ARTIFACT_SHA256"] == SHA
    assert request["remote_directory"] == "/tmp"
    assert request["remote_artifact_path"].startswith("/tmp/")
    assert request["remote_artifact_path"].endswith(".img")


def test_desktop_ssh_executes_uploaded_shared_script_and_propagates_failure(monkeypatch, tmp_path):
    artifact = tmp_path / "temporary-copy"
    artifact.write_bytes(b"image")
    uploaded = {}
    commands = []

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def upload(self, local_path, remote_path):
            uploaded[remote_path] = Path(local_path).read_bytes()

        def run(self, command, timeout):
            commands.append(command)
            if len(commands) == 1:
                return SimpleNamespace(success=True, stdout="", stderr="", reason="")
            return SimpleNamespace(success=False, stdout="", stderr="missing debugfs", reason="missing debugfs")

    monkeypatch.setattr(tasks, "SSHClientSession", Session)
    ok, log, reason = asyncio.run(tasks._execute_os_task(
        SimpleNamespace(id=42, target_ip="192.0.2.2", target_port=22),
        {"os_type": "uos"}, str(artifact), None, {}, 30,
        image_metadata=("app.img", SHA),
    ))
    assert not ok
    assert "missing debugfs" in log
    assert reason == "missing debugfs"
    remote_script = next(path for path in uploaded if path.endswith(".sh"))
    remote_image = next(path for path in uploaded if path.endswith(".img"))
    assert uploaded[remote_image] == b"image"
    assert uploaded[remote_script] == SCRIPT.read_text(encoding="utf-8").strip().encode()
    assert f"sh {remote_script}" in commands[-1]
    assert f"rm -f -- {remote_script} {remote_image}" in commands[-1]


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize("suffix", [".img", ".deb"])
def test_desktop_and_cli_require_installed_package_verification(monkeypatch, tmp_path, verified, suffix):
    artifact = tmp_path / f"release{suffix}"
    artifact.write_bytes(b"image")
    output = "[INSTALL] Extracting application.deb"
    if verified:
        output += "\n[INSTALL] verified sample-app 1.2.3\n[INSTALL] completed"

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def upload(self, local_path, remote_path):
            assert Path(local_path).is_file()
            if suffix == ".img":
                assert remote_path.startswith("/tmp/"), remote_path

        def run(self, command, timeout):
            if suffix == ".img":
                assert "mkdir -p /opt/" not in command, command
            return SimpleNamespace(success=True, stdout=output if "trap " in command else "", stderr="", reason="")

    monkeypatch.setattr(tasks, "SSHClientSession", Session)
    task = SimpleNamespace(id=42, target_ip="192.0.2.2", target_port=22)
    ok, log, reason = asyncio.run(tasks._execute_os_task(
        task, {"os_type": "kylin"}, str(artifact), None, {}, 30,
        image_metadata=(artifact.name, SHA) if suffix == ".img" else ("", ""),
    ))
    assert ok is verified
    assert output in log
    if not verified:
        assert f"未取得目标机的 {suffix} 应用安装校验结果" in reason

    monkeypatch.setattr(pcids_install, "SSHClientSession", Session)
    args = SimpleNamespace(
        target_host="192.0.2.2", target_port=22, username="root", auth_type="key", private_key="",
        install_dir="/opt/pcids-app", run_id="test-run", timeout_seconds=30,
    )
    logger = Mock()
    exit_code = pcids_install._run_remote_script(
        args, artifact, SCRIPT, {"PCIDS_ARTIFACT_NAME": artifact.name, "PCIDS_ARTIFACT_SHA256": SHA}, "", logger,
    )
    assert exit_code == (0 if verified else pcids_install.EXIT_EXECUTION_FAILED)
    if not verified:
        assert any("未取得目标机" in call.kwargs.get("message", "") for call in logger.emit.call_args_list)


@pytest.mark.parametrize("failed_upload", [1, 2])
def test_image_upload_cleans_partial_files_after_reconnecting(failed_upload):
    files = [("image", "/tmp/run-a.img"), ("script", "/tmp/run-a.sh")]
    remote_paths = {"/tmp/run-b.img"}
    commands = []
    upload_count = 0

    class BrokenSession:
        def upload(self, local_path, remote_path):
            nonlocal upload_count
            upload_count += 1
            remote_paths.add(remote_path)
            if upload_count == failed_upload:
                raise OSError("transfer interrupted")

        def run(self, command, timeout):
            raise OSError("session closed")

    class RecoverySession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def run(self, command, timeout):
            commands.append(command)
            remote_paths.difference_update(path for _, path in files)
            return SimpleNamespace(success=True)

    with pytest.raises(OSError, match="transfer interrupted"):
        upload_ssh_install_files(BrokenSession(), files, RecoverySession)
    assert commands == ["sh -lc 'rm -f -- /tmp/run-a.img /tmp/run-a.sh'"]
    assert remote_paths == {"/tmp/run-b.img"}


@pytest.mark.skipif(not Path(BASH).is_file(), reason="requires a POSIX shell")
@pytest.mark.parametrize(("scenario", "diagnostic"), [
    ("ok", "verified sample-app 1.2.3"),
    ("windows-manifest", "verified sample-app 1.2.3"),
    ("sudo-ok", "verified sample-app 1.2.3"),
    ("all", "verified sample-app 1.2.3"),
    ("foreign", "verified sample-app 1.2.3"),
    ("outer", "Image SHA-256 does not match"),
    ("partitioned", "Partitioned images are not supported"),
    ("missing", "Missing /application.deb"),
    ("inner", "application.deb SHA-256 does not match"),
    ("arch", "Package architecture amd64 is not enabled on target (arm64)"),
    ("dpkg", "dpkg failed"),
    ("sudo", "non-interactive sudo"),
    ("query", "version or status does not match"),
])
def test_shared_script_image_contract(tmp_path, scenario, diagnostic):
    # Shim only platform commands; hashes, shell control flow and cleanup are real.
    image = b"image bytes"
    payload = b"deb bytes"
    (tmp_path / "download.tmp").write_bytes(image)
    (tmp_path / "application.deb").write_bytes(payload)
    inner_hash = "0" * 64 if scenario == "inner" else hashlib.sha256(payload).hexdigest()
    manifest = f"{inner_hash}  application.deb\n".encode()
    if scenario == "windows-manifest":
        manifest = b"\xef\xbb\xbf" + manifest.replace(b"\n", b"\r\n")
    (tmp_path / "application.sha256").write_bytes(manifest)
    digest = "0" * 64 if scenario == "outer" else hashlib.sha256(image).hexdigest()
    result = _run_shared_script(tmp_path, scenario, "package.IMG", digest)
    assert diagnostic in result.stdout + result.stderr
    successful_scenarios = {"ok", "windows-manifest", "sudo-ok", "all", "foreign"}
    assert (result.returncode == 0) is (scenario in successful_scenarios)
    assert (tmp_path / "dpkg.log").exists() is (scenario in successful_scenarios | {"dpkg", "query"})
    assert (tmp_path / "debugfs.log").exists() is (scenario not in {"outer", "partitioned"})
    assert (tmp_path / "download.tmp").read_bytes() == image
    assert list(tmp_path.glob("tmp.*")) == []


@pytest.mark.skipif(not Path(BASH).is_file(), reason="requires a POSIX shell")
@pytest.mark.parametrize("filename,scenario,diagnostic", [
    ("app.DEB", "ok", "verified sample-app 1.2.3"),
    ("app.deb", "dpkg", "dpkg failed"),
    ("app.deb", "absent", "Installed package not found"),
    ("app.deb", "query", "version or status does not match"),
    ("app.deb", "unpacked", "version or status does not match"),
    ("app.RPM", "ok", "[INSTALL] completed"),
    ("app.rpm", "rpm", "rpm failed"),
])
def test_shared_script_direct_package(tmp_path, filename, scenario, diagnostic):
    (tmp_path / "download.tmp").write_bytes(b"package")
    result = _run_shared_script(tmp_path, scenario, filename)
    assert diagnostic in result.stdout + result.stderr
    assert (result.returncode == 0) is (scenario == "ok")
    assert ("[INSTALL] completed" in result.stdout) is (scenario == "ok")
    if filename.lower().endswith(".deb"):
        assert (tmp_path / "dpkg.log").read_text().strip() == "-i download.tmp"
    assert not (tmp_path / "debugfs.log").exists()


def _run_shared_script(tmp_path, scenario, filename, digest=""):
    (tmp_path / "installer.sh").write_bytes(SCRIPT.read_bytes().replace(b"\r\n", b"\n"))
    tools = tmp_path / "tools"
    tools.mkdir()
    commands = {
        "id": 'case "$SCENARIO" in sudo|sudo-ok) echo 1000;; *) echo 0;; esac',
        "sudo": (
            'test "$1" = -n && test "$2" = -- || exit 7; '
            'if [ "$SCENARIO" = sudo-ok ]; then shift 2; exec "$@"; fi; '
            'echo "sudo: a password is required" >&2; exit 1'
        ),
        "blkid": 'case "$3" in TYPE) echo ext4;; PTTYPE) [ "$SCENARIO" != partitioned ] || echo gpt;; esac',
        "debugfs": (
            'test "$1" = -R || exit 7; printf "%s\\n" "$2" >> "$FIXTURE/debugfs.log"; '
            'case "$2" in "dump /application.deb application.deb") '
            '[ "$SCENARIO" = missing ] || cp "$FIXTURE/application.deb" .;; '
            '"dump /application.sha256 application.sha256") cp "$FIXTURE/application.sha256" .;; *) exit 7;; esac'
        ),
        "dpkg-deb": (
            'case "$3" in Package) echo sample-app;; Version) echo 1.2.3;; Architecture) '
            'case "$SCENARIO" in all) echo all;; arch|foreign) echo amd64;; *) echo arm64;; esac;; '
            '*) exit 7;; esac'
        ),
        "dpkg": (
            'case "$1" in --print-architecture) echo arm64;; '
            '--print-foreign-architectures) if [ "$SCENARIO" = foreign ]; then echo amd64; fi;; '
            '-i) echo "$*" > "$FIXTURE/dpkg.log"; test "$SCENARIO" != dpkg;; *) exit 7;; esac'
        ),
        "dpkg-query": (
            'if [ "$SCENARIO" = foreign ]; then test "$4" = sample-app:amd64; else test "$4" = sample-app; fi || exit 7; '
            'if [ "$SCENARIO" = absent ]; then exit 1; fi; '
            'if [ "$SCENARIO" = unpacked ]; then printf "install ok unpacked\\t1.2.3"; exit 0; fi; '
            'if [ "$SCENARIO" = query ]; then printf "install ok installed\\t0.1"; '
            'else printf "install ok installed\\t1.2.3"; fi'
        ),
        "rpm": (
            'test "$*" = "-Uvh --replacepkgs download.tmp" || exit 7; '
            'if [ "$SCENARIO" = rpm ]; then echo "rpm failed" >&2; exit 1; fi'
        ),
    }
    for name, body in commands.items():
        tool = tools / name
        tool.write_bytes(f"#!/bin/sh\n{body}\n".encode())
        tool.chmod(0o755)
    return subprocess.run(
        [BASH, "-c", 'export FIXTURE="$PWD" TMPDIR="$PWD" PATH="$PWD/tools:$PATH"; sh installer.sh'],
        cwd=tmp_path, capture_output=True, text=True, timeout=20,
        env={
            **os.environ, "SCENARIO": scenario, "PCIDS_ARTIFACT_PATH": "download.tmp",
            "PCIDS_ARTIFACT_NAME": filename, "PCIDS_ARTIFACT_SHA256": digest,
            "INSTALL_DIR": "download.tmp",
        },
    )
