"""Offline lifecycle and host-wide fencing. Only temporary/local state file I/O."""
from dataclasses import asdict, dataclass, replace
from enum import Enum
import json
import math
import os
from pathlib import Path
import stat
import threading
import time
from typing import Protocol
from uuid import uuid4

from app.services.model_registry import GROUP
from app.services.resource_monitor import ReleaseConfirmation


class LifecycleError(RuntimeError):
    pass


class ResourceBusy(LifecycleError):
    pass


class NeedsReconcile(LifecycleError):
    pass


class ModelState(str, Enum):
    UNLOADED = "UNLOADED"
    LOADING = "LOADING"
    READY = "READY"
    BUSY = "BUSY"
    DRAINING = "DRAINING"
    UNLOADING = "UNLOADING"
    FAILED = "FAILED"


TRANSITIONS = {
    ModelState.UNLOADED: frozenset({ModelState.LOADING, ModelState.FAILED}),
    ModelState.LOADING: frozenset({ModelState.READY, ModelState.FAILED}),
    ModelState.READY: frozenset({ModelState.BUSY, ModelState.DRAINING, ModelState.FAILED}),
    ModelState.BUSY: frozenset({ModelState.READY, ModelState.DRAINING, ModelState.FAILED}),
    ModelState.DRAINING: frozenset({ModelState.UNLOADING, ModelState.FAILED}),
    ModelState.UNLOADING: frozenset({ModelState.UNLOADED, ModelState.FAILED}),
    ModelState.FAILED: frozenset({ModelState.UNLOADING, ModelState.UNLOADED}),
}


@dataclass(frozen=True)
class OperationContext:
    model_key: str
    stage_id: str
    lease_owner: str
    lease_epoch: int
    operation_id: str


@dataclass(frozen=True)
class ModelLease(OperationContext):
    exclusive_group: str
    expires_at: float


@dataclass(frozen=True)
class LifecycleSnapshot:
    model_key: str
    state: ModelState
    possible_resident: bool
    operation_id: str | None
    reason: str


class ModelLifecycle:
    def __init__(self, model_key):
        self.model_key = model_key
        self._state = ModelState.FAILED
        self._context = None
        self._reason = "unreconciled_unknown"
        self._mutex = threading.RLock()

    @property
    def state(self):
        return self._state

    def renew_context(self, old, renewed):
        with self._mutex:
            if self._context != old or self._state == ModelState.UNLOADED:
                raise LifecycleError('Cannot renew this lifecycle operation')
            if any(getattr(old, n) != getattr(renewed, n) for n in OperationContext.__dataclass_fields__):
                raise LifecycleError('Renewal identity changed')
            self._context = renewed

    def bind_drain(self,context):
        with self._mutex:
            if self._state!=ModelState.FAILED or context.model_key!=self.model_key:
                raise LifecycleError('Existing residency can only be adopted for drain')
            self._context=context

    def recover_ready(self, context, observation):
        # Only ModelManager passes the adapter's fresh, bound observation.
        with self._mutex:
            if self._state not in {ModelState.FAILED, ModelState.READY}:
                raise LifecycleError('Recovery requires failed/known-ready lifecycle')
            if (observation.get('binding') != asdict(context)
                    or observation.get('healthy') is not True
                    or observation.get('config_verified') is not True
                    or observation.get('process_identity') is None):
                raise LifecycleError('Incomplete bound READY observation')
            self._state, self._context = ModelState.READY, context
            self._reason = ('observed_successor_operation_ready_recovery' if observation.get('recovery_kind')=='successor'
                            else 'observed_same_operation_ready_recovery')
            return self.snapshot()

    def snapshot(self):
        return LifecycleSnapshot(self.model_key, self._state, self._state != ModelState.UNLOADED,
                                 self._context.operation_id if self._context else None, self._reason)

    def transition(self, target, context, *, confirmation=None, reason=""):
        with self._mutex:
            target = ModelState(target)
            if target not in TRANSITIONS[self._state]:
                raise LifecycleError(f"Illegal transition {self._state.value}->{target.value}")
            if context.model_key != self.model_key or not context.operation_id:
                raise LifecycleError("Operation identity mismatch")
            if target == ModelState.UNLOADED:
                if not isinstance(confirmation, ReleaseConfirmation):
                    raise LifecycleError("Verified release required")
                proof = confirmation.evidence
                if any(getattr(proof, n) != getattr(context, n) for n in
                       ("model_key", "stage_id", "lease_owner", "lease_epoch", "operation_id")):
                    raise LifecycleError("Release confirmation mismatch")
            elif self._state not in {ModelState.UNLOADED, ModelState.FAILED} and self._context != context:
                raise LifecycleError("Stale lifecycle operation")
            self._state = target
            self._context = context
            self._reason = reason
            return self.snapshot()


class HostLock(Protocol):
    @property
    def held(self) -> bool: ...
    def try_acquire(self) -> bool: ...
    def release(self) -> None: ...


