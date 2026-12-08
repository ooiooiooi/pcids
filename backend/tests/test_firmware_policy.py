import asyncio
import base64
import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import Base, Burner, BurningTask, Product, Record, Repository, Script
from backend.routers import products, repositories, scripts, tasks
from backend.routers.auth import get_current_user
from backend.utils import db as database
from backend.utils import firmware_policy as rules
from backend.utils import task_execution
from backend.utils.artifact_crypto import store_encrypted_artifact
from backend.utils.key_management import ARTIFACT_MASTER_KEY_ENV, reset_artifact_master_key_cache


VALID = {
    "allowed": [{"start": "0x08000000", "end": "0x08000020"}],
    "reserved": [{"start": "0x08000008", "end": "0x08000010"}],
    "alignment": 4,
    "max_program_bytes": 8,
}


def test_adjacent_regions_and_decimal_addresses_have_canonical_identity():
    value = {**VALID, "allowed": [
        {"start": 0x8000010, "end": 0x8000020},
        {"start": 0x8000000, "end": 0x8000010},
    ]}
    canonical = rules.parse_firmware_policy(json.dumps(VALID))
    assert rules.parse_firmware_policy(json.dumps(value)).serialize() == canonical.serialize()
    assert rules.parse_firmware_policy(canonical.serialize()) == canonical


@pytest.mark.parametrize("change,reason", [
    ({"allowed": []}, "至少配置"),
    ({"reserved": [{"start": 0, "end": 4}]}, "完全位于"),
    ({"reserved": VALID["allowed"]}, "占用了全部"),
    ({"alignment": 3}, "2 的幂"),
    ({"alignment": True}, "2 的幂"),
    ({"max_program_bytes": 0}, "最大写入"),
    ({"allowed": [{"start": "0x10", "end": "0x10"}]}, "结束地址必须大于"),
    ({"allowed": [{"start": "0x10000000000000000", "end": "0x20"}]}, "超出地址"),
    ({"unexpected": 8}, "仅支持"),
])
def test_policy_validation(change, reason):
    with pytest.raises(rules.FirmwarePolicyError, match=reason):
        rules.parse_firmware_policy(json.dumps({**VALID, **change}))


def test_policy_rejects_duplicate_fields_and_excessive_integer():
    with pytest.raises(rules.FirmwarePolicyError, match="重复字段"):
        rules.parse_firmware_policy('{"allowed":[],"allowed":[]}')
    with pytest.raises(rules.FirmwarePolicyError):
        rules.parse_firmware_policy('{"max_program_bytes":' + '1' * 5000 + '}')


@pytest.mark.parametrize("address,length,reason", [
    ("0x08000001", 1, "未按"),
    ("0x07FFFFFC", 8, "超出板卡"),
    ("0x0800001C", 5, "超出板卡"),
    ("0x08000004", 5, "保留区间"),
    ("0x08000010", 9, "写入量"),
    ("0x08000000", 0, "格式解析失败"),
])
def test_inspection_rejects_invalid_program_ranges(address, length, reason):
    policy = rules.parse_firmware_policy(json.dumps(VALID))
    with pytest.raises(rules.FirmwarePolicyError, match=reason):
        rules.inspect_firmware([b"a" * length], ".bin", address, policy)


def test_sparse_hex_validates_occupied_bytes_only():
    image = b':020000040800F2\n:040000006162636472\n:040010006162636462\n:00000001FF\n'
    policy = rules.parse_firmware_policy(json.dumps(VALID))
    result = rules.inspect_firmware([image[:11], image[11:]], ".ihex", None, policy)
    assert [(item.start, item.end) for item in result.ranges] == [(0x8000000, 0x8000004), (0x8000010, 0x8000014)]
    assert result.programmed_bytes == 8
    assert result.file_bytes == len(image)
    assert result.sha256 == hashlib.sha256(image).hexdigest()


def test_inspection_rejects_oversized_artifact_without_consuming_remaining_chunks(monkeypatch):
    policy = rules.parse_firmware_policy(json.dumps(VALID))
    monkeypatch.setattr(rules, "MAX_FIRMWARE_FILE_BYTES", 7)

    def chunks():
        yield b"abcd"
        yield b"efgh"
        pytest.fail("read beyond the inspection size limit")

    with pytest.raises(rules.FirmwarePolicyError, match="地址检查上限"):
        rules.inspect_firmware(chunks(), ".bin", "0x8000000", policy)


@pytest.fixture
def service(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'pcids.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    user = SimpleNamespace(
        id=1, username="policy-tester", role=SimpleNamespace(data_scope="all"),
        get_permissions=lambda: ["all", "product:view", "script:view"],
    )

    def get_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[database.get_db] = get_db
    app.dependency_overrides[get_current_user] = lambda: user
    for name, module in (("products", products), ("tasks", tasks), ("scripts", scripts), ("repositories", repositories)):
        app.include_router(module.router, prefix=f"/api/{name}")
        monkeypatch.setattr(module, "ensure_schema", lambda: None)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, sessions=sessions, root=tmp_path, user=user)
    engine.dispose()


