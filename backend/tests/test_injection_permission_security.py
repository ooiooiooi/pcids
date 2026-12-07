import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import Base, Injection, InjectionRun
from backend.routers import injections
from backend.routers.auth import get_current_user
from backend.utils.db import get_db


@pytest.fixture
def context(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'injection.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    user = SimpleNamespace(id=42, username="ordinary-tester", get_permissions=lambda: ["injection:add", "injection:delete"])
    app = FastAPI()
    app.include_router(injections.router, prefix="/api/injections")
    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(injections, "ensure_schema", lambda: None)
    async def connection(*args, **kwargs):
        return {"success": True, "detail": "simulated connection"}
    monkeypatch.setattr(injections, "test_network_connection", connection)
    return SimpleNamespace(client=TestClient(app), sessions=sessions, user=user)


@pytest.mark.parametrize("kind", ["network-error", "storage-full", "permission-error"])
def test_ordinary_add_permission_can_test_connection_without_obsolete_permission(context, kind):
    response = context.client.post(f"/api/injections/{kind}/connection-test", json={"target_ip": "127.0.0.1"})
    assert response.status_code == 200, response.text
    context.user.get_permissions = lambda: ["injection:view", "injection:execute"]
    assert context.client.post(f"/api/injections/{kind}/connection-test", json={}).status_code == 403


@pytest.mark.parametrize("kind", ["storage_full", "network_error", "permission_error"])
def test_saved_ssh_password_is_only_revealed_on_request_and_reused_for_the_same_login(context, monkeypatch, kind):
    config = {"auth_type": "password", "target_ip": "192.0.2.10", "ssh_port": 22,
              "login_username": "tester", "login_password": "simulated-secret"}
    with context.sessions() as db:
        scenario = Injection(type=kind, target=config["target_ip"], config=json.dumps(config))
        db.add(scenario)
        db.commit()
        identifier = scenario.id

    reveal_url = f"/api/injections/{identifier}/credentials/reveal"
    context.user.get_permissions = lambda: ["injection:view"]
    assert context.client.post(reveal_url).status_code == 403
    listed = context.client.get("/api/injections")
    assert listed.status_code == 200
    assert "simulated-secret" not in listed.text

    context.user.get_permissions = lambda: ["injection:view", "injection:add"]
    revealed = context.client.post(reveal_url)
    assert revealed.json()["data"] == {"login_password": "simulated-secret"}
    assert revealed.headers["cache-control"] == "no-store"

    received = []

    async def connection(config, **_kwargs):
        received.append(config["login_password"])
        return {"success": True}

    monkeypatch.setattr(injections, "test_network_connection", connection)
    connection_url = f"/api/injections/{kind.replace('_', '-')}/connection-test"
    masked = {**config, "injection_id": identifier, "login_password": "******"}
    assert context.client.post(connection_url, json=masked).status_code == 200
    assert context.client.post(connection_url, json={**masked, "target_ip": "192.0.2.20"}).status_code == 400
    assert received == ["simulated-secret"]


def test_masked_password_is_not_saved_or_sent_to_a_changed_target(context):
    config = {"auth_type": "password", "target_ip": "192.0.2.10", "login_username": "tester", "login_password": "real-secret"}
    with context.sessions() as db:
        scenario = Injection(type="storage_full", target=config["target_ip"], config=json.dumps(config))
        db.add(scenario)
        db.commit()
        identifier = scenario.id

    masked = {**config, "login_password": "******"}
    uri = f"/api/injections/{identifier}"
    assert context.client.put(uri, json={"config": json.dumps(masked)}).status_code == 200
    assert context.client.put(uri, json={"target": "192.0.2.20", "config": json.dumps(masked)}).status_code == 400
    with context.sessions() as db:
        assert json.loads(db.get(Injection, identifier).config)["login_password"] == "real-secret"


@pytest.mark.parametrize("endpoint", ["999999/execute", "runs/999999/recover"])
def test_execute_and_recovery_use_add_permission(context, endpoint):
    response = context.client.post(f"/api/injections/{endpoint}")
    assert response.status_code in {404, 409}, response.text
    context.user.get_permissions = lambda: ["injection:view", "injection:execute"]
    assert context.client.post(f"/api/injections/{endpoint}").status_code == 403


@pytest.mark.parametrize("status", [0, 1, 2, 3, 4])
def test_running_record_rejects_delete_and_terminal_record_deletes(context, status):
    with context.sessions() as db:
        injection = Injection(type="network_error", target="simulated")
        db.add(injection)
        db.flush()
        run = InjectionRun(injection_id=injection.id, created_by_user_id=context.user.id, type="network_error", target="simulated", exec_status=status)
        db.add(run)
        db.commit()
        identifier = run.id
    response = context.client.delete(f"/api/injections/runs/{identifier}")
    assert response.status_code == (409 if status == 1 else 200), response.text
    with context.sessions() as db:
        assert (db.get(InjectionRun, identifier) is not None) == (status == 1)
