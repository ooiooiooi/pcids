"""Build a compact execution timeline from the task runner's own phase events."""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Iterable, Protocol


START_ROWS = 12
RECENT_ROWS = 12

# The trace is exposed in task and record details. Only fixed stage names and
# status codes cross that boundary, regardless of the runner's log payload.
TRACE_STAGES = frozenset({
    "runtime_prepare", "dispatch", "selection", "environment", "connection", "prepare", "precheck",
    "artifact", "firmware_address", "integrity", "consistency", "execution", "agent-script",
    "burner-environment", "target-check", "write-verify", "retry", "rollback", "ssh-connect",
    "ssh-upload", "ssh-command", "sylix-precheck", "sylix-upload", "sylix-autostart", "hybrid-config",
    "hybrid-ftp-upload", "hybrid-serial-login", "hybrid-serial-script", "hybrid-sylixos-probe",
    "hybrid-tftp-pmon", "hybrid-tftp-server", "hybrid-tftp-stage", "hybrid-upload-artifact",
})
TERMINAL_STATUSES = {
    "success": "success",
    "failed": "failed",
    "error": "failed",
    "timeout": "timeout",
    "skipped": "skipped",
}


class TraceEvent(Protocol):
    stage: str
    status: str
    monotonic_ns: int


@dataclass(frozen=True)
class Phase:
    ordinal: int
    stage: str
    status: str
    start_ms: int
    duration_ms: int | None

    def to_dict(self) -> dict[str, str | int | None]:
        return {
            "stage": self.stage,
            "status": self.status,
            "start_ms": self.start_ms,
            "duration_ms": self.duration_ms,
        }


@dataclass
class StageTiming:
    samples: int = 0
    total_ms: int = 0

    def record(self, duration_ms: int) -> None:
        self.samples += 1
        self.total_ms += duration_ms

    def to_dict(self) -> dict[str, int]:
        return {"samples": self.samples, "total_ms": self.total_ms}


@dataclass
class TraceGroup:
    attempt: int
    start_ms: int
    end_ms: int
    outcome: str | None = None
    pending: dict[str, tuple[int, int]] = field(default_factory=dict)
    first: list[Phase] = field(default_factory=list)
    recent: deque[Phase] = field(default_factory=lambda: deque(maxlen=RECENT_ROWS))
    counts: Counter[str] = field(default_factory=Counter)
    stage_timings: dict[str, StageTiming] = field(default_factory=dict)
    longest: Phase | None = None

    def _append(self, phase: Phase) -> None:
        self.counts[phase.status] += 1
        if phase.duration_ms is not None:
            timing = self.stage_timings.setdefault(phase.stage, StageTiming())
            timing.record(phase.duration_ms)
            longest_ms = self.longest.duration_ms if self.longest else None
            if longest_ms is None or phase.duration_ms > longest_ms:
                self.longest = phase

        # A phase may complete after a nested phase that started later. Keep the
        # earliest and latest rows by start order, independent of finish order.
        if len(self.first) < START_ROWS or phase.ordinal < self.first[-1].ordinal:
            self.first.append(phase)
            self.first.sort(key=lambda item: item.ordinal)
            if len(self.first) <= START_ROWS:
                return
            phase = self.first.pop()
        recent = sorted([*self.recent, phase], key=lambda item: item.ordinal)
        self.recent.clear()
        self.recent.extend(recent[-RECENT_ROWS:])

    def observe(self, ordinal: int, event: TraceEvent, at_ms: int) -> None:
        self.end_ms = at_ms
        if event.stage in {"attempt", "task"}:
            status = TERMINAL_STATUSES.get(event.status)
            if status is not None:
                self.outcome = status
            return
        if event.stage not in TRACE_STAGES:
            return
        if event.status == "running":
            self.pending.setdefault(event.stage, (ordinal, at_ms))
            return
        status = TERMINAL_STATUSES.get(event.status)
        if status is None:
            if event.status == "warning":
                self._append(Phase(ordinal, event.stage, "warning", at_ms, None))
            return

        start = self.pending.pop(event.stage, None)
        if start is None:
            self._append(Phase(ordinal, event.stage, status, at_ms, None))
        else:
            started_at, started_ms = start
            self._append(Phase(started_at, event.stage, status, started_ms, at_ms - started_ms))

        if event.stage in {"target-check", "write-verify"} and status == "failed":
            self.outcome = "failed"

    def seal(self) -> None:
        for stage, (ordinal, started_ms) in self.pending.items():
            self._append(Phase(ordinal, stage, "unconfirmed", started_ms, None))
        self.pending.clear()

    def to_dict(self) -> dict:
        phases = [*self.first, *self.recent]
        return {
            "attempt": self.attempt,
            "outcome": self.outcome,
            "start_ms": self.start_ms,
            "observed_ms": self.end_ms - self.start_ms,
            "phase_counts": dict(self.counts),
            "stage_timings": {stage: value.to_dict() for stage, value in self.stage_timings.items()},
            "omitted_phases": sum(self.counts.values()) - len(phases),
            "longest_phase": self.longest.to_dict() if self.longest else None,
            "phases": [phase.to_dict() for phase in phases],
        }


def build_task_trace(events: Iterable[TraceEvent], *, outcome: str) -> dict | None:
    groups: list[TraceGroup] = []
    start_ns = None
    at_ms = 0
    attempt = 0
    for ordinal, event in enumerate(events):
        if start_ns is None:
            start_ns = event.monotonic_ns
            groups.append(TraceGroup(attempt=0, start_ms=0, end_ms=0))
        at_ms = max(at_ms, (event.monotonic_ns - start_ns) // 1_000_000)
        if event.stage == "attempt" and event.status == "running":
            groups[-1].seal()
            attempt += 1
            groups.append(TraceGroup(attempt=attempt, start_ms=at_ms, end_ms=at_ms))
        groups[-1].observe(ordinal, event, at_ms)
    if not groups:
        return None

    groups[-1].outcome = outcome
    groups[-1].seal()
    return {
        "schema_version": 1,
        "outcome": outcome,
        "observed_ms": at_ms,
        "attempt_count": attempt,
        "groups": [group.to_dict() for group in groups if group.attempt or group.counts],
    }
