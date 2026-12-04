import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.models import Base, BurningTask, Injection, InjectionRun, ProtocolSession, Record, Repository
from backend.routers import injections, protocol_tests, repositories, tasks
from backend.schemas import TaskUpdate
from backend.utils import db as database


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = database.create_sqlite_engine(tmp_path / "test.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    for module in (database, injections, protocol_tests):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(injections, "ensure_schema", lambda: None)
    monkeypatch.setattr(repositories, "ensure_schema", lambda: None)
    yield factory
    engine.dispose()


def test_iam_rejection_is_reported_as_a_sync_error(monkeypatch):
    monkeypatch.setattr(repositories, "ensure_schema", lambda: None)
    monkeypatch.setattr(repositories, "_ensure_project_member_seed", lambda *_: None)
    monkeypatch.setattr(repositories, "_require_project_membership", lambda *_: None)
    monkeypatch.setattr(repositories, "_get_project_codearts_sync_config", lambda *_: {
        "enabled": True, "domain_name": "tenant", "username": "test", "password": "invalid",
        "region": "cn-north-4", "project_id": "demo", "base_url": "https://example.invalid",
    })

    def reject_iam(*args, **kwargs):
        raise HTTPError("https://example.invalid", 401, "Unauthorized", None, None)

    monkeypatch.setattr(repositories, "_get_iam_token", reject_iam)
    with pytest.raises(HTTPException) as error:
        asyncio.run(repositories.sync_codearts_project({"project_id": "demo"}, None, SimpleNamespace(id=1, username="admin")))
    assert error.value.status_code == 400
    assert "用户名和密码" in error.value.detail


def test_project_search_paginates_visible_rows_and_checks_submission_scope(sessions):
    actor = SimpleNamespace(id=1, username="admin", get_permissions=lambda: ["all"])
    with sessions() as db:
        db.add_all([
            Repository(name="old image.hex", project_key="proj_a", version="1"),
            Repository(name="new image.hex", project_key="proj_a", version="2"),
            Repository(name="newest image.hex", project_key="proj_b", version="3"),
            Repository(name="inactive image.hex", project_key="proj_a", source_type="codearts_sync",
                       repo_detail_json='{"repository_mode":"private"}'),
        ])
        db.commit()
        result = repositories.list_repositories(
            page=2, page_size=1, project_key="proj_a", keyword="image",
            artifact_location=None, db=db, current_user=actor,
        )
        assert result["total"] == 2
        assert [row["name"] for row in result["data"]] == ["old image.hex"]
        with pytest.raises(HTTPException, match="当前项目") as error:
            tasks._prepare_submission_config(db, BurningTask(repository_id=result["data"][0]["id"]), actor, "proj_b")
        assert error.value.status_code == 409


@pytest.mark.parametrize("location", [None, "local"])
def test_repository_focus_returns_page_in_visible_order(sessions, monkeypatch, location):
    actor = SimpleNamespace(id=1, username="admin", get_permissions=lambda: ["all"])
    monkeypatch.setattr(repositories, "_get_repository_location_state", lambda *_args, **_kwargs: {
        "available_locations": ["local"],
    })
    monkeypatch.setattr(repositories, "repository_to_dict", lambda row, **_kwargs: {"id": row.id})
    timestamp = datetime(2026, 12, 4)
    with sessions() as db:
        db.add_all([
            Repository(id=id, name=f"image {id}", project_key="proj_a", created_at=timestamp)
            for id in range(1, 7)
        ])
        db.add_all([
            Repository(id=7, name="other project", project_key="proj_b", created_at=timestamp),
            Repository(id=8, name="inactive image", project_key="proj_a", created_at=timestamp,
                       source_type="codearts_sync", repo_detail_json='{"repository_mode":"private"}'),
        ])
        db.commit()

        def page_for(focus_id):
            return repositories.list_repositories(
                page=1, page_size=2, project_key="proj_a", keyword=None, artifact_location=location,
                focus_id=focus_id, db=db, current_user=actor,
            )

        located = page_for(3)
        assert located["page"] == 2
        assert located["total"] == 6
        assert [row["id"] for row in located["data"]] == [4, 3]
        for hidden_id in (7, 8):
            missing = page_for(hidden_id)
            assert missing["page"] == 1
            assert [row["id"] for row in missing["data"]] == [6, 5]


def test_injection_start_rolls_back_and_recovery_clears_legacy_orphans(sessions):
    with sessions() as db:
        pending = Injection(type="fixture", target="fixture", status=0)
        orphaned = Injection(type="fixture", target="fixture", status=1)
        db.add_all([pending, orphaned])
        db.commit()
        db.execute(text("""
            CREATE TRIGGER test_abort_run BEFORE INSERT ON injection_runs
            BEGIN SELECT RAISE(ABORT, 'forced failure'); END
        """))
        db.commit()
        with pytest.raises(IntegrityError):
            asyncio.run(injections.execute_injection(
                pending.id, Request({"type": "http"}), db, SimpleNamespace(id=None, username="test"),
            ))
        db.rollback()
        asyncio.run(injections.recover_interrupted_injections())
        db.expire_all()
        assert pending.status == 0
        assert orphaned.status == 3
        db.execute(text("DROP TRIGGER test_abort_run"))
        db.add(InjectionRun(injection_id=pending.id, type="fixture", target="fixture", exec_status=2))
        db.commit()
        with pytest.raises(HTTPException) as error:
            asyncio.run(injections.delete_injection(pending.id, db, None))
        assert error.value.status_code == 409


def test_history_is_immutable_and_recovery_checks_the_exact_task_id(sessions):
    actor = SimpleNamespace(id=1, role=SimpleNamespace(data_scope="all"))
    with sessions() as db:
        db.add_all([
            BurningTask(id=1, software_name="interrupted", status=1),
            BurningTask(id=10, software_name="completed", status=2, history_checksum="original"),
            Record(software_name="completed", operation_time=datetime.now(), log_data='{"task_id": 10}'),
            Record(software_name="legacy", operation_time=datetime.now(), log_data="malformed"),
        ])
        db.commit()
        with pytest.raises(HTTPException) as error:
            asyncio.run(tasks.update_task(10, TaskUpdate(history_checksum="modified"), db, actor))
        assert error.value.status_code == 409
        assert db.get(BurningTask, 10).history_checksum == "original"
    assert tasks.recover_interrupted_tasks() == 1
    with sessions() as db:
        assert db.get(BurningTask, 1).status == 3
        assert any(json.loads(row.log_data)["task_id"] == 1 for row in db.query(Record).filter(Record.log_data != "malformed"))


def test_protocol_restart_disconnects_active_sessions(sessions):
    with sessions() as db:
        session = ProtocolSession(target="localhost", protocol="ethernet", status=1, config_json='{"channel_state":"listening"}')
        db.add(session)
        db.commit()
        session_id = session.id
    protocol_tests.recover_interrupted_protocol_sessions()
    with sessions() as db:
        recovered = db.get(ProtocolSession, session_id)
        assert recovered.status == 2
        assert json.loads(recovered.config_json)["channel_state"] == "disconnected"


def test_number_reservations_extend_past_999_and_are_atomic(sessions):
    day = datetime(2026, 1, 1)
    with sessions() as db:
        db.add(BurningTask(software_name="old", task_no="20260101999"))
        db.commit()
        database.ensure_task_numbers(db)

    def create(_):
        with sessions() as db:
            number = database.generate_task_no(db, day)
            db.add(BurningTask(software_name="new", task_no=number))
            db.commit()
            return number

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(create, range(8))) == [f"20260101{number}" for number in range(1000, 1008)]


