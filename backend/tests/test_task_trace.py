import json

from backend.utils.task_execution import ExecutionEvent
from backend.utils.task_trace import RECENT_ROWS, START_ROWS, build_task_trace


def event(stage, status, elapsed_ms, wall_ms=0):
    return ExecutionEvent(
        stage=stage, status=status, message="fixture-password", details={"token": "fixture-token"},
        ts_ms=wall_ms, monotonic_ns=1_000_000_000 + elapsed_ms * 1_000_000,
    )


def test_trace_pairs_phases_in_start_order_with_nested_and_repeated_events():
    trace = build_task_trace([
        event("attempt", "running", 0, 100),
        event("execution", "running", 2, 110),
        event("agent-script", "running", 3, 120),
        event("agent-script", "running", 5, 80),
        event("agent-script", "success", 8, 90),
        event("agent-script", "running", 10, 90),
        event("agent-script", "success", 14, 70),
        event("execution", "success", 16, 60),
        event("task", "success", 17, 50),
    ], outcome="success")
    assert trace["attempt_count"] == 1
    assert trace["observed_ms"] == 17
    group, = trace["groups"]
    assert [(item["stage"], item["duration_ms"]) for item in group["phases"]] == [
        ("execution", 14), ("agent-script", 5), ("agent-script", 4),
    ]
    assert group["longest_phase"] == group["phases"][0]
    assert group["stage_timings"] == {"agent-script": {"samples": 2, "total_ms": 9}, "execution": {"samples": 1, "total_ms": 14}}


def test_trace_does_not_use_a_retry_event_as_a_phase_end():
    trace = build_task_trace([
        event("runtime_prepare", "running", 0),
        event("runtime_prepare", "success", 4),
        event("attempt", "running", 6),
        event("execution", "running", 8),
        event("execution", "timeout", 10),
        event("agent-script", "running", 10),
        event("attempt", "failed", 12),
        event("retry", "warning", 14),
        event("attempt", "running", 16),
        event("execution", "running", 20),
    ], outcome="terminated")
    assert trace["attempt_count"] == 2
    prepare, first, last = trace["groups"]
    assert [item["outcome"] for item in [prepare, first, last]] == [None, "failed", "terminated"]
    assert [first["start_ms"], first["observed_ms"]] == [6, 8]
    assert [(item["status"], item["duration_ms"]) for item in first["phases"]] == [
        ("timeout", 2), ("unconfirmed", None), ("warning", None),
    ]
    assert last["phases"] == [{"stage": "execution", "status": "unconfirmed", "start_ms": 20, "duration_ms": None}]


def test_trace_keeps_earliest_and_latest_start_order_and_counts_the_full_group():
    events = [event("attempt", "running", 0), event("execution", "running", 1)]
    for index in range(2, 52):
        events.append(event("artifact", "success", index))
    events.append(event("execution", "failed", 52))
    trace = build_task_trace(events, outcome="failed")
    result = trace["groups"][0]
    assert result["phase_counts"] == {"success": 50, "failed": 1}
    assert result["omitted_phases"] == 51 - START_ROWS - RECENT_ROWS
    assert [row["start_ms"] for row in result["phases"]] == [
        *range(1, START_ROWS + 1), *range(52 - RECENT_ROWS, 52),
    ]
    assert result["longest_phase"]["duration_ms"] == 51


def test_trace_excludes_runtime_details_and_unrecognized_stage_names():
    trace = build_task_trace([
        event("arbitrary-command-access-token", "error", 0),
        event("firmware_address", "error", 1),
    ], outcome="failed")
    assert trace["groups"][0]["phases"][0]["stage"] == "firmware_address"
    payload = json.dumps(trace)
    assert "access-token" not in payload and "fixture-password" not in payload and "fixture-token" not in payload
    assert build_task_trace([], outcome="failed") is None
