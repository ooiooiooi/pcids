import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.models import Base, BurningTask, Record, Repository
from backend.routers import tasks
from backend.routers.auth import get_current_user
from backend.utils import db as database
from backend.utils.db import get_db


@pytest.fixture
def context(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    file = tmp_path / "firmware.app"
    file.write_bytes(b"new firmware")
    actual = hashlib.sha256(file.read_bytes()).hexdigest()
    with sessions() as db:
        repo = Repository(name=file.name, version="1.0", file_url=str(file), sha256=actual,
                          file_detail_json=json.dumps({"local_exists": True, "local_path": str(file)}))
        db.add(repo)
        db.flush()
        repo_id = repo.id
        db.add(BurningTask(software_name=file.name, repository_id=repo_id, status=2,
                           current_sha256="a" * 64, finished_at=datetime.utcnow()))
        db.commit()
    user = SimpleNamespace(id=1, username="admin", role=SimpleNamespace(data_scope="all"), get_permissions=lambda: ["all"])
    app = FastAPI()
    app.include_router(tasks.router, prefix="/api/tasks")
    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(tasks, "ensure_schema", lambda: None)
    config = {"task_type": "os", "os_type": "harmony", "connection_protocol": "HDC",
              "harmony_device_id": "test-device", "install_source": "local",
              "integrity": True, "version_check": True, "history_checksum": "forged"}
    payload = {"software_name": file.name, "repository_id": repo_id, "task_type": "os",
               "config_json": json.dumps(config), "auto_execute": False}
    return SimpleNamespace(client=TestClient(app), sessions=sessions, file=file,
                           payload=payload, user=user, repo_id=repo_id, actual=actual)


@pytest.mark.parametrize("task_type,status,verification,expected", [
    ("board", 2, True, True),
    ("board", 3, False, False),
    ("board", 2, None, None),
    ("os", 2, True, None),
])
def test_terminal_event_contains_saved_write_verification(context, monkeypatch, task_type, status, verification, expected):
    monkeypatch.setattr(database, "SessionLocal", context.sessions)
    with context.sessions() as db:
        task = db.query(BurningTask).one()
        task_id = task.id
        task.task_type = task_type
        task.status = status
        task.progress_percent = 100 if status == 2 else 88
        task.config_json = json.dumps({"_write_verify_result": verification})
        db.commit()

    response = context.client.get(f"/api/tasks/{task_id}/events")
    assert response.status_code == 200, response.text
    event, = response.text.splitlines()
    data = json.loads(event)["data"]
    assert data["status"] == status
    assert data["progress_percent"] == (100 if status == 2 else 88)
    assert data["write_verify_result"] is expected

    snapshot = context.client.get(f"/api/tasks/{task_id}/status")
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["data"]["write_verify_result"] is expected

    detail = context.client.get(f"/api/tasks/{task_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["write_verify_result"] is expected


@pytest.mark.parametrize("terminated_during_preparation", [False, True])
def test_early_execution_finalizes_status_time_and_history_together(context, monkeypatch, terminated_during_preparation):
    requested_at = datetime.now(timezone.utc).replace(tzinfo=None)
    started_at = requested_at - timedelta(seconds=1)
    with context.sessions() as db:
        task = BurningTask(software_name="fixture.hex", task_type="board", status=1, started_at=started_at)
        db.add(task)
        db.commit()
        task_id = task.id

    first_terminal = []

    def capture_terminal_commit(_session):
        if not first_terminal:
            with context.sessions() as db:
                persisted = db.get(BurningTask, task_id)
                if persisted.status in {3, 5}:
                    first_terminal.append((persisted.status, persisted.finished_at))

    def resolve_script(*_args, **_kwargs):
        if terminated_during_preparation:
            with context.sessions() as db:
                running = db.get(BurningTask, task_id)
                running.status = 4
                running.termination_requested_at = requested_at
                running.termination_reason = "用户终止"
                db.commit()
        return None

    monkeypatch.setattr(database, "SessionLocal", context.sessions)
    monkeypatch.setattr(tasks, "_resolve_task_script", resolve_script)
    run_token = "early-terminal-test"
    tasks.TASK_ACTIVE_RUN_TOKENS[task_id] = run_token
    event.listen(context.sessions, "after_commit", capture_terminal_commit)
    try:
        asyncio.run(tasks.simulate_burning_process(task_id, 1, "admin", None, run_token))
    finally:
        event.remove(context.sessions, "after_commit", capture_terminal_commit)
        tasks.TASK_ACTIVE_RUN_TOKENS.pop(task_id, None)

    status, finished_at = first_terminal[0]
    assert status == (5 if terminated_during_preparation else 3)
    assert finished_at is not None and finished_at >= started_at
    response = context.client.get(f"/api/tasks/{task_id}/events")
    assert response.status_code == 200, response.text
    assert json.loads(response.text)["data"]["finished_at"] == tasks._task_display_time(finished_at).isoformat()
    with context.sessions() as db:
        record = db.query(Record).one()
        assert record.result == ("终止" if terminated_during_preparation else "失败")
        log = json.loads(record.log_data)
        expected = tasks._task_display_time(requested_at).isoformat() if terminated_during_preparation else None
        assert log["termination_requested_at"] == expected


def token(context, baseline_checksum="a" * 64):
    response = context.client.post("/api/tasks/preflight", json=context.payload)
    assert response.status_code == 200, response.text
    checks = response.json()["data"]
    assert checks["sha256"] == context.actual
    assert checks["baseline"] == baseline_checksum
    assert checks["version_mismatch"] and checks["integrity_passed"]
    return checks["override_token"]


@pytest.mark.parametrize("history_source", ["same_row", "same_name", "detached_record", "version_only"])
def test_same_name_version_change_requires_confirmation_even_with_unchanged_file(context, history_source):
    with context.sessions() as db:
        repo = db.get(Repository, context.repo_id)
        repo.project_key = "proj-local"
        repo.version = "2.0"
        baseline = db.query(BurningTask).one()
        baseline.current_sha256 = None if history_source == "version_only" else context.actual
        if history_source == "detached_record":
            baseline.repository_id = None
            db.add(Record(project_key=repo.project_key, software_name=repo.name, result="成功",
                          operation_time=datetime.now(),
                          log_data=json.dumps({"task_id": baseline.id, "software_version": "1.0"})))
        else:
            baseline.report_snapshot_json = json.dumps({"software_version": "1.0"})
        if history_source == "same_name":
            old_repo = Repository(name=repo.name, project_key=repo.project_key, version="1.0")
            db.add(old_repo)
            db.flush()
            baseline.repository_id = old_repo.id
        unrelated = Repository(name=repo.name, project_key="proj-other", version="2.0")
        db.add(unrelated)
        db.flush()
        db.add(BurningTask(software_name=repo.name, repository_id=unrelated.id, status=2,
                           current_sha256=context.actual, finished_at=datetime.now(),
                           report_snapshot_json=json.dumps({"software_version": "2.0"})))
        db.commit()

    baseline_status = context.client.get("/api/tasks/version-baseline", params={"repository_id": context.repo_id})
    assert baseline_status.json()["data"]["has_baseline"] is True
    preflight = context.client.post("/api/tasks/preflight", json=context.payload)
    assert preflight.status_code == 200, preflight.text
    checks = preflight.json()["data"]
    assert checks["history_version"] == "1.0" and checks["current_version"] == "2.0"
    assert checks["version_mismatch"] and checks["integrity_passed"]
    assert context.client.post("/api/tasks", json=context.payload).status_code == 409

    with context.sessions() as db:
        db.get(Repository, context.repo_id).version = "3.0"
        db.commit()
    rejected = context.client.post("/api/tasks", json={**context.payload, "override_token": checks["override_token"]})
    assert rejected.status_code == 409
    with context.sessions() as db:
        db.get(Repository, context.repo_id).version = "1.0"
        db.commit()
    unchanged = context.client.post("/api/tasks/preflight", json=context.payload).json()["data"]
    assert not unchanged["version_mismatch"]


def test_confirmation_creates_one_task_without_failed_draft(context):
    before = token(context)
    with context.sessions() as db:
        assert db.query(BurningTask).count() == 1
    response = context.client.post("/api/tasks", json={**context.payload, "override_token": before})
    assert response.status_code == 200, response.text
    with context.sessions() as db:
        assert db.query(BurningTask).count() == 2
        task = db.query(BurningTask).order_by(BurningTask.id.desc()).first()
        assert task.status == 0 and task.override_confirmed == 1
        assert task.history_checksum == "a" * 64


def test_client_override_flag_without_permission_cannot_bypass(context):
    context.user.get_permissions = lambda: ["burning:add"]
    response = context.client.post("/api/tasks", json={**context.payload, "override_confirmed": 1})
    assert response.status_code == 403
    with context.sessions() as db:
        assert db.query(BurningTask).count() == 1


def test_mismatch_without_confirmation_returns_409_and_no_draft(context):
    response = context.client.post("/api/tasks", json=context.payload)
    assert response.status_code == 409
    with context.sessions() as db:
        assert db.query(BurningTask).count() == 1


@pytest.mark.parametrize("change", ["file", "baseline", "configuration", "user"])
def test_confirmation_invalidates_when_bound_input_changes(context, change):
    confirmation = token(context)
    payload = dict(context.payload)
    if change == "file":
        context.file.write_bytes(b"modified firmware")
    elif change == "baseline":
        with context.sessions() as db:
            db.add(BurningTask(software_name=context.file.name, repository_id=context.repo_id,
                               status=2, current_sha256="b" * 64, finished_at=datetime.utcnow()))
            db.commit()
    elif change == "configuration":
        config = json.loads(payload["config_json"])
        config["harmony_device_id"] = "another-device"
        payload["config_json"] = json.dumps(config)
    else:
        context.user.id = 2
    response = context.client.post("/api/tasks", json={**payload, "override_token": confirmation})
    assert response.status_code == 409, response.text


def test_missing_offline_file_never_downloads_online(context, monkeypatch):
    confirmation = token(context)
    context.file.unlink()
    def forbidden(*args, **kwargs):
        pytest.fail("Offline submission attempted an online download")
    monkeypatch.setattr(tasks, "_download_repository_artifact_to_local_storage", forbidden)
    response = context.client.post("/api/tasks", json={**context.payload, "override_token": confirmation})
    assert response.status_code == 400
    assert "离线文件" in response.json()["detail"]


def test_again_uses_current_baseline_and_actual_hashes(context):
    confirmation = token(context)
    created = context.client.post("/api/tasks", json={**context.payload, "override_token": confirmation})
    task_id = created.json()["data"]["id"]
    response = context.client.post(f"/api/tasks/{task_id}/preflight")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["sha256"] == context.actual


@pytest.mark.parametrize("confirmation_state", ["missing", "stale", "valid"])
def test_legacy_override_requires_current_confirmation_without_mutating_history(context, confirmation_state):
    confirmation = token(context)
    created = context.client.post("/api/tasks", json={**context.payload, "override_token": confirmation})
    task_id = created.json()["data"]["id"]
    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        task.override_confirmed = 0
        config = json.loads(task.config_json)
        config.pop("_override_token", None)
        task.config_json = json.dumps(config)
        db.commit()
        original_config = task.config_json
    preflight = context.client.post(f"/api/tasks/{task_id}/preflight").json()["data"]
    if confirmation_state == "stale":
        context.file.write_bytes(b"changed after confirmation")
    response = context.client.post(f"/api/tasks/{task_id}/override", json=(
        {} if confirmation_state == "missing" else {"override_token": preflight["override_token"]}
    ))
    assert response.status_code == (200 if confirmation_state == "valid" else 409), response.text
    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        assert task.status == 0
        assert task.override_confirmed == int(confirmation_state == "valid")
        if confirmation_state != "valid":
            assert task.config_json == original_config
        assert db.query(BurningTask).count() == 2


def test_hash_failure_has_priority_over_version_and_integrity(context, monkeypatch):
    def cannot_hash(*args):
        raise OSError("unreadable")
    monkeypatch.setattr(tasks, "_compute_decrypted_artifact_hashes", cannot_hash)
    response = context.client.post("/api/tasks/preflight", json=context.payload)
    assert response.status_code == 400
    assert response.json()["detail"].startswith("制品校验值计算失败")


def test_double_failure_confirmation_records_hashes_without_device_execution(context, monkeypatch):
    with context.sessions() as db:
        db.query(Repository).filter(Repository.id == context.repo_id).first().sha256 = "b" * 64
        db.commit()
    def forbidden(*args, **kwargs):
        pytest.fail("Failed integrity must never schedule device execution")
    monkeypatch.setattr(tasks, "_start_task_execution", forbidden)
    preflight = context.client.post("/api/tasks/preflight", json=context.payload).json()["data"]
    assert preflight["version_mismatch"] and not preflight["integrity_passed"]
    assert preflight["override_token"]
    created = context.client.post("/api/tasks", json={
        **context.payload, "auto_execute": True, "override_token": preflight["override_token"],
    })
    assert created.status_code == 200, created.text
    assert created.json()["data"]["status"] == 3
    assert created.json()["data"]["auto_executed"] is False
    task_id = created.json()["data"]["id"]
    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        assert task.current_sha256 == context.actual
        assert task.current_md5 == hashlib.md5(context.file.read_bytes()).hexdigest()
        assert task.last_error == "完整性校验失败"
        assert not task.rollback_count and not task.attempt_count
    again_token = context.client.post(f"/api/tasks/{task_id}/preflight").json()["data"]["override_token"]
    again = context.client.post(f"/api/tasks/{task_id}/execute", json={"override_token": again_token})
    assert again.status_code == 200, again.text
    assert again.json()["data"]["id"] != task_id
    with context.sessions() as db:
        assert db.get(BurningTask, again.json()["data"]["id"]).status == 3


@pytest.mark.parametrize("change", ["expiry", "permission", "revision"])
def test_confirmation_rejects_expiry_permission_and_execution_revision(context, monkeypatch, change):
    confirmation = token(context)
    expected_status = 409
    if change == "expiry":
        from jose import jwt
        claims = jwt.decode(confirmation, tasks.SECRET_KEY, algorithms=[tasks.ALGORITHM])
        claims["exp"] = 1
        confirmation = jwt.encode(claims, tasks.SECRET_KEY, algorithm=tasks.ALGORITHM)
    elif change == "permission":
        context.user.get_permissions = lambda: ["burning:add"]
        expected_status = 403
    else:
        monkeypatch.setattr(tasks, "_execution_revision", lambda *_: "changed-script-content")
    response = context.client.post("/api/tasks", json={**context.payload, "override_token": confirmation})
    assert response.status_code == expected_status, response.text


def test_preflight_removes_only_newly_downloaded_copy(context, monkeypatch):
    from backend.routers import repositories
    monkeypatch.setattr(repositories, "_repository_allowed_roots", lambda: [str(context.file.parent)])
    config = json.loads(context.payload["config_json"])
    config.update(install_source="codearts", keep_local=True)
    context.payload["config_json"] = json.dumps(config)
    context.file.unlink()
    with context.sessions() as db:
        repo = db.get(Repository, context.repo_id)
        repo.file_detail_json = json.dumps({"local_exists": False})
        repo.file_url = None
        db.commit()
    def download(db, repo, user):
        context.file.write_bytes(b"new firmware")
        tasks._apply_repository_location_state(repo, {}, local_exists=True, local_path=str(context.file),
                                               server_exists=False, server_path=None, server_target=None)
        db.commit()
        return repo
    monkeypatch.setattr(tasks, "_download_repository_artifact_to_local_storage", download)
    response = context.client.post("/api/tasks/preflight", json=context.payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["sha256"] == context.actual
    assert not context.file.exists()
    with context.sessions() as db:
        state = tasks._get_repository_location_state(db.get(Repository, context.repo_id), {})
        assert not state["local_exists"]
        assert db.query(BurningTask).count() == 1


def test_missing_runtime_local_source_never_falls_back_to_server(context, monkeypatch):
    with context.sessions() as db:
        repo = db.get(Repository, context.repo_id)
        detail = json.loads(repo.file_detail_json)
        detail.update(server_exists=True, server_path="/remote/firmware.pcenc")
        repo.file_detail_json = json.dumps(detail)
        db.commit()
        context.file.unlink()
        def forbidden(*args, **kwargs):
            pytest.fail("Local offline source was replaced with another source")
        monkeypatch.setattr(tasks, "_download_repository_artifact_from_server_storage", forbidden)
        monkeypatch.setattr(tasks, "_download_repository_artifact_to_local_storage", forbidden)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            tasks._ensure_repository_local_file_available_for_runtime(
                db, repo, context.user, config={"install_source": "local"},
            )
        assert error.value.status_code == 400


@pytest.mark.parametrize("change", [
    "unchanged", "version_only", "changed_version", "file", "baseline", "revision", "hash", "permission", "disabled", "token_version",
])
def test_execution_rechecks_confirmation_and_never_retries_deterministic_failure(context, monkeypatch, change):
    import asyncio
    from backend.models import User, Role, Permission
    from backend.utils import db as database
    config = json.loads(context.payload["config_json"])
    config["retries"] = 3
    context.payload["config_json"] = json.dumps(config)
    if change in {"version_only", "changed_version"}:
        with context.sessions() as db:
            baseline = db.query(BurningTask).one()
            baseline.current_sha256 = context.actual
            baseline.report_snapshot_json = json.dumps({"software_version": "0.9"})
            db.commit()
        confirmation = token(context, context.actual)
    else:
        confirmation = token(context)
    created = context.client.post("/api/tasks", json={**context.payload, "override_token": confirmation})
    task_id = created.json()["data"]["id"]
    with context.sessions() as db:
        role = Role(name="ordinary-tester", status=1, permissions=[
            Permission(code="burning:override", name="Override", type="button"),
        ])
        user = User(id=1, username="ordinary-tester", password_hash="test-only", status=1, role=role)
        db.add(user)
        db.get(BurningTask, task_id).status = 1
        if change == "baseline":
            db.add(BurningTask(software_name="firmware", repository_id=context.repo_id,
                               status=2, current_sha256="b" * 64, finished_at=datetime.utcnow()))
        elif change == "changed_version":
            db.get(Repository, context.repo_id).version = "2.0"
        elif change == "permission":
            role.permissions = []
        elif change == "disabled":
            user.status = 0
        elif change == "token_version":
            user.token_version = 1
        db.commit()
    if change == "file":
        context.file.write_bytes(b"changed after submission")
    elif change == "revision":
        monkeypatch.setattr(tasks, "_execution_revision", lambda *_: "changed-after-submission")
    elif change == "hash":
        def fail_hash(*args):
            raise OSError("runtime hash failure")
        monkeypatch.setattr(tasks, "_compute_hashes", fail_hash)
    calls = []
    async def execution(*args, **kwargs):
        calls.append("execute")
        return True, "simulated installation", ""
    async def no_delay(*args):
        return None
    monkeypatch.setattr(tasks, "_execute_os_task", execution)
    monkeypatch.setattr(tasks.asyncio, "sleep", no_delay)
    monkeypatch.setattr(database, "SessionLocal", context.sessions)
    run_token = f"security-test-{task_id}"
    tasks.TASK_ACTIVE_RUN_TOKENS[task_id] = run_token
    try:
        asyncio.run(tasks.simulate_burning_process(task_id, 1, "admin", None, run_token))
    finally:
        tasks.TASK_ACTIVE_RUN_TOKENS.pop(task_id, None)
    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        should_execute = change in {"unchanged", "version_only"}
        assert task.status == (2 if should_execute else 3), task.result
        assert task.attempt_count == 1
        assert not task.rollback_count
        assert calls == (["execute"] if should_execute else [])
        if not should_execute:
            assert task.last_error == ("制品校验值计算失败" if change == "hash" else "版本一致性比对失败")


@pytest.mark.parametrize("failure", ["board", "readback", "readback_retry_success"])
def test_burning_log_separates_target_selection_and_readback_failures(context, monkeypatch, failure):
    import asyncio
    from backend.models import Burner, Script
    from backend.utils import db as database

    with context.sessions() as db:
        script = Script(name="pwlink_v2_arm_mcu_flash", type="bat", task_type="board", content="fixture")
        burner = Burner(name="PWLINK Test", type="PWLINK2", sn="fake-probe", host_type="local", status=1)
        db.add_all([script, burner])
        db.flush()
        task = BurningTask(
            status=1, repository_id=context.repo_id, task_type="board", script_id=script.id, burner_id=burner.id,
            software_name="test-firmware.hex", board_name="STM32F407VGT6开发板",
            config_json=json.dumps({
                "target_chip": "STM32F407VGT6", "interface_type": "SWD",
                "install_source": "local", "write_verify": True, "retries": 1,
            }),
        )
        db.add(task)
        db.commit()
        task_id = task.id

    attempts = 0

    async def execute(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if failure == "board":
            return False, "[ERROR] STM32 device ID mismatch for STM32F407VGT6: detected 0x418, expected 0x413", "generic script error"
        if failure == "readback_retry_success" and attempts == 2:
            return True, "[WRITE_VERIFY] PASS", ""
        return False, "[WRITE_VERIFY] FAIL: Readback data mismatch at 0x08000000: expected 0x40, read 0xFF; all 4096 readback bytes are 0xFF", "generic script error"

    async def no_delay(*args):
        return None

    monkeypatch.setattr(tasks, "_get_burner_runtime_issue", lambda *args, **kwargs: "")
    monkeypatch.setattr(tasks, "_execute_script_content_locally", execute)
    monkeypatch.setattr(tasks.asyncio, "sleep", no_delay)
    monkeypatch.setattr(database, "SessionLocal", context.sessions)
    run_token = "failure-log-test"
    tasks.TASK_ACTIVE_RUN_TOKENS[task_id] = run_token
    try:
        asyncio.run(tasks.simulate_burning_process(task_id, 1, "admin", None, run_token))
    finally:
        tasks.TASK_ACTIVE_RUN_TOKENS.pop(task_id, None)

    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        assert task.status == (2 if failure == "readback_retry_success" else 3), task.result
        assert "所选产品：STM32F407VGT6开发板" in task.result
        if failure == "board":
            assert "target-check: 板卡型号检查未通过" in task.result
            assert "STM32F105/F107 系列" in task.last_error
            assert task.attempt_count == 1 and not task.rollback_count
        elif failure == "readback":
            assert "write-verify: 写入后校验未通过" in task.result
            assert "Flash 地址 0x08000000" in task.last_error
            assert "4096 字节全部为 0xFF" in task.last_error
            assert json.loads(task.config_json)["_write_verify_result"] is False
        else:
            assert task.attempt_count == 2
            assert task.progress_percent == 100
            assert task.last_error is None
            assert "写入后校验失败" in task.result
            assert json.loads(task.config_json)["_write_verify_result"] is True


def test_al321_streams_under_a_sqlite_write_lock_and_saves_result_after_release(context, monkeypatch):
    import asyncio
    from sqlalchemy import text
    from backend.models import Burner, Script
    from backend.utils import db as database

    with context.sessions() as db:
        script = Script(name="al321_fpga_mcu_flash", type="bat", task_type="board", content="fixture")
        burner = Burner(name="AL321 Test", type="AL321", sn="fake-probe", host_type="local", status=1)
        db.add_all([script, burner])
        db.flush()
        task = BurningTask(
            status=1, repository_id=context.repo_id, task_type="board", script_id=script.id, burner_id=burner.id,
            software_name="BOOT.bin", board_name="Xilinx FPGA",
            config_json=json.dumps({
                "execution_operation": "Flash固化", "target_config_file": "test.elf", "start_address": "0x0",
                "target_chip": "XCZU9EG", "interface_type": "JTAG", "install_source": "local", "write_verify": True,
            }),
        )
        db.add(task)
        db.commit()
        task_id = task.id

    async def run_with_concurrent_writer():
        script_started = asyncio.Event()
        writer_holds_lock = asyncio.Event()
        log_published = asyncio.Event()
        finish_script = asyncio.Event()
        log_line = "Flash 0x110000 read: OK"

        async def execute(*args, output_callback, **kwargs):
            script_started.set()
            await writer_holds_lock.wait()
            await output_callback("stdout", log_line)
            log_published.set()
            await finish_script.wait()
            return True, log_line + "\n[WRITE_VERIFY] PASS", ""

        monkeypatch.setattr(tasks, "_execute_script_content_locally", execute)
        run_token = "al321-sqlite-contention-test"
        tasks.TASK_ACTIVE_RUN_TOKENS[task_id] = run_token
        execution = asyncio.create_task(tasks.simulate_burning_process(task_id, 1, "admin", None, run_token))
        try:
            await asyncio.wait_for(script_started.wait(), timeout=15)
            with context.sessions() as writer:
                writer.execute(text("UPDATE repositories SET description = 'concurrent edit' WHERE id = :id"), {"id": context.repo_id})
                writer_holds_lock.set()
                await asyncio.wait_for(log_published.wait(), timeout=2)
                finish_script.set()
                response = await asyncio.wait_for(
                    asyncio.to_thread(context.client.get, f"/api/tasks/{task_id}/status"), timeout=2,
                )
                assert response.status_code == 200, response.text
                result = response.json()["data"]
                assert result["status"] == 1 and log_line in result["result"]
                assert not execution.done()
                writer.commit()
            await asyncio.wait_for(execution, timeout=3)
        finally:
            writer_holds_lock.set()
            finish_script.set()
            await execution

    monkeypatch.setattr(tasks, "_get_burner_runtime_issue", lambda *args, **kwargs: "")
    monkeypatch.setattr(database, "SessionLocal", context.sessions)
    asyncio.run(run_with_concurrent_writer())

    with context.sessions() as db:
        task = db.get(BurningTask, task_id)
        assert task.status == 2, task.result
        assert task.attempt_count == 1
        assert "[WRITE_VERIFY] PASS" in task.result
        assert json.loads(task.config_json)["_write_verify_result"] is True
        assert db.get(Repository, context.repo_id).description == "concurrent edit"
    assert task_id not in tasks.TASK_LIVE_RESULTS


def test_execution_result_commit_respects_another_sessions_termination(context):
    with context.sessions() as execution:
        task = execution.query(BurningTask).one()
        task.status = 1
        execution.commit()
        task_id = task.id
        with context.sessions() as control:
            terminating_task = control.get(BurningTask, task_id)
            terminating_task.status = 4
            terminating_task.termination_reason = "operator requested stop"
            control.commit()

        task.status = 2
        task.result = "script returned success"
        with pytest.raises(RuntimeError, match="task_terminated"):
            tasks._commit_execution_result(execution, task_id)
        execution.rollback()
        execution.refresh(task)
        assert task.status == 4 and task.termination_reason == "operator requested stop"
        assert task.result != "script returned success"


def test_reexecution_device_probe_does_not_hold_the_database_writer(context, monkeypatch):
    import asyncio
    from fastapi import BackgroundTasks
    from sqlalchemy import text
    from backend.models import Burner, Script

    def probe(_db, task):
        assert task.id is None
        with context.sessions() as other:
            other.execute(text("PRAGMA busy_timeout = 100"))
            other.get(Repository, context.repo_id).description = "edited during hardware probe"
            other.commit()

    monkeypatch.setattr(tasks, "_ensure_burner_ready_for_execution", probe)
    monkeypatch.setattr(tasks, "recover_pending_al321_driver_state", lambda: None)
    with context.sessions() as db:
        script = Script(name="pwlink_v2_arm_mcu_flash", type="bat", task_type="board", content="fixture")
        burner = Burner(name="PWLINK Test", type="PWLINK2", sn="fake-probe", host_type="local", status=1)
        db.add_all([script, burner])
        db.flush()
        source = db.query(BurningTask).one()
        source.software_name = "firmware.hex"
        source.task_type = "board"
        source.burner_id = burner.id
        source.script_id = script.id
        source_id = source.id
        db.commit()

        config = {"target_chip": "STM32F107VCT6", "interface_type": "SWD", "source_task_id": source_id}
        clone = tasks._clone_task_for_execution(source, context.user, config)
        background = BackgroundTasks()
        asyncio.run(tasks._start_task_execution(
            db, SimpleNamespace(client=None), background, clone, config, context.user,
        ))
        try:
            assert clone.status == 1 and clone.task_no and clone.id != source_id
            saved = json.loads(clone.config_json)
            assert saved["source_task_id"] == source_id and saved["execution_task_id"] == clone.id
            assert saved["execution_task_no"] == clone.task_no
            assert len(background.tasks) == 1
        finally:
            tasks.TASK_ACTIVE_RUN_TOKENS.pop(clone.id, None)


def test_delete_restores_busy_timeout_on_the_actual_connection(context):
    with context.sessions() as db:
        connection = db.connection().connection.driver_connection
        connection.execute("PRAGMA busy_timeout = 7250")
        task_id = db.query(BurningTask.id).scalar()
        tasks._delete_inactive_task(db, context.user, task_id)
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 7250
        assert db.get(BurningTask, task_id) is None


def test_delete_restores_busy_timeout_when_another_transaction_has_the_write_lock(context):
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    with context.sessions() as writer, context.sessions() as reader:
        writer.execute(text("BEGIN IMMEDIATE"))
        connection = reader.connection().connection.driver_connection
        connection.execute("PRAGMA busy_timeout = 7250")
        task_id = reader.query(BurningTask.id).scalar()
        with pytest.raises(OperationalError, match="database is locked"):
            tasks._delete_inactive_task(reader, context.user, task_id)
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 7250
        assert reader.get(BurningTask, task_id) is not None