def test_number_migration_preserves_original_number_and_updates_renumbered_history(sessions):
    day = datetime(2026, 1, 1)
    with sessions() as db:
        db.add_all([
            BurningTask(id=1, software_name="original", task_no="20260101999", created_at=day),
            BurningTask(id=10, software_name="duplicate", task_no="20260101999", created_at=day),
            Record(software_name="duplicate", operation_time=day,
                   log_data='{"task_id": 10, "task_no": "20260101999"}'),
        ])
        db.commit()
        database.ensure_task_numbers(db)
        assert db.get(BurningTask, 1).task_no == "20260101999"
        assert db.get(BurningTask, 10).task_no == "202601011000"
        assert json.loads(db.query(Record).one().log_data)["task_no"] == "202601011000"
        with pytest.raises(IntegrityError):
            db.add(BurningTask(software_name="new duplicate", task_no="20260101999"))
            db.commit()


def test_agent_serializes_same_physical_device_and_fences_a_delayed_run(monkeypatch):
    monkeypatch.setattr(tasks, "require_agent_token", lambda *_: None)
    monkeypatch.setattr(tasks, "_hydrate_agent_jlink_serial", lambda *_: None)
    monkeypatch.setattr(tasks, "configure_bundled_tools", dict)
    monkeypatch.setattr(tasks, "AGENT_ACTIVE_DEVICES", {})
    monkeypatch.setattr(tasks, "AGENT_FENCED_RUNS", set())

    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()

        async def do_work(*args):
            started.set()
            await release.wait()
            return True, "", ""

        monkeypatch.setattr(tasks, "_execute_script_content_locally", do_work)
        request = Request({"type": "http"})
        first = {"script_content": "test", "run_id": "a" * 32, "env": {"BURNER_SN": "00ABC"}}
        second = {"script_content": "test", "run_id": "b" * 32, "env": {"BURNER_SN": "abc"}}
        active = asyncio.create_task(tasks.agent_run_script(request, first))
        await asyncio.wait_for(started.wait(), 2)
        try:
            assert not (await tasks.agent_reconcile_run(request, first))["data"]["ended"]
            assert (await tasks.agent_run_script(request, second))["data"]["failure_reason"] == tasks.AGENT_BUSY
        finally:
            release.set()
            assert (await asyncio.wait_for(active, 2))["data"]["success"]
        assert (await tasks.agent_reconcile_run(request, second))["data"]["ended"]
        assert not (await tasks.agent_run_script(request, second))["data"]["success"]

    asyncio.run(exercise())


def test_controller_recovery_waits_for_agent_confirmation(sessions, monkeypatch):
    with sessions() as db:
        db.add(BurningTask(software_name="remote", status=1, agent_run_id="a" * 32, agent_run_url="http://example.invalid"))
        db.commit()
    assert tasks.recover_interrupted_tasks() == 0
    monkeypatch.setattr(tasks, "_http_post_json", lambda *args, **kwargs: {"data": {"ended": False}})
    assert tasks.recover_interrupted_tasks(reconcile_remote=True) == 0
    with sessions() as db:
        task = db.query(BurningTask).one()
        assert task.status == 1 and task.agent_recovery_pending
    monkeypatch.setattr(tasks, "_http_post_json", lambda *args, **kwargs: {"data": {"ended": True}})
    assert tasks.recover_interrupted_tasks(reconcile_remote=True) == 1
    with sessions() as db:
        task = db.query(BurningTask).one()
        assert task.status == 3 and task.agent_recovery_pending is None
