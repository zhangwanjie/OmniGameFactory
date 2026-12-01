"""Lease-fenced real lifecycle adapters. Transports are explicit host dependencies.

Comfy READY denotes an empty, healthy executor; weight residency is proved only by
the single frozen workflow's execution receipt, never by an open port.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import re
from pathlib import Path
import time

from app.services.model_adapters import TraceRecorder
from app.services.model_registry import FLOOR
from app.services.resource_monitor import ReleaseEvidence, MemorySnapshot


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class LifecycleTarget:
    model_key: str
    kind: str
    identifier: str
    port: int
    config_sha256: str
    workload_sha256: str

    def __post_init__(self):
        expected={'qwen_coder_16k':('docker',8001),'zimage_turbo':('systemd_user',8188),'h3_ref2va_int8':('systemd_user',8189)}
        if expected.get(self.model_key)!=(self.kind,self.port):
            raise ValueError('Unregistered lifecycle target')
        if not self.identifier or len(self.config_sha256)!=64 or len(self.workload_sha256)!=64:
            raise ValueError('Frozen target hashes required')


class DiagnosticPermit:
    """A single host-authorized experiment attempt, not a verified memory profile."""
    def __init__(self, target, stage_id, directory):
        if not re.fullmatch('[A-Za-z0-9_-]{1,100}',stage_id):raise ValueError('Unsafe diagnostic stage id')
        self.target,self.stage_id,self.directory=target,stage_id,Path(directory)

    def admit(self, key, stage_id, snapshot, monitor):
        if key!=self.target.model_key or stage_id!=self.stage_id:
            raise ValueError('Diagnostic permit target mismatch')
        check=monitor.sample(snapshot)
        if not check.allowed:
            return check
        self.directory.mkdir(parents=True,exist_ok=True)
        # Consume before launch. Restart never provides another implicit attempt.
        with (self.directory/(self.stage_id+'.json')).open('x',encoding='utf-8') as stream:
            json.dump({'target':asdict(self.target),'stage_id':stage_id,'purpose':'single_diagnostic_attempt',
                       'profile_validation':'unverified'},stream,sort_keys=True)
        return check


class LifecycleAdapter:
    def __init__(self,target,backend,*,clock=time.monotonic,trace=None):
        self.target,self.backend,self.model_key=target,backend,target.model_key
        self.clock,self.trace=clock,trace or TraceRecorder()
        self.pulse=None
        self.before=None
        self.process_identity=None
        self.loaded_receipt=None
        self.release_receipts=[]
        self.accepting=False
        self.loaded_state=None
        self.load_started=False
        self.ready_observed=False
        self.submission_started=False
        self._resident_job_budget=None

    def record(self,event,context,**details):
        return self.trace.record(event,context,evidence_level=getattr(self.backend,'evidence_level','unverified_transport'),**details)

    def guard(self,context,action='control'):
        if self.pulse is None:
            raise RuntimeError('Adapter is not bound to ModelManager authority')
        return self.pulse(context,action)

    def preflight(self,context):
        self.guard(context)
        result=self.backend.preflight(self.target)
        if result.get('config_sha256')!=self.target.config_sha256:
            raise RuntimeError('Target configuration identity mismatch')
        if result.get('ambiguous') or result.get('permission') is not True:
            raise RuntimeError('Ambiguous or unauthorized lifecycle target')
        return result

    def inspect(self,context):
        return self.backend.inspect_release(self.target,context)

    def load(self,context):
        self.guard(context,'load')
        self.preflight(context)
        self._resident_job_budget=None
        self.before=self.backend.resources()
        self.loaded_receipt=None
        self.loaded_state=None
        self.process_identity=None
        self.load_started=False
        self.ready_observed=False
        self.submission_started=False
        self.load_started=True
        self.backend.start(self.target,lambda:self.guard(context))
        self.process_identity=self.backend.identify(self.target)
        self.backend.wait_ready(self.target,lambda:self.guard(context))
        self.process_identity=self.backend.identify(self.target)
        if not self.process_identity:
            raise RuntimeError('Started service identity not verified')
        self.record('service_ready',context,identity=self.process_identity,
                    weight_residency='unverified_until_workflow')
        self.ready_observed=True
        self.accepting=True
        return True

    def ready(self,context):
        self.guard(context)
        return self.backend.healthy(self.target) is True

    def submit(self,context,payload):
        self.guard(context,'submit')
        if self._resident_job_budget is not None:
            # Opt-in C2.6 permission does not reopen the diagnostic gate.
            self._resident_job_budget.consume(context,payload)
        elif not self.accepting or digest(payload)!=self.target.workload_sha256:
            raise RuntimeError('Unfrozen or non-admitted diagnostic workload')
        self.accepting=False  # one submission per acquisition; consume before request
        self.submission_started=True
        self.loaded_receipt=self.backend.infer(self.target,payload,lambda:self.guard(context),context=context)
        if not self.loaded_receipt.get('artifact_verified') or not self.loaded_receipt.get('components_verified'):
            raise RuntimeError('Real inference/artifact/component evidence incomplete')
        self.record('real_inference_verified',context,receipt=self.loaded_receipt)
        self.loaded_state=True
        return self.loaded_receipt

    def authorize_resident_job(self, context, budget):
        from app.services.resident_workload import JobWorkloadBudget
        self.guard(context)
        if self.model_key!='qwen_coder_16k' or not isinstance(budget,JobWorkloadBudget):
            raise RuntimeError('Only explicit C2.6 Qwen Job budgets are accepted')
        budget.check(context)
        if self._resident_job_budget is not None:
            old=self._resident_job_budget.record()
            if old['lease']['operation_id']==context.operation_id:
                raise RuntimeError('Operation already has a Job budget')
        self._resident_job_budget=budget
        self.accepting=False
        self.record('resident_job_authorized',context,budget=budget.record())

    def prepare_loading_cleanup(self, context):
        """No READY metrics dependency for an identified, never-ready startup."""
        self.accepting=False
        self.preflight(context)
        if not self.load_started or self.submission_started or self.ready_observed:
            return self.drain(context)
        if hasattr(self.backend, 'prepare_loading_cleanup'):
            observation=self.backend.prepare_loading_cleanup(self.target,self.process_identity,
                                                             lambda:self.guard(context))
            self.process_identity=observation['process_identity']
            self.record('loading_cleanup_observed',context,observation=observation)
            if observation['requires_ready_drain']:
                return self.drain(context)
            if self.before is None:self.before=self.backend.resources()
            return True
        # Offline transports have explicit healthy/running flags; never fake HTTP.
        if self.backend.healthy(self.target):return self.drain(context)
        self.process_identity=self.process_identity or self.backend.identify(self.target)
        return True

    def observe_existing_ready(self, context, expected_identity):
        self.backend.preflight(self.target)
        value=self.backend.observe_existing_ready(self.target,expected_identity)
        if (value.get('healthy') is not True or value.get('config_verified') is not True
                or value.get('config_sha256') != self.target.config_sha256):
            raise RuntimeError('Recovery service identity/config/health not verified')
        self.process_identity=value['process_identity']
        self.record('recovery_readonly_observation',context,observation=value)
        return value

    def drain(self,context):
        self.accepting=False
        self.preflight(context)
        if self.process_identity is None:
            self.process_identity=self.backend.identify(self.target)
        if self.before is None:
            self.before=self.backend.resources()
        return self.backend.drain(self.target,lambda:self.guard(context)) is True

    def unload(self,context):
        self.guard(context,'stop')
        self.backend.stop(self.target,self.process_identity,lambda:self.guard(context))
        exited=self.backend.wait_process_exit(self.target,self.process_identity,lambda:self.guard(context)) is True
        if exited:self.loaded_state=False
        return exited

    def verify_release(self,context):
        self.guard(context)
        evidence,receipt=self.backend.release_evidence(self.target,context,self.process_identity,self.before,
                                                     lambda:self.guard(context))
        self.release_receipts.append(receipt)
        self.record('release_observation',context,receipt=receipt)
        return evidence

    def verify_loaded(self):
        return self.loaded_state is True

    def collect_evidence(self):
        return {'target':asdict(self.target),'loaded_receipt':self.loaded_receipt,'currently_loaded':self.loaded_state,
                'release_receipts':self.release_receipts,'trace':self.trace.rows}

    def confirm_release(self,confirmation):
        receipt={'verification_result':'verified_by_ResourceMonitor','evidence':asdict(confirmation.evidence),
                 'evidence_level':getattr(self.backend,'evidence_level','unknown')}
        if self.release_receipts:self.release_receipts[-1]['verification_result']='verified_by_ResourceMonitor'
        if hasattr(self.backend,'write'):
            self.backend.write('release-confirmed-'+self.model_key+'-'+confirmation.evidence.operation_id+'.json',receipt)


class QwenLifecycleAdapter(LifecycleAdapter):
    def __init__(self,target,backend,**kwargs):
        if target.model_key!='qwen_coder_16k':raise ValueError('Wrong Qwen target')
        super().__init__(target,backend,**kwargs)


class ZImageLifecycleAdapter(LifecycleAdapter):
    def __init__(self,target,backend,**kwargs):
        if target.model_key!='zimage_turbo':raise ValueError('Wrong Z-Image target')
        super().__init__(target,backend,**kwargs)


class H3LifecycleAdapter(LifecycleAdapter):
    def __init__(self,target,backend,**kwargs):
        if target.model_key!='h3_ref2va_int8':raise ValueError('Wrong H3 bundle target')
        super().__init__(target,backend,**kwargs)
