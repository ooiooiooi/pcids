import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import Base, Burner, Product, Script
from backend.models.ide import IDE
from backend.routers import scripts
from backend.routers.auth import get_current_user
from backend.utils.db import get_db
from backend.utils.script_binding import match_runtime_association, validate_script_binding_payload
from backend.utils.script_binding_review import BurnerReviewEntry, ScriptReviewCatalog, ScriptReviewInput, inspect_saved_script


def test_runtime_matching_preserves_legacy_delimiters_and_chip_aliases():
    assert match_runtime_association("其他; STM32F407VGT6 |ARM", ["STM32F407"])
    assert match_runtime_association("其他，J-LINK/PWLINK2", ["J_Link"])
    assert not match_runtime_association("ARM", ["ARM64"])
    assert match_runtime_association("", [])


def test_review_uses_runtime_matching_and_keeps_configuration_values_private():
    catalog = ScriptReviewCatalog(
        boards=(("测试板", "STM32F407VGT6", "ARM"),),
        burners=(BurnerReviewEntry(("J-LINK",), False),), ide_names=frozenset({"keil"}),
    )
    script = ScriptReviewInput(1, "示例", "bat", "fixture script contents", "board", False, 0,
                               "ARM;旧板卡", "J-LINK", "Keil", '{"login_password":"fixture-secret","login_password":"new-secret"}')
    result = inspect_saved_script(script, catalog)
    assert result["boards"] == [{"binding": "ARM", "matched": 1}, {"binding": "旧板卡", "matched": 0}]
    assert result["burners"] == [{"binding": "J-LINK", "matched": 1, "enabled": 0}]
    assert {row["code"] for row in result["issues"]} == {
        "board_not_found", "burners_all_disabled", "config_duplicate_keys", "unsupported_config_fields",
    }
    text = json.dumps(result)
    assert all(value not in text for value in ("fixture-secret", "new-secret", "login_password", "fixture script contents"))


@pytest.mark.parametrize("raw,code", [("{", "invalid_config_json"), ("[]", "config_not_object"),
                                      ('{"x":NaN}', "invalid_config_json"), (" " * 70000, "config_review_limit")],
                         ids=["broken-json", "array", "non-json-number", "size-limit"])
def test_saved_config_review_handles_legacy_payloads(raw, code):
    catalog = ScriptReviewCatalog((), (), frozenset())
    script = ScriptReviewInput(1, "示例", "py", "content", "os", True, 0, None, None, None, None)
    result = inspect_saved_script(replace(script, default_config=raw), catalog)
    assert code in {issue["code"] for issue in result["issues"]}


def test_multivalue_default_produces_a_validation_error():
    with pytest.raises(HTTPException) as error:
        validate_script_binding_payload("board", "J-LINK", {"interface_type": ["SWD"], "interface_type_options": ["SWD"]})
    assert error.value.status_code == 400 and "单个值" in error.value.detail


def test_binding_review_endpoint_honors_catalog_permissions_and_request_order(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'script-review.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add_all([Product(name="测试板", chip_type="ARM"), Burner(name="J-LINK", type="J-LINK"), IDE(name="Keil", name_key="keil")])
        first = Script(name="正常脚本", type="bat", content="fixture", task_type="board",
                       associated_board="测试板", associated_burner="J-LINK", associated_ide="Keil")
        second = Script(name="空脚本", type="bat", content="", task_type="board")
        db.add_all([first, second])
        db.flush()
        first_id, second_id = first.id, second.id
        db.commit()

    app = FastAPI()
    app.include_router(scripts.router, prefix="/api/scripts")
    permissions = ["script:view"]

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(get_permissions=lambda: permissions)
    monkeypatch.setattr(scripts, "ensure_schema", lambda: None)
    with TestClient(app) as client:
        url = "/api/scripts/binding-review"
        payload = {"script_ids": [second_id, 99999, first_id, second_id]}
        response = client.post(url, json=payload)
        assert response.status_code == 200, response.text
        review = response.json()["data"]
        assert review["checks"] == {"board_catalog": False, "burner_catalog": False}
        assert [row["id"] for row in review["results"]] == [second_id, first_id]
        assert review["results"][1]["boards"][0]["matched"] is None
        assert review["missing_ids"] == [99999]
        assert review["summary"] == {"clear": 0, "review": 1, "issues": 1}
        permissions.extend(["product:view", "burner:view"])
        review = client.post(url, json=payload).json()["data"]
        assert review["summary"] == {"clear": 1, "review": 0, "issues": 1}
        assert review["results"][1]["burners"][0]["enabled"] == 1
        assert client.post(url, json={"script_ids": [2**64]}).status_code == 422
        assert client.post(url, json={"script_ids": []}).status_code == 422
        permissions.clear()
        assert client.post(url, json=payload).status_code == 403
    engine.dispose()