def test_product_crud_normalizes_rules_and_keeps_omitted_rule(service):
    client = service.client
    data = {"name": "评估板", "chip_type": "ARM", "firmware_policy_json": json.dumps(VALID, indent=2)}
    response = client.post("/api/products", json=data)
    assert response.status_code == 200, response.text
    product_id = response.json()["data"]["id"]
    url = f"/api/products/{product_id}"
    assert client.put(url, json={"name": "评估板更新"}).status_code == 200
    assert client.put(url, json={"firmware_policy_json": "{}"}).status_code == 400
    response = client.get("/api/products")
    assert response.status_code == 200, response.text
    listed = response.json()["data"][0]
    assert listed["firmware_policy_json"] == rules.parse_firmware_policy(data["firmware_policy_json"]).serialize()
    assert client.put(url, json={"firmware_policy_json": None}).status_code == 200
    assert client.get("/api/products").json()["data"][0]["firmware_policy_json"] is None


@pytest.mark.parametrize("changed_after_preflight", [False, True])
def test_encrypted_firmware_is_checked_at_submission_and_runtime(service, monkeypatch, changed_after_preflight):
    folder = service.root
    work = folder / "run"
    payload = b"PCIDS123"
    key = base64.urlsafe_b64encode(b"A" * 32).decode("ascii").rstrip("=")
    monkeypatch.setenv(ARTIFACT_MASTER_KEY_ENV, key)
    reset_artifact_master_key_cache()
    monkeypatch.setattr(tasks, "get_task_runs_root", lambda: work)
    source = folder / "fixture.pcidenc"
    store_encrypted_artifact(io.BytesIO(payload), str(source), original_name="sample.bin")
    with service.sessions() as db:
        product = Product(name="评估板", chip_type="ARM", firmware_policy_json=json.dumps(VALID))
        burner = Burner(name="PWLINK Test", type="PWLINK2", sn="test-probe", host_type="local", status=1)
        script = Script(name="pwlink_v2_arm_mcu_flash", type="bat", task_type="board", content="fixture")
        repo = Repository(name="sample.bin", version="1", file_url=str(source),
                          file_detail_json=json.dumps({"local_exists": True, "local_path": str(source)}))
        db.add_all([product, burner, script, repo])
        db.commit()
        submitted = {
            "software_name": repo.name, "repository_id": repo.id, "task_type": "board",
            "product_id": product.id, "burner_id": burner.id, "script_id": script.id,
        }
    config = {"interface_type": "SWD", "install_source": "local", "start_address": "0x08000000", "target_chip": "STM32F407VGT6"}
    client = service.client
    plan = client.post("/api/tasks/plan-preview", json={**submitted, "config_json": json.dumps(config)})
    assert plan.status_code == 200, plan.text
    assert plan.json()["data"]["transport"] == "local"
    assert any(stage["code"] == "firmware_address" and stage["status"] == "pending" for stage in plan.json()["data"]["stages"])
    checks = client.post("/api/tasks/preflight", json={**submitted, "config_json": json.dumps(config)})
    assert checks.status_code == 200, checks.text
    summary = checks.json()["data"]["firmware_check"]
    assert summary["sha256"] == hashlib.sha256(payload).hexdigest()
    assert not work.exists()

    unsafe = {**config, "start_address": "0x08000004"}
    for route in ("/api/tasks/preflight", "/api/tasks"):
        rejected = client.post(route, json={**submitted, "config_json": json.dumps(unsafe)})
        assert rejected.status_code == 400, rejected.text
        assert "保留区间" in rejected.json()["detail"]
    created = client.post("/api/tasks", json={**submitted, "config_json": json.dumps(config)})
    assert created.status_code == 200, created.text
    task_id = created.json()["data"]["id"]
    with service.sessions() as db:
        db.get(BurningTask, task_id).status = 1
        if changed_after_preflight:
            db.get(Product, submitted["product_id"]).firmware_policy_json = json.dumps({**VALID, "max_program_bytes": 4})
        db.commit()

    async def run_script(*args, **kwargs):
        calls.append(True)
        return True, "fixture complete", ""

    async def no_delay(*args):
        pass

    calls = []
    monkeypatch.setattr(tasks.asyncio, "sleep", no_delay)
    monkeypatch.setattr(task_execution, "refresh_bundled_tools", lambda: {})
    monkeypatch.setattr(tasks, "_get_burner_runtime_issue", lambda *args, **kwargs: "")
    monkeypatch.setattr(tasks, "_execute_script_content_locally", run_script)
    monkeypatch.setitem(tasks.TASK_ACTIVE_RUN_TOKENS, task_id, "firmware-test")
    try:
        asyncio.run(tasks.simulate_burning_process(task_id, 1, "policy-tester", None, "firmware-test"))
    finally:
        reset_artifact_master_key_cache()
    with service.sessions() as db:
        task = db.get(BurningTask, task_id)
        record = db.query(Record).one()
        evidence = json.loads(record.log_data)
        trace = evidence["execution_trace"]
        assert trace == json.loads(task.report_snapshot_json)["execution_trace"]
        if changed_after_preflight:
            assert task.status == 3 and "写入量" in task.last_error
            assert not calls and evidence["firmware_check"] is None
            assert trace["outcome"] == "failed" and trace["attempt_count"] == 0
            assert any(row["stage"] == "firmware_address" and row["status"] == "failed" for row in trace["groups"][0]["phases"])
        else:
            assert task.status == 2, task.result
            assert calls == [True] and evidence["firmware_check"] == summary
            assert trace["outcome"] == "success" and trace["attempt_count"] == 1
            assert trace["groups"][-1]["phase_counts"]["success"] > 0
    response = client.get(f"/api/tasks/{task_id}")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["execution_trace"] == trace
    assert not (work / str(task_id) / "sample.bin").exists()


