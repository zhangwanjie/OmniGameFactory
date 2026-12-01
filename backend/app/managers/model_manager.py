"""Offline facade; deliberately NOT wired to JobManager, Agents, LLMService or APIs."""
from dataclasses import dataclass
import math
import threading
import time
from uuid import uuid4

from app.managers.model_lifecycle import (
    LifecycleError, ModelLifecycle, ModelState, OperationContext, ResourceBusy,
    NeedsReconcile,
)
from app.services.model_registry import ModelRegistry
from app.services.resource_monitor import ResourceMonitor


@dataclass(frozen=True)
class OperationResult:
    status: str
    reason: str
    operation_id: str
    lease: object | None = None


class ModelManager:
    def __init__(self, registry, leases, monitor, adapters, *, clock=time.monotonic,
                 load_timeout=600, drain_timeout=60, unload_timeout=120):
        if not isinstance(registry, ModelRegistry) or not isinstance(monitor, ResourceMonitor):
            raise TypeError("Host registry and pure resource monitor required")
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
               for v in (load_timeout, drain_timeout, unload_timeout)):
            raise ValueError("Invalid operation timeout")
        self.registry = registry
        self.leases = leases
        self.monitor = monitor
        self.adapters = dict(adapters)
        self.clock = clock
        self.load_timeout = load_timeout
        self.drain_timeout = drain_timeout
        self.unload_timeout = unload_timeout
        self._models = {k: ModelLifecycle(k) for k in registry.models}
        self._reconciled = False
        self._active = None
        self._mutex = threading.RLock()
        self.control_hook = None
        self.operation_started_hook = None
        self._operation_outcomes = {}
        self._pulse_at = {}
        self._fenced = set()
        self._bootstrap = set()
        self._release_confirmations = {}
        self._resident_receipts = {}
        for k, adapter in self.adapters.items():
            if k != adapter.model_key:
                raise ValueError("Host adapter binding mismatch")
            from app.services.lifecycle_adapters import LifecycleAdapter
            if isinstance(adapter,LifecycleAdapter):adapter.pulse=self.pulse

    def current_operation(self,context,*,cleanup=False):
        lease=self._active
        if lease is None or any(getattr(lease,n)!=getattr(context,n) for n in
                ('model_key','stage_id','lease_owner','lease_epoch','operation_id')):
            raise LifecycleError('Foreign operation')
        self.leases.validate(lease,cleanup=cleanup)
        if lease.operation_id in self._fenced:raise LifecycleError('Operation fenced')
        return lease

    def pulse(self,context,action='control'):
        with self._mutex:
            lease=self.current_operation(context)
            required={'submit':ModelState.BUSY,'load':ModelState.LOADING,'stop':ModelState.UNLOADING}
            if action in required and self._models[lease.model_key].state!=required[action]:
                raise LifecycleError('Adapter called outside manager lifecycle')
            try:
                renew=self.clock()-self._pulse_at.get(lease.operation_id,float('-inf'))>=60
                if renew:
                    lease=self.renew_model(lease)
                    self._pulse_at[lease.operation_id]=self.clock()
                if self.control_hook is not None:self.control_hook(lease,renew)
                return lease
            except Exception:
                self._fenced.add(lease.operation_id)
                raise

    def adopt_for_drain(self,model_key,*,stage_id,lease_owner):
        with self._mutex:
            if self._active is not None:raise ResourceBusy('Active operation')
            self.registry.get(model_key)
            lease=self.leases.acquire_for_drain(model_key,stage_id,lease_owner)
            self._active=lease;self._bootstrap.add(lease.operation_id)
            self._models[model_key].bind_drain(lease)
            self.adapters[model_key].preflight(lease)
            return OperationResult('drain_only','initial_residency_adoption',lease.operation_id,self._active)

    def register_model(self, spec, adapter):
        with self._mutex:
            if self._active is not None:
                raise ResourceBusy("Cannot register during an active lease")
            if spec.model_key != adapter.model_key:
                raise ValueError("Host adapter binding mismatch")
            self.registry.register(spec)
            self.adapters[spec.model_key] = adapter
            self._models[spec.model_key] = ModelLifecycle(spec.model_key)
            self._reconciled = False

    def get_model_status(self, model_key):
        if model_key not in self._models:
            raise ValueError("Model disabled/unconfigured: " + model_key)
        return self._models[model_key].snapshot()

    def inspect_model(self, model_key):
        with self._mutex:
            if model_key not in self.adapters:
                raise ValueError("Adapter unconfigured")
            context = self._active if self._active and self._active.model_key == model_key else OperationContext(
                model_key, "__inspect__", "inspector", 0, uuid4().hex)
            return {"status": self.get_model_status(model_key),
                    "evidence": self.adapters[model_key].inspect(context)}

    def reconcile(self):
        with self._mutex:
            operation_id = uuid4().hex
            self._reconciled = False
            def verify(state):
                prior = state["active"]
                if prior is not None and prior.get("model_key") not in self.registry.models:
                    return False
                passed = True
                for key in self.registry.models:
                    context = OperationContext(key, "__reconcile__", "reconciler",
                                               state["epoch"], operation_id)
                    try:
                        evidence = self.adapters[key].inspect(context)
                        proof = self.monitor.verify_release(evidence, context)
                        if self._models[key].state != ModelState.UNLOADED:
                            self._models[key].transition(ModelState.UNLOADED, context, confirmation=proof,
                                                         reason="observed_release")
                        self.adapters[key].record("reconcile_verified", context)
                    except Exception:
                        passed = False
                return passed
            try:
                passed = self.leases.reconcile(verify)
                self._reconciled = passed
                return OperationResult("reconciled" if passed else "blocked",
                                       "all_registered_models_released" if passed else "residency_unknown",
                                       operation_id)
            except ResourceBusy as error:
                return OperationResult("waiting", str(error), operation_id)
            except (ValueError, OSError, LifecycleError) as error:
                self._reconciled = False
                return OperationResult("blocked", str(error), operation_id)

    def _failed(self, lease, reason):
        life = self._models[lease.model_key]
        if life.state != ModelState.FAILED:
            life.transition(ModelState.FAILED, lease, reason=reason)
        self.adapters[lease.model_key].record("failed", lease, reason=reason)

    def acquire_model(self, model_key, *, stage_id, lease_owner, memory, ttl_seconds=300, diagnostic=None):
        with self._mutex:
            rejected_id = uuid4().hex
            try:
                spec = self.registry.get(model_key)
                adapter = self.adapters[model_key]
            except (KeyError, ValueError) as error:
                return OperationResult("unavailable", str(error), rejected_id)
            if not self._reconciled:
                return OperationResult("needs_reconcile", "unknown_initial_residency", rejected_id)
            if diagnostic is not None:
                from app.services.lifecycle_adapters import DiagnosticPermit
                if not isinstance(diagnostic,DiagnosticPermit):raise TypeError('Host diagnostic permit required')
                adapter_target=getattr(adapter,'target',None)
                if adapter_target!=diagnostic.target:raise LifecycleError('Diagnostic adapter binding mismatch')
                check=diagnostic.admit(model_key,stage_id,memory,self.monitor)
            else:
                check = self.monitor.admit(spec.memory_profile, memory)
            if not check.allowed:
                return OperationResult("protection" if check.protection else "blocked", check.reason, rejected_id)
            if self._models[model_key].state != ModelState.UNLOADED:
                return OperationResult("waiting", "model_not_unloaded", rejected_id)
            try:
                lease = self.leases.acquire(model_key, stage_id, lease_owner, ttl_seconds=ttl_seconds)
            except (ResourceBusy, NeedsReconcile) as error:
                return OperationResult("waiting", str(error), rejected_id)
            except (ValueError, OSError, LifecycleError) as error:
                return OperationResult("blocked", str(error), rejected_id)
            self._active = lease
            adapter.record("acquire", lease)
            try:
                # Recheck inside the global lock: stale samples cannot authorize loading.
                check = self.monitor.sample(memory) if diagnostic is not None else self.monitor.admit(spec.memory_profile, memory)
                if not check.allowed:
                    raise LifecycleError(check.reason)
                self._models[model_key].transition(ModelState.LOADING, lease)
                if self.operation_started_hook is not None:
                    self.operation_started_hook(lease)  # persist CAS before any external start
                started = self.clock()
                if adapter.load(lease) is not True or self.clock() - started > self.load_timeout:
                    raise LifecycleError("model_load_failed_or_timed_out")
                lease=self.current_operation(lease)
                self.leases.validate(lease)
                if adapter.ready(lease) is not True or self.clock() - started > self.load_timeout:
                    raise LifecycleError("model_not_ready_or_timed_out")
                lease=self.current_operation(lease)
                self._models[model_key].transition(ModelState.READY, lease)
                self._operation_outcomes[lease.operation_id]='READY'
                return OperationResult("ready", "adapter_ready", lease.operation_id, lease)
            except Exception as error:
                lease=self._active or lease
                self._failed(lease, str(error))
                cleaned = self._release(lease, loading_failure=True)
                self._operation_outcomes[lease.operation_id] = (
                    'FAILED_CLEANED' if cleaned.status == 'released' else 'OUTCOME_UNKNOWN')
                return OperationResult("failed", str(error) + "; cleanup=" + cleaned.status,
                                       lease.operation_id, None if cleaned.status == "released" else lease)

    def submit(self, lease, payload):
        with self._mutex:
            self.leases.validate(lease)
            if self._active != lease or self._models[lease.model_key].state != ModelState.READY:
                raise LifecycleError("Model is not ready for this lease")
            self._models[lease.model_key].transition(ModelState.BUSY, lease)
        # Do not hold the manager mutex over a potentially long adapter call:
        # a heartbeat must be able to renew BUSY's exact operation concurrently.
        try:
            result = self.adapters[lease.model_key].submit(lease, payload)
            with self._mutex:
                current = self._active
                if current is None or any(getattr(current, n) != getattr(lease, n)
                        for n in ('model_key','stage_id','lease_owner','lease_epoch','operation_id')):
                    raise LifecycleError('Operation changed during submit')
                self.leases.validate(current)
                self._models[lease.model_key].transition(ModelState.READY, current)
                return result
        except Exception as error:
            with self._mutex:
                self._failed(self._active or lease, str(error))
            raise

    def renew_model(self, lease, *, ttl_seconds=300):
        with self._mutex:
            if self._active != lease or self._models[lease.model_key].state==ModelState.UNLOADED:
                raise LifecycleError('Foreign or non-renewable model lease')
            renewed = self.leases.renew(lease, ttl_seconds=ttl_seconds)
            self._models[lease.model_key].renew_context(lease, renewed)
            self._active = renewed
            self.adapters[lease.model_key].record('lease.renewed', renewed, expires_at=renewed.expires_at)
            return renewed

    def read_observation(self, observation):
        """Information for callers, never a state transition or release proof."""
        from app.services.model_observer import ModelObserver
        self.registry.get(observation['model_key'])
        return ModelObserver.control_view(observation)

    def _release(self, lease, *, cancelled=False, loading_failure=False):
        try:
            self.leases.validate(lease, cleanup=True)
            if self._active != lease:
                raise LifecycleError("Foreign manager lease")
            life = self._models[lease.model_key]
            adapter = self.adapters[lease.model_key]
            if life.state != ModelState.FAILED:
                life.transition(ModelState.DRAINING, lease, reason="cancelled" if cancelled else "release")
            started = self.clock()
            drain = (adapter.prepare_loading_cleanup if loading_failure
                     and hasattr(adapter,'prepare_loading_cleanup') else adapter.drain)
            if drain(lease) is not True or self.clock() - started > self.drain_timeout:
                raise LifecycleError("drain_failed_or_timed_out")
            lease=self.current_operation(lease,cleanup=True)
            life.transition(ModelState.UNLOADING, lease)
            started = self.clock()
            if adapter.unload(lease) is not True or self.clock() - started > self.unload_timeout:
                raise LifecycleError("unload_failed_or_timed_out")
            lease=self.current_operation(lease,cleanup=True)
            proof = self.monitor.verify_release(adapter.verify_release(lease), lease)
            lease=self.current_operation(lease,cleanup=True)
            life.transition(ModelState.UNLOADED, lease, confirmation=proof, reason="release_verified")
            adapter.record("release_verified", lease)
            if hasattr(adapter,'confirm_release'):adapter.confirm_release(proof)
            self.leases.finish(lease, proof,keep_blocked=lease.operation_id in self._bootstrap)
            self._release_confirmations[lease.operation_id]=proof
            self._bootstrap.discard(lease.operation_id)
            self._active = None
            self._operation_outcomes[lease.operation_id]='UNLOADED'
            return OperationResult("released", "cancelled" if cancelled else "release_verified", lease.operation_id)
        except (ValueError, OSError, LifecycleError, RuntimeError) as error:
            lease=self._active or lease
            if self._active == lease:
                self._failed(lease, str(error))
            return OperationResult("blocked", str(error), lease.operation_id)

    def release_model(self, lease, *, cancelled=False):
        with self._mutex:
            return self._release(lease, cancelled=cancelled)

    def close(self):
        """Simulate/control scheduler exit: keep durable dirty marker, never claim unload."""
        with self._mutex:
            if self._active is not None:
                self._failed(self._active, "scheduler_closed_residency_unknown")
            self.leases.close()
            self._active = None
            self._reconciled = False

    def release_confirmation(self,operation_id):
        return self._release_confirmations[operation_id]

    def recover_existing_ready(self, expected, expected_identity, *, successor=None):
        """Resolve dirty state by observing the same service, not by erasing a lease.

        This never loads or submits a model. The original operation/epoch remain.
        """
        from dataclasses import asdict
        with self._mutex:
            self.registry.get(expected.model_key)
            if self._active is not None and self._active != expected:
                raise LifecycleError('Different active operation prevents recovery')
            adapter=self.adapters[expected.model_key]
            observation={}
            def verify(context):
                observation.update(adapter.observe_existing_ready(context,expected_identity))
                if successor is not None:
                    if observation.get('process_identity') != expected_identity:
                        raise LifecycleError('Successor process identity changed')
                    inflight = (adapter.backend.inflight(adapter.target) if hasattr(adapter, 'backend')
                                else observation.get('inflight_requests'))
                    if type(inflight) is not int or inflight != 0:
                        raise LifecycleError('Successor service not idle')
                return True
            resumed=self.leases.resume_existing(expected,verify,successor=successor)
            self._active=resumed
            observation['binding']=asdict(resumed)
            observation['recovery_kind']='successor' if successor is not None else 'resume'
            self._models[expected.model_key].recover_ready(resumed,observation)
            if successor is not None and self.operation_started_hook is not None:
                self.operation_started_hook(resumed)
            adapter.accepting=False  # recovery does NOT grant another generation budget
            adapter.ready_observed=True
            self._fenced.discard(resumed.operation_id)
            self._operation_outcomes[resumed.operation_id]='READY'
            adapter.record('successor_operation_ready_recovered' if successor is not None else 'same_operation_ready_recovered',resumed,observation=observation,
                           inference_calls=0, residency_released=False,prior_operation=asdict(expected),
                           successor_operation=successor is not None)
            return OperationResult('ready','observed_existing_service_recovered',resumed.operation_id,resumed)

    def operation_outcome(self,operation_id):
        return self._operation_outcomes.get(operation_id,'OUTCOME_UNKNOWN')

    def preserve_running(self,lease):
        """Detach controller without changing known READY into a fictitious failure."""
        with self._mutex:
            lease=self.current_operation(lease)
            if self._models[lease.model_key].state!=ModelState.READY:
                raise LifecycleError('Only observed READY service can be preserved')
            self.adapters[lease.model_key].record('ready_residency_preserved_dirty',lease,
                outcome='READY', released=False)
            self.leases.close()
            self._active=None
            self._reconciled=False

    def restore_idle_executor(self,model_key,lease):
        """Restore only the original empty Z-Image server, never another model task."""
        with self._mutex:
            self.current_operation(lease)
            if model_key!='zimage_turbo' or lease.model_key!='qwen_coder_16k' or self._models[lease.model_key].state!=ModelState.READY:
                raise LifecycleError('Only post-validation idle Z-Image restoration is allowed')
            adapter=self.adapters[model_key]
            adapter.backend.preflight(adapter.target)
            existing=adapter.backend.identify(adapter.target)
            if existing is None:
                adapter.backend.start(adapter.target,lambda:self.pulse(lease))
                adapter.backend.wait_ready(adapter.target,lambda:self.pulse(lease))
            elif adapter.backend.healthy(adapter.target) is not True:
                raise LifecycleError('Existing idle executor is not healthy; no duplicate start')
            if adapter.backend.inflight(adapter.target)!=0:raise LifecycleError('Restored executor has queued work')
            adapter.record('idle_service_restored_no_workflow',lease,target_model_key=model_key)
            return {'service_healthy':True,'model_loaded':None,'inference_calls':0}

    def handoff_running(self,lease):
        """Keep a dirty durable residency marker; do NOT claim model release."""
        with self._mutex:
            lease=self.current_operation(lease)
            if self._models[lease.model_key].state!=ModelState.READY:
                raise LifecycleError('Only a validated idle service may be handed back')
            self.adapters[lease.model_key].record('known_running_handoff_not_release',lease)
            self.leases.close()
            self._active=None;self._reconciled=False

    def _observe_retention(self, lease, expected_identity):
        """Fresh adapter observation; READY alone is not proof of a live process."""
        self.current_operation(lease)
        if self._models[lease.model_key].state != ModelState.READY:
            raise LifecycleError('Only idle READY can be retained')
        adapter = self.adapters[lease.model_key]
        observation = dict(adapter.observe_existing_ready(lease, expected_identity))
        if (not expected_identity or observation.get('process_identity') != expected_identity
                or observation.get('healthy') is not True or observation.get('config_verified') is not True):
            raise LifecycleError('Resident identity/config/health changed')
        if hasattr(adapter, 'backend'):
            inflight = adapter.backend.inflight(adapter.target)
        else:
            inflight = observation.get('inflight_requests')
        if type(inflight) is not int or inflight != 0:
            raise LifecycleError('Resident service still busy or unknown')
        observation['inflight_requests'] = inflight
        # Observation must not outlive or replace its operation's authority.
        self.current_operation(lease)
        return observation

    def retain_ready(self, lease, *, job_id, execution_id, expected_identity,
                     service_endpoint, reason):
        """Issue a bound host receipt. No unload, release evidence or unlock here."""
        from datetime import datetime, timezone
        from types import SimpleNamespace
        import json
        from app.services.resident_handoff import ResidentHandoff, validate_record
        with self._mutex:
            observation = self._observe_retention(lease, expected_identity)
            adapter = self.adapters[lease.model_key]
            if hasattr(adapter, 'target') and service_endpoint != 'http://127.0.0.1:' + str(adapter.target.port):
                raise LifecycleError('Resident endpoint differs from registered target')
            receipt_id = uuid4().hex
            record = dict(version=1, state='RETAINED', receipt_id=receipt_id,
                model_key=lease.model_key, operation_id=lease.operation_id, lease_epoch=lease.lease_epoch,
                lease_owner=lease.lease_owner, owner_job_id=job_id, owner_stage_id=lease.stage_id,
                execution_id=execution_id, process_identity=observation['process_identity'],
                process_start_ticks=observation['process_identity'].get('start_ticks'),
                service_endpoint=service_endpoint, health_snapshot=observation, model_state='READY',
                retained_at=datetime.now(timezone.utc).isoformat(), retention_reason=reason)
            validate_record(record, SimpleNamespace(model_key=lease.model_key, job_id=job_id,
                stage_id=lease.stage_id, model_operation_id=lease.operation_id,
                lease_epoch=lease.lease_epoch, execution_id=execution_id, claim_owner=lease.lease_owner))
            receipt = ResidentHandoff(receipt_id, lease,
                json.dumps(record, sort_keys=True, separators=(',', ':'), allow_nan=False))
            self._resident_receipts[receipt_id] = receipt
            adapter.record('resident_handoff_prepared', lease, disposition=record)
            return receipt

    def validate_retention(self, receipt):
        from app.services.resident_handoff import ResidentHandoff
        with self._mutex:
            if (not isinstance(receipt, ResidentHandoff)
                    or self._resident_receipts.get(receipt.receipt_id) != receipt):
                raise LifecycleError('Unissued or changed retention receipt')
            self._observe_retention(receipt.lease, receipt.record()['process_identity'])
            return receipt.record()

    def detach_retained(self, receipt):
        """After durable Stage commit, release controller lock, keep blocked residency."""
        with self._mutex:
            self.validate_retention(receipt)
            self.handoff_running(receipt.lease)
            self._resident_receipts.pop(receipt.receipt_id, None)

    def takeover_retained(self, record, expected_lease, *, stage_id, lease_owner):
        """New Job uses the existing successor CAS, never reloads or grants a retry."""
        from types import SimpleNamespace
        from app.services.resident_handoff import validate_record
        validate_record(record, SimpleNamespace(model_key=expected_lease.model_key,
            job_id=record.get('owner_job_id'), stage_id=expected_lease.stage_id,
            model_operation_id=expected_lease.operation_id, lease_epoch=expected_lease.lease_epoch,
            execution_id=record.get('execution_id'), claim_owner=expected_lease.lease_owner))
        if stage_id == expected_lease.stage_id or record['lease_owner'] != expected_lease.lease_owner:
            raise LifecycleError('A different successor Stage and exact old owner are required')
        return self.recover_existing_ready(expected_lease, record['process_identity'],
                                           successor=(stage_id, lease_owner))

    def authorize_resident_workload(self, lease, budget):
        """No permission from READY alone; require a new successor operation."""
        from app.services.resident_workload import JobWorkloadBudget
        with self._mutex:
            lease=self.current_operation(lease)
            if not isinstance(budget,JobWorkloadBudget):
                raise LifecycleError('Explicit host C2.6 Job budget required')
            if self.get_model_status(lease.model_key).reason!='observed_successor_operation_ready_recovery':
                raise LifecycleError('Job must first complete successor CAS')
            data=budget.check(lease)
            self._observe_retention(lease,data['process_identity'])
            self.adapters[lease.model_key].authorize_resident_job(lease,budget)