class FileHostLock:
    """Ubuntu flock; same canonical lock file must be used by every scheduler."""
    def __init__(self, path):
        self.path = Path(path).absolute()
        self._fd = None
        self._pid = None

    @property
    def held(self):
        return self._fd is not None and self._pid == os.getpid()

    def try_acquire(self):
        import fcntl
        if self._fd is not None and self._pid != os.getpid():
            raise LifecycleError("Inherited host lock cannot authorize another process")
        if self.held:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise LifecycleError("Invalid host lock file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return False
            self._fd = fd
            self._pid = os.getpid()
            return True
        except BaseException:
            os.close(fd)
            raise

    def release(self):
        if self._fd is not None:
            import fcntl
            if self._pid == os.getpid():
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None
            self._pid = None


class FakeLockState:
    def __init__(self):
        self.mutex = threading.Lock()
        self.owner = None


class FakeHostLock:
    """In-process test lock; use FileHostLock for process-level exclusion."""
    def __init__(self, state=None):
        self.state = state if state is not None else FakeLockState()
        self.token = uuid4().hex

    @property
    def held(self):
        return self.state.owner == self.token

    def try_acquire(self):
        with self.state.mutex:
            if self.state.owner is not None:
                return False
            self.state.owner = self.token
            return True

    def release(self):
        with self.state.mutex:
            if self.state.owner != self.token:
                raise LifecycleError("Lock ownership mismatch")
            self.state.owner = None


class LeaseManager:
    """Durable epoch and dirty marker under a caller-supplied host lock.

    Expiry fences submit; it NEVER proves release or transfers residency.
    close() releases the OS lock but preserves dirty state for crash recovery.
    """
    def __init__(self, host_lock, state_path, *, clock=time.monotonic):
        self.lock = host_lock
        self.path = Path(state_path)
        self.clock = clock
        self._active = None
        self._mutex = threading.RLock()

    def _read(self):
        if not self.path.exists():
            return {"version": 1, "epoch": 0, "active": None, "blocked": True}
        if self.path.is_symlink() or self.path.stat().st_size > 16384:
            raise LifecycleError("Invalid lease state")
        def pairs(items):
            value = {}
            for k, v in items:
                if k in value:
                    raise LifecycleError("Duplicate lease state key")
                value[k] = v
            return value
        data = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
        if (set(data) != {"version", "epoch", "active", "blocked"}
                or type(data["version"]) is not int or data["version"] != 1
                or type(data["epoch"]) is not int or data["epoch"] < 0
                or type(data["blocked"]) is not bool
                or (data["active"] is not None and type(data["active"]) is not dict)):
            raise LifecycleError("Corrupt lease state; fail closed")
        active = data["active"]
        if active is not None:
            names = {"model_key", "stage_id", "lease_owner", "lease_epoch", "operation_id",
                     "exclusive_group", "expires_at"}
            if (set(active) != names or data["blocked"] is not True
                    or type(active["lease_epoch"]) is not int
                    or active["lease_epoch"] != data["epoch"] or active["lease_epoch"] < 1
                    or active["exclusive_group"] != GROUP
                    or not all(type(active[n]) is str and active[n] for n in
                               ("model_key", "stage_id", "lease_owner", "operation_id"))
                    or type(active["expires_at"]) not in (int, float)
                    or not math.isfinite(active["expires_at"])):
                raise LifecycleError("Corrupt active lease; fail closed")
        return data

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise LifecycleError("Invalid lease state path")
        temp = self.path.with_name(self.path.name + "." + uuid4().hex + ".tmp")
        with temp.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, self.path)
        if os.name != "nt":
            fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def acquire(self, model_key, stage_id, lease_owner, *, ttl_seconds=300):
        with self._mutex:
            if self._active is not None or not self.lock.try_acquire():
                raise ResourceBusy("Exclusive group is busy")
            try:
                state = self._read()
                if state["active"] is not None or state["blocked"]:
                    raise NeedsReconcile("Residency unknown; reconcile before loading")
                if (not all(type(x) is str and x for x in (model_key, stage_id, lease_owner))
                        or type(ttl_seconds) not in (int, float)
                        or not math.isfinite(ttl_seconds) or ttl_seconds <= 0):
                    raise LifecycleError("Invalid lease request")
                lease = ModelLease(model_key, stage_id, lease_owner, state["epoch"] + 1,
                                   uuid4().hex, GROUP, self.clock() + ttl_seconds)
                self._write({"version": 1, "epoch": lease.lease_epoch,
                             "active": asdict(lease), "blocked": True})
                self._active = lease
                return lease
            except BaseException:
                self.lock.release()
                raise

    def validate(self, lease, *, cleanup=False):
        with self._mutex:
            if not isinstance(lease, ModelLease):
                raise LifecycleError("ModelLease required")
            if type(lease.lease_epoch) is not int or lease.lease_epoch < 1:
                raise LifecycleError("Invalid lease epoch")
            if self._active != lease or not self.lock.held:
                raise LifecycleError("Stale or foreign lease")
            state = self._read()
            if state["active"] != asdict(lease) or state["epoch"] != lease.lease_epoch:
                raise LifecycleError("Durable lease fence mismatch")
            if not cleanup and self.clock() >= lease.expires_at:
                raise LifecycleError("Lease expired; residency still blocked")

    def finish(self, lease, confirmation, *, keep_blocked=False):
        with self._mutex:
            self.validate(lease, cleanup=True)
            if not isinstance(confirmation, ReleaseConfirmation):
                raise LifecycleError("Release confirmation required")
            if any(getattr(confirmation.evidence, n) != getattr(lease, n) for n in
                   ("model_key", "stage_id", "lease_owner", "lease_epoch", "operation_id")):
                raise LifecycleError("Release binding mismatch")
            self._write({"version": 1, "epoch": lease.lease_epoch, "active": None, "blocked": keep_blocked})
            self._active = None
            self.lock.release()

    def acquire_for_drain(self,model_key,stage_id,lease_owner,*,ttl_seconds=300):
        """Initial residency adoption: cannot authorize load; keeps dirty state on finish."""
        with self._mutex:
            if self._active is not None or not self.lock.try_acquire():
                raise ResourceBusy('Exclusive group busy')
            try:
                state=self._read()
                if state['active'] is not None and state['active']['model_key']!=model_key:
                    raise NeedsReconcile('A different unresolved model must be drained first')
                if type(ttl_seconds) not in (int,float) or not math.isfinite(ttl_seconds) or ttl_seconds<=0:
                    raise LifecycleError('Invalid drain TTL')
                lease=ModelLease(model_key,stage_id,lease_owner,state['epoch']+1,uuid4().hex,GROUP,self.clock()+ttl_seconds)
                self._write({'version':1,'epoch':lease.lease_epoch,'active':asdict(lease),'blocked':True})
                self._active=lease
                return lease
            except BaseException:
                self.lock.release();raise

    def resume_existing(self, expected, verify, *, ttl_seconds=300, successor=None):
        """Reattach the SAME durable operation under the host lock; never clear residency.

        A fresh, adapter-owned identity/health observation is required while locked.
        Renewing expiry fences every pre-crash lease object, including old workers.
        """
        with self._mutex:
            if not isinstance(expected, ModelLease):
                raise LifecycleError('Expected persisted ModelLease required')
            if type(ttl_seconds) not in (int, float) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
                raise LifecycleError('Invalid recovery TTL')
            already_held = self.lock.held
            if already_held:
                if self._active != expected:
                    raise ResourceBusy('Another operation owns the lock')
            elif self._active is not None or not self.lock.try_acquire():
                raise ResourceBusy('Recovery host lock busy')
            try:
                state = self._read()
                if state['active'] != asdict(expected) or state['epoch'] != expected.lease_epoch:
                    raise LifecycleError('Recovery durable operation/epoch changed')
                if verify(expected) is not True:
                    raise NeedsReconcile('Live identity/health not verified; dirty marker retained')
                if successor is None:
                    resumed = replace(expected, expires_at=max(expected.expires_at + 0.001,
                                                              self.clock() + ttl_seconds))
                else:
                    stage_id,owner=successor
                    if not all(type(v) is str and v for v in (stage_id,owner)):
                        raise LifecycleError('Successor stage and owner required')
                    resumed=ModelLease(expected.model_key,stage_id,owner,state['epoch']+1,
                                       uuid4().hex,GROUP,self.clock()+ttl_seconds)
                # Exact-state CAS is performed under the canonical host lock.
                if self._read()!=state:
                    raise LifecycleError('Recovery state changed during observation')
                self._write({**state, 'epoch':resumed.lease_epoch,'active': asdict(resumed)})
                self._active = resumed
                return resumed
            except BaseException:
                if not already_held:
                    self.lock.release()
                raise

    def renew(self, lease, *, ttl_seconds=300):
        with self._mutex:
            self.validate(lease)
            if type(ttl_seconds) not in (int, float) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
                raise LifecycleError('Invalid renewal TTL')
            state = self._read()
            renewed = replace(lease, expires_at=max(lease.expires_at, self.clock() + ttl_seconds))
            self._write({**state, 'active': asdict(renewed)})
            self._active = renewed
            return renewed

    def reconcile(self, verify):
        with self._mutex:
            if self._active is not None or not self.lock.try_acquire():
                raise ResourceBusy("Active lease prevents reconciliation")
            try:
                state = self._read()
                try:
                    allowed = verify(state)
                except BaseException:
                    self._write({**state, "blocked": True})
                    raise
                if allowed is not True:
                    self._write({**state, "blocked": True})
                    return False
                self._write({**state, "active": None, "blocked": False})
                return True
            finally:
                self.lock.release()

    def close(self):
        with self._mutex:
            if self.lock.held:
                self.lock.release()
            self._active = None

