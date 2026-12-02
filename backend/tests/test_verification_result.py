import json
from types import SimpleNamespace

import pytest

from backend.utils.verification_result import parse_write_verification_result
from backend.utils.burner_automation import SYSTEM_SCRIPT_CATALOG, build_system_script_content
from backend.utils.task_execution import validate_script_execution_config


@pytest.mark.parametrize('path', ['failed_build.bin', 'mismatch.bin', 'verify_fail.bin'])
def test_command_and_filename_cannot_override_success(path):
    log = f'[EXEC] program_flash -verify -f "C:/firmware/{path}"\n[WRITE_VERIFY] PASS'
    assert parse_write_verification_result(log) is True


@pytest.mark.parametrize('log', [
    '[EXEC] echo [WRITE_VERIFY] PASS',
    '[EXEC] program_flash -verify -f "failed_build.bin"',
    '[CONFIG] WRITE_VERIFY=0\nwrite failed',
    '[VERIFY_SETUP] FAIL: missing parser',
    '',
])
def test_unverified_or_unexecuted_is_unknown(log):
    assert parse_write_verification_result(log) is None


@pytest.mark.parametrize('log', ['[WRITE_VERIFY] FAIL: readback mismatch', 'Verification failed!', 'Verification failed at address 0x1000', '[ERROR] Verification failed: readback mismatch', '[WRITE_VERIFY] PASS\n[WRITE_VERIFY] FAIL: second range'])
def test_actual_failure_is_not_hidden(log):
    assert parse_write_verification_result(log) is False


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('stale_fixed_flag', [False, True])
def test_jlink_pyocd_preserves_user_choice(enabled, stale_fixed_flag):
    item = next(x for x in SYSTEM_SCRIPT_CATALOG if x['name'] == 'jlink_v4_arm_mcu_flash')
    defaults = dict(item['default_config'], write_verify_fixed=stale_fixed_flag)
    script = SimpleNamespace(name=item['name'], is_system=1, default_config_json=json.dumps(defaults))
    config = validate_script_execution_config({'target_chip': 'STM32F103RC', 'write_verify': enabled}, script, 'firmware.hex')
    assert config['write_verify'] is enabled
    source = build_system_script_content(script.name, 'J-LINK')
    assert source.index('set "WRITE_VERIFY=1"') > source.index(':PCIDS_JLINK_OFFICIAL')


def test_gdlink_template_rejects_verification_before_executing_command():
    source = build_system_script_content('gdlink_arm_mcu_flash', 'GDLINK')
    branch = source[source.index('if not "%GDLINK_CMD_TEMPLATE%"'):source.index('set "PCIDS_CMD=%GDLINK_CMD_TEMPLATE%"')]
    assert 'if "%WRITE_VERIFY%"=="1"' in branch
    assert 'exit /b 2' in branch
    assert '[VERIFY_SETUP] FAIL:' in branch
