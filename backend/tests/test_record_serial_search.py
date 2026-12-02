import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.models import Base, Product, BurningTask, Record
from backend.routers import records, tasks
from backend.routers.auth import get_current_user
from backend.utils.db import get_db


@pytest.fixture
def context(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'history.db'}", connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(records.router, prefix='/api/records')
    def database():
        with sessions() as db:
            yield db
    user = SimpleNamespace(id=1, role=SimpleNamespace(data_scope='all'), get_permissions=lambda: ['record:view'])
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    with sessions() as db:
        db.add(Product(id=1, name='board', chip_type='ARM', serial_number='BOARD-SN-001'))
        db.add(BurningTask(id=1, product_id=1, software_name='fw.bin', serial_number='TASK-SNAPSHOT'))
        db.add_all([
            Record(software_name='fw.bin', operator='tester', result='成功', id=1, type='burn', serial_number='RECORD-SNAPSHOT', operation_time=datetime.now(), log_data='{}'),
            Record(software_name='fw.bin', operator='tester', result='成功', id=2, type='burn', operation_time=datetime.now(), log_data=json.dumps({'serial_number': 'LOG-SNAPSHOT'})),
            Record(software_name='fw.bin', operator='tester', result='成功', id=3, type='burn', operation_time=datetime.now(), log_data=json.dumps({'task_id': 1})),
            Record(software_name='fw.bin', operator='tester', result='成功', id=4, type='burn', operation_time=datetime.now(), log_data=json.dumps({'board_name': 'board'})),
            Record(software_name='fw.bin', operator='tester', result='成功', id=5, type='burn', operation_time=datetime.now(), log_data='legacy non-JSON'),
        ])
        db.commit()
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, sessions=sessions, user=user)
    engine.dispose()


@pytest.mark.parametrize('serial,id', [('RECORD-SNAPSHOT', 1), ('LOG-SNAPSHOT', 2), ('TASK-SNAPSHOT', 3), ('BOARD-SN-001', 4)])
def test_search_and_display_agree_for_new_and_legacy_records(context, serial, id):
    response = context.client.get('/api/records', params={'keyword': serial})
    assert response.status_code == 200, response.text
    rows = response.json()['data']
    assert [row['id'] for row in rows] == [id]
    assert rows[0]['serial_number'] == serial


def test_serial_search_remains_scoped(context):
    context.user.role.data_scope = 'self'
    response = context.client.get('/api/records', params={'keyword': 'BOARD-SN-001'})
    assert response.status_code == 200, response.text
    assert response.json()['data'] == []


def test_task_preparation_snapshots_the_board_serial(context, monkeypatch):
    with context.sessions() as db:
        from backend.models import Repository
        db.add(Repository(id=1, name='fw.bin'))
        db.commit()
        task = BurningTask(product_id=1, repository_id=1, task_type='board', software_name='fw.bin')
        monkeypatch.setattr(tasks, '_resolve_missing_task_burner', lambda *args: None)
        script = SimpleNamespace(id=1)
        monkeypatch.setattr(tasks, '_resolve_task_script', lambda *args, **kwargs: script)
        monkeypatch.setattr(tasks, 'normalize_execution_config', lambda config, *_: config)
        monkeypatch.setattr(tasks, 'validate_script_execution_config', lambda config, *_ , **kwargs: config)
        monkeypatch.setattr(tasks, '_validate_task_creation_payload', lambda *args: None)
        tasks._prepare_submission_config(db, task, SimpleNamespace(id=1))
        assert task.serial_number == 'BOARD-SN-001'
