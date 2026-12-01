"""Pure byte-based decisions. This module never reads proc, GPU, HTTP or services."""
from dataclasses import dataclass
import math
import time
from app.services.model_registry import MemoryProfile, FLOOR, GIB


def integer(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class MemorySnapshot:
    mem_available: int | None
    sampled_at: float | None
    swap_used: int | None = None


@dataclass(frozen=True)
class Check:
    allowed: bool
    reason: str
    protection: bool = False


@dataclass(frozen=True)
class ReleaseEvidence:
    model_key: str
    stage_id: str
    lease_owner: str
    lease_epoch: int
    operation_id: str
    service_stopped: bool | None
    process_exited: bool | None
    child_processes_exited: bool | None
    port_closed: bool | None
    inflight_requests_zero: bool | None
    memory_observation_valid: bool | None
    memory_after: MemorySnapshot | None
    psi_status: str | None
    oom_delta: int | None
    observation_seconds: float | None = None
    observation_samples: int | None = None
    available_range_bytes: int | None = None
    http_status: int | None = None


_RELEASE_KEY = object()


@dataclass(frozen=True, init=False)
class ReleaseConfirmation:
    evidence: ReleaseEvidence

    def __init__(self, evidence, *, _key=None):
        if _key is not _RELEASE_KEY:
            raise ValueError("Use ResourceMonitor.verify_release to obtain confirmation")
        object.__setattr__(self, "evidence", evidence)


class ResourceMonitor:
    def __init__(self, *, clock=time.monotonic, max_sample_age=5.0,
                 release_window=20.0, max_release_range=2 * GIB, psi_policy='require_clear'):
        if not math.isfinite(max_sample_age) or max_sample_age <= 0:
            raise ValueError("Invalid sample freshness")
        if not math.isfinite(release_window) or release_window < 20:
            raise ValueError("Release window cannot be less than 20 seconds")
        if not integer(max_release_range):
            raise ValueError("Invalid release variation")
        self.clock = clock
        self.max_sample_age = max_sample_age
        self.release_window = release_window
        self.max_release_range = max_release_range
        if psi_policy not in {'require_clear','observe'}:
            raise ValueError('Unknown host PSI policy')
        self.psi_policy=psi_policy

    def sample(self, snapshot):
        if not isinstance(snapshot, MemorySnapshot) or not integer(snapshot.mem_available):
            return Check(False, "memory_missing_or_invalid")
        if snapshot.mem_available < FLOOR:
            return Check(False, f"below_{FLOOR // GIB}_gib", True)
        stamp = snapshot.sampled_at
        if type(stamp) not in (int, float) or not math.isfinite(stamp):
            return Check(False, "memory_timestamp_missing")
        age = self.clock() - stamp
        if not 0 <= age <= self.max_sample_age:
            return Check(False, "memory_stale_or_future")
        if not integer(snapshot.swap_used):
            return Check(False, "swap_unknown")
        return Check(True, "sample_valid")

    def admit(self, profile, snapshot):
        check = self.sample(snapshot)
        if not check.allowed:
            return check
        if not isinstance(profile, MemoryProfile) or profile.validation_level not in {"verified", "fixture_verified"}:
            return Check(False, "memory_profile_unverified")
        if profile.basis not in {"measured_workload", "offline_fixture"} or not profile.evidence_ref:
            return Check(False, "memory_profile_basis_invalid")
        if not all(integer(x) for x in (profile.peak_additional_bytes, profile.reserve_bytes, profile.uncertainty_bytes)):
            return Check(False, "memory_profile_values_invalid")
        if profile.reserve_bytes < FLOOR:
            return Check(False, f"reserve_below_{FLOOR // GIB}_gib")
        required = profile.peak_additional_bytes + profile.reserve_bytes + profile.uncertainty_bytes
        # Swap is observed, never added to available physical memory.
        return Check(snapshot.mem_available >= required,
                     "admitted" if snapshot.mem_available >= required else "insufficient_memory")

    def verify_release(self, evidence, context):
        if not isinstance(evidence, ReleaseEvidence):
            raise ValueError("Release evidence missing")
        if type(evidence.lease_epoch) is not int or evidence.lease_epoch < 0:
            raise ValueError("Invalid release epoch")
        for name in ("model_key", "stage_id", "lease_owner", "lease_epoch", "operation_id"):
            if getattr(evidence, name) != getattr(context, name):
                raise ValueError("Release evidence binding mismatch: " + name)
        for name in ("service_stopped", "process_exited", "child_processes_exited",
                     "port_closed", "inflight_requests_zero", "memory_observation_valid"):
            if getattr(evidence, name) is not True:
                raise ValueError("Release not verified: " + name)
        accepted={'clear'} if self.psi_policy=='require_clear' else {'clear','warning_observed'}
        if evidence.psi_status not in accepted or type(evidence.oom_delta) is not int or evidence.oom_delta != 0:
            raise ValueError("Release pressure/OOM unknown or unsafe")
        if (type(evidence.observation_seconds) not in (int, float)
                or not math.isfinite(evidence.observation_seconds)
                or evidence.observation_seconds < self.release_window
                or not integer(evidence.observation_samples)
                or evidence.observation_samples < math.ceil(self.release_window)
                or not integer(evidence.available_range_bytes)
                or evidence.available_range_bytes > self.max_release_range):
            raise ValueError("Release observation window incomplete")
        check = self.sample(evidence.memory_after)
        if not check.allowed:
            raise ValueError("Release memory invalid: " + check.reason)
        return ReleaseConfirmation(evidence, _key=_RELEASE_KEY)