def test_script_source_and_association_filters_apply_before_pagination(service):
    with service.sessions() as db:
        db.add_all([Product(name="板卡A", chip_type="ARM"), Product(name="板卡A2", chip_type="FPGA")])
        for suffix, source, board, burner in (("1", 1, "板卡A", "PWLINK2"), ("2", 0, "板卡A", "PWLINK2"),
                                             ("3", 0, "板卡A2, 板卡A", "PWLINK2"), ("4", 0, "板卡A2", "PWLINK2"),
                                             ("5", 0, "板卡A", "JLINK"), ("6", 0, "板卡A", "PWLINK2")):
            db.add(Script(name=f"筛选样例{suffix}", type="bat", content="", is_system=source,
                          associated_board=board, associated_burner=burner))
        db.commit()
    params = {"keyword": "筛选", "chip_type": "ARM", "associated_burner": "PWLINK2",
              "script_source": "custom", "page_size": 1, "sort_field": "name", "sort_order": "asc"}
    for page, expected in enumerate(("筛选样例2", "筛选样例3", "筛选样例6"), 1):
        response = service.client.get("/api/scripts", params={**params, "page": page})
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 3
        assert [item["name"] for item in response.json()["data"]] == [expected]
    system = service.client.get("/api/scripts", params={**params, "script_source": "system"}).json()
    assert system["total"] == 1 and system["data"][0]["name"] == "筛选样例1"
    combined = service.client.get("/api/scripts", params={**params, "script_source": "", "page_size": 10}).json()
    assert combined["total"] == 4


@pytest.mark.parametrize("registered,status", [("actual", "matched"), ("other", "mismatch"), (None, "unregistered")])
def test_repository_local_verification_reads_plaintext_without_recording_a_download(service, monkeypatch, registered, status):
    monkeypatch.setattr(repositories, "_repository_allowed_roots", lambda: [str(service.root)])
    file = service.root / "repository-proof.bin"
    file.write_bytes(b"local firmware fixture")
    actual = hashlib.sha256(file.read_bytes()).hexdigest()
    digest = {"actual": actual, "other": "0" * 64}.get(registered)
    with service.sessions() as db:
        repo = Repository(name=file.name, version="2", file_url=str(file), download_count=3,
                          file_detail_json=json.dumps({"local_exists": True, "checksums": {"sha256": digest}}))
        db.add(repo)
        db.commit()
        repo_id = repo.id
    url = f"/api/repositories/{repo_id}/verify-local"
    response = service.client.post(url)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["status"] == status and result["version"] == "2"
    assert result["actual"]["sha256"] == actual
    assert result["bytes"] == file.stat().st_size
    assert result["matches"] == ({"sha256": registered == "actual"} if registered else {})
    with service.sessions() as db:
        assert db.get(Repository, repo_id).download_count == 3
    service.user.get_permissions = lambda: ["repository:view"]
    assert service.client.post(url).status_code == 403


def test_repository_local_verification_rejects_replacement_during_read(service, monkeypatch):
    monkeypatch.setattr(repositories, "_repository_allowed_roots", lambda: [str(service.root)])
    file = service.root / "replaced.bin"
    file.write_bytes(b"first payload")
    with service.sessions() as db:
        repo = Repository(name=file.name, file_url=str(file), file_detail_json=json.dumps({"local_exists": True}))
        db.add(repo)
        db.commit()
        repo_id = repo.id
    compute = repositories.compute_decrypted_artifact_hashes

    def read_and_replace(path):
        result = compute(path)
        file.write_bytes(b"replacement payload")
        return result

    monkeypatch.setattr(repositories, "compute_decrypted_artifact_hashes", read_and_replace)
    response = service.client.post(f"/api/repositories/{repo_id}/verify-local")
    assert response.status_code == 409, response.text
