import asyncio
import ipaddress
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend import main


def test_lifespan_marks_backend_ready_only_after_hardware_diagnostics_finish():
    diagnostics_started = threading.Event()
    release_diagnostics = threading.Event()

    def slow_diagnostics():
        diagnostics_started.set()
        release_diagnostics.wait(timeout=5)

    async def exercise_lifespan():
        fake_app = SimpleNamespace(state=SimpleNamespace())
        with (
            patch.object(main, "describe_artifact_master_key_source", return_value={"source": "test"}),
            patch.object(main, "init_db"),
            patch.object(main.tasks, "recover_interrupted_tasks"),
            patch.object(main.protocol_tests, "recover_interrupted_protocol_sessions"),
            patch.object(main.repositories, "recover_repository_auto_sync_jobs"),
            patch.object(main.injections, "recover_interrupted_injections"),
            patch.object(main.injections, "shutdown_active_injections"),
            patch.object(main.protocol_tests, "cleanup_protocol_session_resources"),
            patch.object(main, "_run_startup_diagnostics", side_effect=slow_diagnostics),
        ):
            async with main.lifespan(fake_app):
                started = await asyncio.to_thread(diagnostics_started.wait, 1)
                assert started is True
                assert release_diagnostics.is_set() is False
                assert fake_app.state.startup_diagnostics_complete is False
                release_diagnostics.set()
                await asyncio.wait_for(fake_app.state.startup_diagnostics_task, timeout=2)
                assert fake_app.state.startup_diagnostics_complete is True

    asyncio.run(exercise_lifespan())


def test_noncritical_startup_diagnostics_do_not_raise():
    with (
        patch.object(main, "configure_bundled_tools", side_effect=RuntimeError("vendor probe failed")),
        patch.object(main.logger, "exception") as exception_log,
    ):
        main._run_startup_diagnostics()

    exception_log.assert_called_once_with("startup.diagnostics.failed")


def test_health_waits_until_startup_diagnostics_are_complete():
    main.app.state.startup_diagnostics_complete = False
    starting_response = asyncio.run(main.health_check())
    assert starting_response.status_code == 503

    main.app.state.startup_diagnostics_complete = True
    ready_response = asyncio.run(main.health_check())
    assert ready_response["status"] == "ok"


def test_sync_center_conflict_aborts_startup_before_opening_database():
    fake_app = SimpleNamespace(state=SimpleNamespace())
    center = "http://192.0.2.10:8000"
    config = {"enabled": True, "role": "server", "server_base_url": "", "server_port": 8000}

    async def start():
        async with main.lifespan(fake_app):
            pytest.fail("The duplicate center reached API startup")

    with (
        patch.object(main.business_sync, "_get_repository_data_sync_config", return_value=config),
        patch.object(main.business_sync, "_get_service_node_addresses", return_value={"192.0.2.9"}),
        patch.object(
            main.business_sync, "_get_lan_agent_scan_networks", return_value=[ipaddress.IPv4Network("192.0.2.8/30")]
        ),
        patch.object(
            main.business_sync, "_read_sync_center_probe",
            return_value={"service": "pcids-backend", "repository_sync_center": True, "status": "starting"},
        ) as probe,
        patch.object(main, "init_db") as init,
        pytest.raises(RuntimeError, match="PCIDS_SYNC_CENTER_CONFLICT"),
    ):
        asyncio.run(start())
    probe.assert_called_once_with(center, "/health", 0.5)
    init.assert_not_called()


@pytest.mark.parametrize(("enabled", "role"), [(False, "server"), (True, "client"), (True, "standalone")])
def test_other_roles_do_not_run_sync_center_startup_discovery(enabled, role):
    with (
        patch.object(main.business_sync, "_get_repository_data_sync_config", return_value={"enabled": enabled, "role": role}),
        patch.object(main.business_sync, "_find_active_sync_center") as find,
    ):
        assert main.business_sync.validate_sync_center_startup() is False
    find.assert_not_called()


def test_configured_address_can_detect_a_legacy_sync_center():
    center = "https://sync.example.test:8443"
    config = {
        "enabled": True, "role": "server", "server_base_url": center, "server_port": 8443, "is_self_target": False,
    }
    with (
        patch.object(main.business_sync, "_get_repository_data_sync_config", return_value=config),
        patch.object(
            main.business_sync, "_read_sync_center_probe",
            side_effect=[
                {"service": "pcids-backend", "status": "ok"},
                {"data": {"service": "pcids-repository-peer-sync"}},
            ],
        ) as probe,
        patch.object(main.business_sync, "build_repository_sync_headers", return_value={"X-Test": "agent"}),
        pytest.raises(RuntimeError, match=center),
    ):
        main.business_sync.validate_sync_center_startup()
    assert probe.call_args_list[-1].args == (center, "/api/repositories/peer-sync/v1/health", 2.0)
    assert probe.call_args_list[-1].kwargs == {"headers": {"X-Test": "agent"}}


def test_discovery_ignores_clients_and_does_not_authenticate_to_unknown_hosts():
    for health in (
        {"service": "pcids-backend", "repository_sync_center": False},
        {"service": "pcids-backend"},
        {"service": "some-other-service", "repository_sync_center": True},
    ):
        with patch.object(main.business_sync, "_read_sync_center_probe", return_value=health) as probe:
            assert main.business_sync._is_sync_center("http://192.0.2.10:8000") is False
        probe.assert_called_once_with("http://192.0.2.10:8000", "/health", 0.5)


def test_operation_log_sanitizes_nested_injection_config_secrets():
    sanitized = main._sanitize_log_data(
        {
            "config": '{"login_username":"root","login_password":"secret","auth":{"private_key":"pem"}}',
        }
    )

    assert "secret" not in sanitized["config"]
    assert "pem" not in sanitized["config"]
    assert "***" in sanitized["config"]


def test_operation_log_does_not_echo_malformed_config_text():
    sanitized = main._sanitize_log_data({"config": "login_password=secret"})

    assert sanitized["config"] == "***"
