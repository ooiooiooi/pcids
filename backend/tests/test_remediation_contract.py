from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from backend.utils.flash_readback import compare_ranges, firmware_ranges
from backend.utils.burner_automation import SYSTEM_SCRIPT_CATALOG, build_system_script_content
from backend.utils.task_execution import validate_script_execution_config
from backend.utils.report_pdf import render_report_pdf


def test_readback_accepts_identical_sparse_ranges():
    memory = {0x1000: b'abc', 0x2000: b'def'}
    compare_ranges([(key, value) for key, value in memory.items()], lambda addr, size: memory[addr])


@pytest.mark.parametrize('actual', [b'abX', b'ab'])
def test_readback_rejects_mismatch_or_truncated_read(actual):
    with pytest.raises(ValueError):
        compare_ranges([(0x1000, b'abc')], lambda addr, size: actual)


def test_readback_reports_the_first_mismatched_byte_and_erased_chunk():
    with pytest.raises(ValueError, match=r"at 0x08000002: expected 0x10, read 0xFF; all 4 readback bytes are 0xFF"):
        compare_ranges([(0x08000000, b"\xff\xff\x10\x30")], lambda address, size: b"\xff" * size)


def test_readback_propagates_transport_failure():
    def fail(addr, size):
        raise OSError('disconnected')
    with pytest.raises(OSError):
        compare_ranges([(0x1000, b'abc')], fail)


def test_binary_requires_address(tmp_path):
    path = tmp_path / 'firmware.bin'
    path.write_bytes(b'abc')
    with pytest.raises(ValueError):
        firmware_ranges(path)
    assert firmware_ranges(path, '0x1000') == [(0x1000, b'abc')]


def test_download_is_a_real_pdf():
    pdf = render_report_pdf('<html><head><style>secret</style></head><body><h1>通信协议验证报告</h1><p>测试通过</p></body></html>')
    assert pdf.startswith(b'%PDF-')
    assert pdf.rstrip().endswith(b'%%EOF')


@pytest.mark.parametrize('name,options', [
    ('stlink_stm32_mcu_flash', ['全片擦除', '不擦除']),
    ('jlink_v4_arm_mcu_flash', ['全片擦除', '自动擦除']),
    ('pwlink_v2_arm_mcu_flash', ['全片擦除', '扇区擦除']),
    ('gdlink_arm_mcu_flash', ['全片擦除']),
    ('hdsc_ccid_arm_mcu_flash', ['全片擦除', '不预擦除']),
    ('gowin_usb_cable_fpga_flash', ['擦除后烧录']),
])
def test_device_erase_contract(name, options):
    cfg = next(item['default_config'] for item in SYSTEM_SCRIPT_CATALOG if item['name'] == name)
    assert cfg['erase_mode_options'] == options


def test_pwlink_rejects_obsolete_no_erase():
    import json
    item = next(item for item in SYSTEM_SCRIPT_CATALOG if item['name'] == 'pwlink_v2_arm_mcu_flash')
    script = SimpleNamespace(name=item['name'], is_system=1, default_config_json=json.dumps(item['default_config']))
    with pytest.raises(HTTPException) as exc:
        validate_script_execution_config({'erase_mode': '不擦除', 'target_chip': 'STM32F103RC'}, script, 'firmware.hex')
    assert '重新选择' in exc.value.detail


def test_native_eeprom_changes_programming_ranges():
    source = build_system_script_content('mplab_icd3_pic_flash', 'MPLAB ICD 3 DV164035')
    assert 'set "IPECMD_PROGRAM_ARG=-MP -MC"' in source
    assert '-F"%FIRMWARE_PATH%" !IPECMD_PROGRAM_ARG!' in source


def test_pyocd_readback_precedes_completion():
    source = build_system_script_content('pwlink_v2_arm_mcu_flash', 'PWLINK2')
    assert source.index('PCIDS_VERIFY_HELPER') < source.index('set "PYOCD_COMPLETE_EXIT=0"')
    assert 'if not "!PCIDS_VERIFY_EXIT!"=="0" exit /b' in source


def test_pdf_endpoint_downloads_without_print_window(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.models import Base
    from backend.routers import protocol_tests
    from backend.routers.auth import get_current_user
    from backend.utils.db import get_db
    from backend.tests.test_protocol_report_fields import ProtocolReportFieldsTests
    engine = create_engine(f"sqlite:///{tmp_path / 'pdf.db'}", connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add(ProtocolReportFieldsTests()._build_ethernet_session())
        db.commit()
    app = FastAPI()
    app.include_router(protocol_tests.router, prefix='/api/protocol-tests')
    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    user = SimpleNamespace(id=7, username="admin", get_permissions=lambda: ['protocol:view', 'protocol:export'])
    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(protocol_tests, 'ensure_schema', lambda: None)
    with TestClient(app) as client:
        response = client.get('/api/protocol-tests/10/report/pdf')
        assert response.status_code == 200, response.text
        assert response.content.startswith(b'%PDF-')
        assert response.headers['content-type'] == 'application/pdf'
        assert 'attachment;' in response.headers['content-disposition']
        assert client.get('/api/protocol-tests/999/report/pdf').status_code == 404
        # Both PDF slots may be busy without blocking the async application.
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from backend.utils import report_pdf
        entered = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        count = [0]
        def slow_pdf(html):
            with lock:
                count[0] += 1
                if count[0] == 2:
                    entered.set()
            assert release.wait(10)
            return b'%PDF-stub'
        async def health():
            return {'ok': True}
        app.add_api_route('/health', health)
        monkeypatch.setattr(report_pdf, 'render_report_pdf', slow_pdf)
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(client.get, '/api/protocol-tests/10/report/pdf')
            second = pool.submit(client.get, '/api/protocol-tests/10/report/pdf')
            try:
                assert entered.wait(3), 'PDF generation must run outside the event loop'
                assert pool.submit(client.get, '/health').result(timeout=2).status_code == 200
                busy = pool.submit(client.get, '/api/protocol-tests/10/report/pdf').result(timeout=2)
                assert busy.status_code == 429
                assert busy.headers['retry-after'] == '2'
            finally:
                release.set()
            assert first.result(timeout=3).status_code == 200
            assert second.result(timeout=3).status_code == 200
        # The slots are released even when rendering fails.
        def broken_pdf(html):
            raise ValueError('renderer failed')
        monkeypatch.setattr(report_pdf, 'render_report_pdf', broken_pdf)
        with pytest.raises(ValueError, match='renderer failed'):
            client.get('/api/protocol-tests/10/report/pdf')
        assert protocol_tests.PDF_EXPORT_SLOTS.acquire(blocking=False)
        assert protocol_tests.PDF_EXPORT_SLOTS.acquire(blocking=False)
        protocol_tests.PDF_EXPORT_SLOTS.release()
        protocol_tests.PDF_EXPORT_SLOTS.release()
        user.get_permissions = lambda: []
        assert client.get('/api/protocol-tests/10/report/pdf').status_code == 403
    engine.dispose()
