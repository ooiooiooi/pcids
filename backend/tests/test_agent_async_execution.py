import asyncio
import threading
from pathlib import Path

import pytest

from backend.routers import tasks
from backend.utils.verification_result import execution_success_message
from backend.utils.burner_automation import build_system_script_content


@pytest.mark.parametrize('timeout', [None, 0, 30])
def test_agent_upload_and_execution_leave_event_loop_available(tmp_path, monkeypatch, timeout):
    artifact = tmp_path / 'firmware.bin'
    artifact.write_bytes(b'firmware')
    loop_thread = threading.get_ident()
    calls = []
    def upload(url, path, timeout_seconds):
        assert threading.get_ident() != loop_thread
        assert path == str(artifact)
        calls.append('upload')
        return {'data': {'path': 'D:/staged/firmware.bin'}}
    def post(url, payload, timeout_seconds):
        assert threading.get_ident() != loop_thread
        assert payload['env']['FIRMWARE_PATH'] == 'D:/staged/firmware.bin'
        assert timeout_seconds == (timeout + 10 if timeout else None)
        calls.append('execute')
        return {'data': {'success': True, 'log': 'done', 'failure_reason': ''}}
    monkeypatch.setattr(tasks, '_http_upload_file', upload)
    monkeypatch.setattr(tasks, '_http_post_json', post)
    result = asyncio.run(tasks._execute_script_via_agent('http://127.0.0.1:9999', 'review', 'echo test', 'bat', {}, timeout, artifact_path=str(artifact)))
    assert result == (True, 'done', '')
    assert calls == ['upload', 'execute']


def test_slow_agent_does_not_starve_heartbeat(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    def post(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {'data': {'success': True, 'log': 'done'}}
    monkeypatch.setattr(tasks, '_http_post_json', post)
    async def check():
        job = asyncio.create_task(tasks._execute_script_via_agent('http://127.0.0.1:9999', 'review', 'echo test', 'bat', {}, 1))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.sleep(0)
            assert not job.done()
        finally:
            release.set()
        assert (await asyncio.wait_for(job, 2))[0]
    asyncio.run(check())


@pytest.mark.parametrize('kind', ['board', 'os', 'hybrid'])
def test_success_does_not_claim_unperformed_verification(kind):
    assert '校验通过' not in execution_success_message(kind, None)
    assert '校验通过' not in execution_success_message(kind, False)
    assert '写入后校验通过' in execution_success_message('board', True)


def test_al321_forwards_verify_to_actual_wrapper_in_both_target_modes():
    source = build_system_script_content('al321_fpga_mcu_flash', 'AL321')
    calls = [line for line in source.splitlines() if '-File "!AL321_PROGRAM_FLASH_STREAM_SCRIPT!"' in line]
    assert len(calls) == 2
    assert all('-WriteVerify "%WRITE_VERIFY%"' in line for line in calls)
    wrapper = (Path(__file__).resolve().parents[2] / 'tools/burners/AL321/run-program-flash-stream.ps1').read_text()
    assert '[ValidateSet("0", "1")][string]$WriteVerify = "0"' in wrapper
    assert 'if ($WriteVerify -eq "1") { $programArgs += "-verify" }' in wrapper
    assert wrapper.index('$programArgs += "-verify"') < wrapper.index('& $ProgramFlashExe @programArgs')


@pytest.mark.parametrize('status', [1, 4])
def test_remote_termination_cannot_release_a_running_device(monkeypatch, status):
    from types import SimpleNamespace
    from fastapi import HTTPException
    task = SimpleNamespace(status=status, burner_id=None, agent_url='http://127.0.0.1:9999')
    monkeypatch.setattr(tasks, '_get_scoped_task_or_404', lambda *args: task)
    def forbidden(*args, **kwargs):
        raise AssertionError('Remote task state must not be changed without remote stop support')
    monkeypatch.setattr(tasks, '_request_task_termination', forbidden)
    monkeypatch.setattr(tasks, '_finalize_task_as_terminated', forbidden)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(tasks.terminate_task(1, request=None, db=SimpleNamespace(), current_user=SimpleNamespace()))
    assert exc.value.status_code == 409
    assert task.status == status
    assert '设备占用暂不释放' in exc.value.detail
