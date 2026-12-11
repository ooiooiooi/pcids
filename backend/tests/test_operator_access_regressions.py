import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.models import Base, Injection, InjectionRun, LoginLog, OperationLog, Permission, ProtocolSession, Role, Script, User
from backend.models.repository import Repository, RepositoryProjectMember, RepositoryProjectSetting
from backend.routers import auth, burners, injections, logs, meta, permissions, products, protocol_tests, repositories, roles, scripts, users
from backend.routers.auth import get_current_user
from backend.utils import db as db_utils
from backend.utils.db import get_db


@pytest.fixture
def operator_app(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    executor = SimpleNamespace(id=20, username="operator", role=SimpleNamespace(data_scope="self"))
    executor.permissions = {"repository:view", "burning:view", "injection:view", "injection:add", "injection:delete", "protocol:view", "protocol:execute", "protocol:delete", "log:view"}
    executor.get_permissions = lambda: ["all"] if executor.username == "admin" else executor.permissions
    app = FastAPI()
    for router, prefix in ((injections, "/injections"), (logs, "/logs"), (meta, "/meta"), (protocol_tests, "/protocol"), (repositories, "/repositories"),
                           (auth, "/auth"), (permissions, "/permissions"), (roles, "/roles"), (users, "/users"),
                           (products, "/products"), (scripts, "/scripts"), (burners, "/burners")):
        app.include_router(router.router, prefix=prefix)
        if hasattr(router, "ensure_schema"):
            monkeypatch.setattr(router, "ensure_schema", lambda: None)
    sessions = sessionmaker(bind=engine)

    def db_dependency():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = db_dependency
    app.dependency_overrides[get_current_user] = lambda: executor
    with sessions() as db:
        db.add_all([User(id=1, username="admin", password_hash="test"), User(id=20, username="operator", password_hash="test")])
        db.commit()
    with TestClient(app) as client:
        yield client, sessions, executor
    engine.dispose()


def test_project_membership_grant_exposes_artifacts_and_sync_and_create_is_independent(operator_app, monkeypatch):
    client, sessions, operator = operator_app
    monkeypatch.setattr(repositories, "wake_repository_data_sync_coordinator", lambda: None)
    monkeypatch.setattr(repositories, "_report_codearts_debug_event", lambda *args: None)

    def check_sync_permission(db, project_id, current_user):
        raise HTTPException(400, detail="到达 CodeArts 配置检查")

    monkeypatch.setattr(repositories, "_get_project_codearts_sync_config", check_sync_permission)
    with sessions() as db:
        db.add(RepositoryProjectSetting(project_key="proj_shared", updated_by_user_id=1,
            codearts_config_json=json.dumps({"enabled": True, "project_id": "shared", "project_name": "Shared"})))
        db.add(Repository(project_key="proj_shared", created_by_user_id=1, name="firmware.hex",
            source_type="codearts_sync", display_path="/firmware.hex", file_url="https://example.invalid/firmware.hex"))
        db.commit()
    assert client.get("/repositories/tree").json()["data"] == []
    with sessions() as db:
        db.add(RepositoryProjectMember(project_key="proj_shared", user_id=20, role="member"))
        db.commit()
    response = client.get("/repositories/tree")
    assert response.status_code == 200
    assert "firmware.hex" in response.text
    assert client.get("/repositories/projects/proj_shared/permissions").json()["data"]["_current_role"] == "member"
    sync_payload = {"project_id": "shared"}
    assert client.post("/repositories/codearts/sync", json=sync_payload).status_code == 403
    operator.permissions.add("repository:sync")
    assert client.post("/repositories/codearts/sync", json=sync_payload).json()["detail"] == "到达 CodeArts 配置检查"
    assert client.post("/repositories/codearts/sync", json={"project_id": "unassigned"}).status_code == 403
    operator.permissions.remove("repository:sync")
    payload = {"operation": "create", "project_id": "new", "region": "cn-cq-1"}
    assert client.post("/repositories/codearts/config", json=payload).status_code == 403
    operator.permissions.add("repository:add")
    assert client.post("/repositories/codearts/config", json=payload).json()["data"]["created"] is True
    assert client.get("/repositories/projects/proj_new/permissions").json()["data"]["_current_role"] == "admin"
    assert client.post("/repositories/codearts/sync", json={"project_id": "new"}).status_code == 403
    assert client.post("/repositories/codearts/sync", json={**sync_payload, "initial_sync": True}).status_code == 403
    assert client.post("/repositories/codearts/sync", json={"project_id": "new", "initial_sync": True}).json()["detail"] == "到达 CodeArts 配置检查"
    assert client.post("/repositories/codearts/config", json={**payload, "project_id": "shared", "operation": "edit"}).status_code == 403
    assert client.delete("/repositories/codearts/config/shared/rollback").status_code == 403
    assert client.delete("/repositories/codearts/config/new/rollback").json()["data"]["rolled_back"] is True


def test_all_projects_scope_can_read_connection_status_without_project_membership(operator_app, monkeypatch):
    client, sessions, operator = operator_app
    with sessions() as db:
        db.add(RepositoryProjectSetting(project_key="proj_shared", updated_by_user_id=1,
            codearts_config_json=json.dumps({"enabled": True, "project_id": "shared", "project_name": "Shared"})))
        db.commit()
    url = "/repositories/codearts/status?project_key=proj_shared"
    assert client.get(url).status_code == 403
    assert client.get("/repositories/tree").json()["data"] == []
    operator.role.data_scope = "all"
    assert client.get("/repositories/tree").json()["data"][0]["key"] == "proj_shared"
    assert client.get("/repositories/codearts/config?project_key=proj_shared").status_code == 403
    assert client.get("/repositories/codearts/status?project_key=proj_unknown").status_code == 403

    async def probe(*args):
        return {"region": "cn-cq-1", "base_url": "https://example.invalid"}, "test"

    monkeypatch.setattr(repositories, "_build_codearts_download_context_async", probe)
    monkeypatch.setattr(repositories, "_get_codearts_project_list", lambda *args: [])
    assert client.get(url).json()["data"] == {"connected": True, "detail": ""}
    operator.permissions.add("repository:sync")
    assert client.post("/repositories/codearts/sync", json={"project_id": "shared"}).status_code == 403


def test_successful_first_sync_does_not_grant_future_manual_sync(operator_app, monkeypatch):
    client, _, operator = operator_app
    operator.permissions.add("repository:add")
    monkeypatch.setattr(repositories, "wake_repository_data_sync_coordinator", lambda: None)
    monkeypatch.setattr(repositories, "_report_codearts_debug_event", lambda *args: None)
    monkeypatch.setattr(repositories, "_get_iam_token", lambda *args, **kwargs: "test")
    monkeypatch.setattr(repositories, "_get_codearts_project_list", lambda *args: [{"project_id": "new"}])
    monkeypatch.setattr(repositories, "_list_codearts_project_files", lambda *args: [])
    assert client.post("/repositories/codearts/config", json={
        "operation": "create", "project_id": "new", "region": "cn-cq-1", "enabled": True,
        "domain_name": "test", "username": "test", "password": "test",
    }).status_code == 200
    initial_sync = {"project_id": "new", "initial_sync": True, "full_refresh": True}
    assert client.post("/repositories/codearts/sync", json=initial_sync).json()["code"] == 0
    assert client.post("/repositories/codearts/sync", json=initial_sync).status_code == 403
    operator.permissions.add("repository:sync")
    assert client.post("/repositories/codearts/sync", json={"project_id": "new"}).json()["code"] == 0


def test_ide_catalog_available_to_burning_and_script_viewers(operator_app):
    client, _, operator = operator_app
    assert client.get("/meta/ides").status_code == 200
    operator.permissions = {"script:view"}
    assert client.get("/meta/ides").status_code == 200
    assert client.post("/meta/ides", json={"name": "Test IDE"}).status_code == 403
    operator.permissions = set()
    assert client.get("/meta/ides").status_code == 403


def test_execution_records_are_scoped_before_pagination_and_on_direct_access(operator_app):
    client, sessions, operator = operator_app
    with sessions() as db:
        scenario = Injection(type="storage_full", target="test")
        db.add(scenario)
        db.flush()
        for row_id, user_id, executor in ((1, 20, "operator"), (2, 1, "admin"), (3, None, "operator"), (4, 1, "operator")):
            db.add(InjectionRun(id=row_id, injection_id=scenario.id, type="storage_full", target="test", created_by_user_id=user_id, executor=executor, exec_status=2))
            db.add(ProtocolSession(id=row_id, target="test", protocol="canfd", created_by_user_id=user_id, executor=executor))
        db.commit()
    records = client.get("/protocol/records?page_size=1").json()
    assert records["total"] == 2
    assert records["executors"] == ["operator"]
    assert client.get("/injections?type=record&page_size=1").json()["total"] == 2
    assert client.get("/protocol/1/report/csv").status_code == 403
    operator.permissions.add("protocol:export")
    assert client.get("/protocol/1/report/csv").status_code == 200
    for path in ("/protocol/records/2", "/protocol/2/logs", "/protocol/2/report/html", "/protocol/2/report/csv", "/protocol/records/4", "/injections/runs/4"):
        assert client.get(path).status_code == 404
    assert client.post("/protocol/2/send", json={"data": "FF"}).status_code == 404
    assert client.post("/injections/runs/2/recover").status_code == 404
    assert client.delete("/injections/runs/2").status_code == 404
    assert client.get("/protocol/records/3").status_code == 200
    assert client.get("/injections/runs/1").status_code == 200
    operator.username = "admin"
    assert client.get("/protocol/records").json()["total"] == 4
    assert client.get("/injections?type=record").json()["total"] == 4


def test_audit_log_time_display_and_filter_use_the_same_timezone(operator_app, monkeypatch):
    client, sessions, _ = operator_app
    monkeypatch.setattr("backend.utils.datetime_utils.LOCAL_TIMEZONE", timezone(timedelta(hours=8)))
    utc_time = datetime(2026, 12, 7, 16, 10)
    with sessions() as db:
        db.add(LoginLog(user_id=20, log_type="login", login_time=utc_time))
        db.add(OperationLog(user_id=20, module="test", action="test", operation_time=utc_time))
        db.commit()
    for path, field in (("login", "login_time"), ("operation", "operation_time")):
        result = client.get(f"/logs/{path}", params={"start_date": "2026-12-08 00:00:00", "end_date": "2026-12-08 00:15:00"}).json()
        assert result["total"] == 1
        assert result["data"][0][field] == "2026-12-08T00:10:00"


@pytest.mark.parametrize("project_group", ["member", "admin"])
@pytest.mark.parametrize("action,role_code", [
    ("delete_project", "repository:delete"),
    ("delete_file", "repository:delete"),
    ("delete_user", "repository:perm_change"),
])
def test_project_mutations_are_controlled_by_project_group_only(operator_app, monkeypatch, tmp_path, project_group, action, role_code):
    client, sessions, operator = operator_app
    monkeypatch.setattr(repositories, "wake_repository_data_sync_coordinator", lambda: None)
    monkeypatch.setattr(repositories, "_repository_allowed_roots", lambda: [str(tmp_path)])
    project = "/repositories/projects/proj_matrix"
    artifact = tmp_path / "test.hex"
    if action == "delete_file":
        artifact.write_bytes(b"test artifact")
    with sessions() as db:
        db.add(User(id=30, username="target", password_hash="test"))
        db.add(RepositoryProjectSetting(project_key="proj_matrix"))
        db.add(Repository(project_key="proj_matrix", id=88, name="test.hex", created_by_user_id=1,
                          file_detail_json=json.dumps({"local_exists": True, "local_path": str(artifact)})))
        db.add_all([
            RepositoryProjectMember(project_key="proj_matrix", user_id=20, role=project_group),
            RepositoryProjectMember(project_key="proj_matrix", user_id=30, role="member"),
        ])
        db.commit()
    path = {"delete_project": project, "delete_file": "/repositories/88/artifact?scope=local", "delete_user": f"{project}/members/30"}[action]

    def set_group(value, unlock=True):
        if unlock:
            operator.username = "admin"
        try:
            response = client.put(f"{project}/permissions", json={"group": project_group, action: value})
            assert response.status_code == 200
        finally:
            if unlock:
                operator.username = "operator"
        assert client.get(f"{project}/permissions").json()["data"]["_effective_permissions"][action] is value

    # 项目组未授权时，即便账号拥有对应角色码也应被拒绝
    operator.permissions.add(role_code)
    set_group(False, unlock=project_group != "admin")
    assert client.delete(path).status_code == 403
    if action == "delete_file":
        assert artifact.is_file()
    operator.permissions.remove(role_code)
    # 项目组授权后即放行，无需账号角色码（角色管理不再参与项目动作判定）
    set_group(True, unlock=project_group != "admin")
    assert client.delete(path).json()["code"] == 0
    if action == "delete_file":
        assert not artifact.exists()


def test_builtin_admin_uses_its_actual_project_group_for_artifact_actions(operator_app, monkeypatch, tmp_path):
    client, sessions, operator = operator_app
    operator.id, operator.username = 1, "admin"
    monkeypatch.setattr(repositories, "wake_repository_data_sync_coordinator", lambda: None)
    monkeypatch.setattr(repositories, "_repository_allowed_roots", lambda: [str(tmp_path)])
    project = "/repositories/projects/proj_admin_member"
    artifact = tmp_path / "firmware.hex"
    artifact.write_bytes(b"firmware")
    with sessions() as db:
        db.add(RepositoryProjectSetting(project_key="proj_admin_member", permission_config_json=json.dumps({
            "admin": {"download_file": True, "delete_file": True},
            "member": {"download_file": False, "delete_file": False},
        })))
        db.add(RepositoryProjectMember(project_key="proj_admin_member", user_id=1, role="member"))
        db.add(Repository(id=88, project_key="proj_admin_member", name="firmware.hex", source_type="codearts_sync",
                          file_detail_json=json.dumps({"local_exists": True, "local_path": str(artifact)})))
        db.commit()

    access = client.get(f"{project}/permissions").json()["data"]
    assert access["_current_role"] == "member"
    assert access["_effective_permissions"]["download_file"] is False
    assert access["_effective_permissions"]["delete_file"] is False
    assert client.get("/repositories/88/download").status_code == 403
    assert client.delete("/repositories/88/artifact?scope=local").status_code == 403
    assert artifact.is_file()

    access = client.put(f"{project}/permissions", json={"group": "member", "delete_file": True}).json()["data"]
    assert access["_current_role"] == "member"
    assert access["_effective_permissions"]["delete_file"] is True
    assert access["_effective_permissions"]["download_file"] is False
    assert client.delete("/repositories/88/artifact?scope=local").json()["code"] == 0
    assert not artifact.exists()


def test_actual_login_reflects_role_updates_and_rejects_escalation(operator_app, monkeypatch):
    client, sessions, _ = operator_app
    client.app.dependency_overrides.pop(get_current_user)
    with sessions() as db:
        own_role = Role(name="操作员", data_scope="self")
        higher_role = Role(name="broader", data_scope="all")
        db.add_all([own_role, higher_role])
        db.flush()
        role_id = own_role.id
        codes = {code: Permission(name=code, code=code, type="button") for code in (
            "user:reset_pwd", "user:add", "user:view", "repository:perm_change", "repository:view")}
        db.add_all(codes.values())
        db.flush()
        permission_ids = [permission.id for permission in codes.values()]
        view_id = codes["repository:view"].id
        db.query(User).filter(User.id == 20).one().role_id = role_id
        db.add_all([User(id=30, username="candidate", password_hash="test", status=1),
                    User(id=31, username="higher", password_hash="test", role_id=higher_role.id, status=1)])
        for user in db.query(User).filter(User.id.in_([1, 20])):
            user.status = 1
            user.password_hash = users.pwd_context.hash("Test-only-password!")
        db.add(RepositoryProjectSetting(project_key="proj_delegate",
                                        permission_config_json=json.dumps({"member": {"invite_user": True, "delete_user": True}})))
        db.add_all([RepositoryProjectMember(project_key="proj_delegate", user_id=1, role="admin"),
                    RepositoryProjectMember(project_key="proj_delegate", user_id=20, role="member")])
        db.commit()

    def login(username):
        response = client.post("/auth/login", data={"username": username, "password": "Test-only-password!"})
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def current_access(headers):
        return set(client.get("/permissions/session", headers=headers).json()["data"]["permissions"])

    admin_headers, original_session = login("admin"), login("operator")
    assert current_access(original_session) == set()
    assert client.put(f"/roles/{role_id}", json={"permission_ids": permission_ids}, headers=admin_headers).status_code == 200
    operator_headers = login("operator")
    assert current_access(original_session) == current_access(operator_headers) == set(codes)
    assert client.get("/roles/options", headers=operator_headers).status_code == 200
    assert client.get("/roles", headers=operator_headers).status_code == 403
    rows = client.get("/users", headers=operator_headers).json()["data"]
    assert next(row for row in rows if row["id"] == 20)["role_name"] == "操作员"
    assert next(row for row in rows if row["id"] == 30)["role_name"] is None
    project = "/repositories/projects/proj_delegate"
    assert [row["id"] for row in client.get(f"{project}/invite-candidates", params={"keyword": "candidate"},
                                            headers=operator_headers).json()["data"]] == [30]
    assert client.post(f"{project}/members", json={"username": "candidate"}, headers=operator_headers).status_code == 200
    assert client.post(f"{project}/members", json={"username": "operator", "role": "admin"}, headers=operator_headers).status_code == 403
    assert client.put(f"{project}/members/20", json={"role": "admin"}, headers=operator_headers).status_code == 403
    assert client.delete(f"{project}/members/1", headers=operator_headers).status_code == 403
    assert client.put("/users/1/reset-password", headers=operator_headers).status_code == 403
    assert client.put("/users/31/reset-password", headers=operator_headers).status_code == 403
    assert client.put("/users/30/reset-password", headers=operator_headers).status_code == 200
    assert client.put(f"/roles/{role_id}", json={"permission_ids": [view_id]}, headers=admin_headers).status_code == 200
    assert current_access(operator_headers) == {"repository:view"}
    # 项目成员及权限由项目用户组控制，与账号角色无关：角色去掉 repository:perm_change 后仍可访问
    assert client.get(f"{project}/invite-candidates", headers=operator_headers).status_code == 200
    monkeypatch.setattr(db_utils, "engine", sessions.kw["bind"])
    monkeypatch.setattr(db_utils, "SessionLocal", sessions)
    monkeypatch.setattr(db_utils, "_is_initial_seed_completed", lambda: True)
    db_utils.init_db()
    assert current_access(login("operator")) == {"repository:view"}


def test_burning_catalog_does_not_need_management_permissions(operator_app):
    client, sessions, operator = operator_app
    operator.permissions = {"burning:add"}
    operator.role.data_scope = "all"
    with sessions() as db:
        db.add(Repository(id=90, project_key="proj_catalog", name="test.hex", version="1.0"))
        db.add(RepositoryProjectSetting(project_key="proj_catalog"))
        db.add(Script(id=91, name="test script", type="python", content="not available to catalog callers"))
        db.commit()
    list_path = "/repositories?catalog=burning&project_key=proj_catalog"
    assert client.get(list_path).status_code == 403
    assert client.get("/repositories/90?catalog=burning").status_code == 403
    with sessions() as db:
        db.add(RepositoryProjectMember(project_key="proj_catalog", user_id=20, role="member"))
        db.commit()
    assert client.get(list_path).json()["data"][0]["id"] == 90
    assert client.get("/repositories/90?catalog=burning").status_code == 200
    assert client.get("/repositories?project_key=proj_catalog").status_code == 403
    assert client.get("/products?catalog=burning").status_code == 200
    assert client.get("/burners?catalog=burning&include_runtime_status=false").status_code == 200
    assert client.get("/burners?include_runtime_status=false").status_code == 403
    assert client.get("/products").status_code == 403
    assert client.get("/scripts").status_code == 403
    assert "content" not in client.get("/scripts?catalog=burning").json()["data"][0]
    assert "content" not in client.get("/scripts/91?catalog=burning").json()["data"]
    operator.permissions.clear()
    assert client.get("/scripts/91?catalog=burning").status_code == 403


def test_scan_does_not_need_device_write_permissions(operator_app, monkeypatch):
    client, _, operator = operator_app
    monkeypatch.setattr(burners, "_refresh_windows_pnp_state", lambda: None)
    monkeypatch.setattr(burners, "_probe_usb_devices", lambda **_: [])
    monkeypatch.setattr(burners, "_build_scan_result", lambda *_, **__: {
        "sn": "test-sn", "online": True, "source": "usb_probe", "port": None, "name": "J-LINK",
    })
    operator.permissions = {"burner:view"}
    assert client.post("/burners/scan", json={"type": "J-LINK"}).status_code == 403
    operator.permissions.add("burner:scan")
    assert client.post("/burners/scan", json={"type": "J-LINK"}).json()["data"]["sn"] == "test-sn"
