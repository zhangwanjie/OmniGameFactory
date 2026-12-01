"""Offline adapter contract and synthetic FakeAdapter ONLY. No model transports."""
from dataclasses import asdict, dataclass
import copy
import threading
import time
from typing import Protocol

from app.services.model_registry import GIB
from app.services.resource_monitor import MemorySnapshot, ReleaseEvidence


class TraceRecorder:
    def __init__(self):
        self._rows = []
        self._mutex = threading.Lock()

    def record(self, event, context, **details):
        with self._mutex:
            row = dict(sequence=len(self._rows) + 1, event=event,
                       model_key=context.model_key, stage_id=context.stage_id,
                       lease_owner=context.lease_owner, lease_epoch=context.lease_epoch,
                       operation_id=context.operation_id, **details)
            self._rows.append(copy.deepcopy(row))
            return copy.deepcopy(row)

    @property
    def rows(self):
        with self._mutex:
            return copy.deepcopy(self._rows)


class Adapter(Protocol):
    model_key: str
    def record(self, event, context, **details): ...
    def load(self, context) -> bool: ...
    def ready(self, context) -> bool: ...
    def submit(self, context, payload): ...
    def drain(self, context) -> bool: ...
    def unload(self, context) -> bool: ...
    def verify_release(self, context) -> ReleaseEvidence: ...
    def inspect(self, context) -> ReleaseEvidence: ...


@dataclass(frozen=True)
class FakeScenario:
    load_success: bool = True
    ready_success: bool = True
    drain_success: bool = True
    unload_success: bool = True
    resident_after_unload: bool = False
    process_exited: bool = True
    child_processes_exited: bool = True
    port_closed: bool = True
    inflight_zero: bool = True
    memory_restored: bool = True
    psi_status: str | None = "clear"
    oom_delta: int | None = 0
    http_status: int = 200
    crash_on_submit: bool = False
    initial_resident: bool | None = False


class FakeAdapter:
    """All readiness/memory/outputs are explicitly synthetic fixture data."""
    def __init__(self, model_key, *, scenario=None, trace=None, clock=time.monotonic,
                 hooks=None):
        self.model_key = model_key
        self.scenario = scenario or FakeScenario()
        self.trace = trace if trace is not None else TraceRecorder()
        self.clock = clock
        self.hooks = dict(hooks or {})
        self._resident = self.scenario.initial_resident
        self._service_running = self._resident
        self._running = False

    def record(self, event, context, **details):
        return self.trace.record(event, context, **details)

    def _event(self, event, context):
        if context.model_key != self.model_key:
            raise ValueError("Adapter model mismatch")
        self.record(event, context, resident=self._resident, running=self._running,
                    evidence_level="offline_fixture")
        hook = self.hooks.get(event)
        if hook:
            hook()

    def load(self, context):
        self._event("load", context)
        # Failure can still leave a partial model: cleanup must run.
        self._service_running = True
        self._resident = True
        self.record("load_result", context, success=self.scenario.load_success, resident=self._resident)
        return self.scenario.load_success

    def ready(self, context):
        self._event("ready", context)
        self.record("ready_result", context, success=self.scenario.ready_success)
        return self.scenario.ready_success

    def submit(self, context, payload):
        if self._resident is not True or self._running:
            raise RuntimeError("Fake model not ready")
        self._running = True
        try:
            self._event("submit", context)
            if self.scenario.crash_on_submit:
                self._resident = None
                self._service_running = False
                raise RuntimeError("Synthetic service crash")
            return {"evidence_level": "offline_fixture", "output": copy.deepcopy(payload)}
        finally:
            self._running = False

    def drain(self, context):
        self._event("drain", context)
        success = self.scenario.drain_success and not self._running
        self.record("drain_result", context, success=success)
        return success

    def unload(self, context):
        self._event("unload", context)
        if self.scenario.unload_success:
            self._resident = self.scenario.resident_after_unload
            self._service_running = self._resident
        self.record("unload_result", context, success=self.scenario.unload_success, resident=self._resident)
        return self.scenario.unload_success

    def _evidence(self, context):
        stopped = self._service_running is False and self._resident is False
        s = self.scenario
        return ReleaseEvidence(
            model_key=context.model_key, stage_id=context.stage_id,
            lease_owner=context.lease_owner, lease_epoch=context.lease_epoch,
            operation_id=context.operation_id,
            service_stopped=stopped,
            process_exited=stopped and s.process_exited,
            child_processes_exited=stopped and s.child_processes_exited,
            port_closed=stopped and s.port_closed,
            inflight_requests_zero=not self._running and s.inflight_zero,
            memory_observation_valid=s.memory_restored,
            memory_after=MemorySnapshot(100 * GIB if s.memory_restored else 8 * GIB,
                                        self.clock(), swap_used=0),
            psi_status=s.psi_status, oom_delta=s.oom_delta,
            observation_seconds=20.0, observation_samples=20,
            available_range_bytes=0, http_status=s.http_status)

    def verify_release(self, context):
        self._event("verify_release", context)
        return self._evidence(context)

    def inspect(self, context):
        self._event("inspect", context)
        return self._evidence(context)

    def snapshot(self):
        return {"model_key": self.model_key, "resident": self._resident,
                "service_running": self._service_running, "running": self._running,
                "scenario": asdict(self.scenario), "evidence_level": "offline_fixture"}

