from app import deployment
"""Prototype Qwen/Z resident bundle under one global inference reservation.

The durable Qwen lease remains dirty while either service is resident. H3 must
drain the attached Z component before releasing Qwen and reconciling all models.
"""
from dataclasses import asdict
import json
from pathlib import Path
import threading
import time

from app.prototype.registry import atomic, sha
from app.managers.model_lifecycle import ModelLease, OperationContext
from app.services.lifecycle_adapters import QwenLifecycleAdapter, DiagnosticPermit, digest
from app.services.resource_monitor import MemorySnapshot
from live_backend import LiveBackend

Q, Z, H = 'qwen_coder_16k', 'zimage_turbo', 'h3_ref2va_int8'
PROFILE = {'version':'qwen-z-resident-1', 'evidence':'coexist_20261123_197f7e80',
           'max_input_tokens':2048, 'max_output_tokens':2048,
           'sizes':((768,1024),(1536,768),(1280,192)), 'max_images':2,
           'start_available_gib':40, 'floor_gib':12}


def validate_request(key, payload, input_tokens=None):
    if key == Q:
        if (type(input_tokens) is not int or not 0 < input_tokens <= PROFILE['max_input_tokens']
                or type(payload.get('max_tokens')) is not int
                or not 0 < payload['max_tokens'] <= PROFILE['max_output_tokens']):
            raise ValueError('RESIDENT_PAIR_CONTEXT_OUT_OF_PROFILE: input <=2048 and output <=2048 required')
    elif key == Z:
        images=payload.get('images')
        if type(images) is not list or not 1 <= len(images) <= PROFILE['max_images']:
            raise ValueError('RESIDENT_PAIR_IMAGE_BATCH_OUT_OF_PROFILE')
        for image in images:
            latent=[n['inputs'] for n in image['prompt'].values() if n['class_type']=='EmptySD3LatentImage']
            samplers=[n['inputs'] for n in image['prompt'].values() if n['class_type']=='KSampler']
            if (len(latent)!=1 or (latent[0].get('width'),latent[0].get('height')) not in PROFILE['sizes']
                    or latent[0].get('batch_size')!=1 or len(samplers)!=1
                    or samplers[0].get('steps')!=9 or samplers[0].get('cfg')!=1.0):
                raise ValueError('RESIDENT_PAIR_IMAGE_SETTINGS_OUT_OF_PROFILE')
    else:
        raise ValueError('RESIDENT_PAIR_MODEL_FORBIDDEN')


def validate_retention(record, qid, zid, targets):
    if (record.get('schema')!='prototype-resident-pair-1' or record.get('state')!='READY'
            or record.get('qwen_identity')!=qid or record.get('zimage_identity')!=zid
            or record.get('qwen_config')!=targets[Q].config_sha256
            or record.get('zimage_config')!=targets[Z].config_sha256
            or record.get('profile')!=PROFILE['version']):
        raise RuntimeError('RESIDENT_PAIR_IDENTITY_OR_CONFIG_MISMATCH')


class ResidentQAdapter(QwenLifecycleAdapter):
    def arm(self, context, payload, receipt):
        self.guard(context)
        if getattr(self,'armed',None) is not None or not receipt.is_file():
            raise RuntimeError('Resident request already armed or missing consumption receipt')
        frozen=json.loads(receipt.read_bytes())
        if frozen['payload_sha256']!=digest(payload) or frozen['operation_id']!=context.operation_id:
            raise RuntimeError('Resident request receipt mismatch')
        self.armed=(digest(payload),sha(receipt))
        self.target=self.backend.targets[Q]

    def submit(self, context, payload):
        self.guard(context,'submit')
        armed=getattr(self,'armed',None)
        self.armed=None
        if armed is None or armed[0]!=digest(payload):
            raise RuntimeError('Unfrozen resident Qwen request')
        return self.backend.infer(self.target,payload,lambda:self.guard(context),context=context)


class ResidentBackendMixin:
    resident_session=None
    def start(self,target,pulse):
        if target.model_key==Z and self.resident_session is not None:
            self.resident_session.guard()
            if not self.healthy(self.targets[Q]) or self.inflight(self.targets[Q])!=0:
                raise RuntimeError('Qwen must be idle before Z starts')
            return LiveBackend.start(self,target,pulse)
        return super().start(target,pulse)

    def loader_cache_allowed(self,index,loaders,cached):
        if self.resident_session is None:
            return super().loader_cache_allowed(index,loaders,cached)
        self.resident_session.guard()
        if not any(n in cached for n,_ in loaders):
            self.resident_session.components_verified=True
            return True
        return self.resident_session.components_verified


class ResidentPair:
    def __init__(self,manager,backend,run,job_id,*,shared=None,evidence_root=None):
        self.m,self.b,self.run,self.job_id=manager,backend,Path(run),job_id
        self.shared=Path(shared) if shared else deployment.lifecycle_dir()
        self.marker=self.shared/'resident-pair.json'
        self.evidence_root=Path(evidence_root or deployment.path('data')).resolve()
        self.qid=None;self.zid=None;self.components_verified=False
        self.q_baseline=None;self.closed=False;self.lock=threading.Lock();self.receipt=None
        self.opened=False

    def guard(self,memory=True):
        if self.closed or self.m._active is None:
            raise RuntimeError('Resident pair is not reserved')
        self.m.pulse(self.m._active)
        if memory:self.b.check_memory()

    def open(self, *, drain_only=False):
        self.drain_only=drain_only
        b,m=self.b,self.m
        if b.identify(b.targets[H]) is not None or not b.port_closed(8189):
            raise RuntimeError('H3 must be released before image residency')
        qid,zid=b.identify(b.targets[Q]),b.identify(b.targets[Z])
        saved=json.loads(self.marker.read_bytes()) if self.marker.exists() else {}
        if zid is not None:
            validate_retention(saved,qid,zid,b.targets)
            if not b.healthy(b.targets[Z]) or b.inflight(b.targets[Z])!=0:
                raise RuntimeError('Resident Z not idle or healthy')
            self.components_verified=saved.get('components_verified') is True
            if drain_only:
                # Explicit cleanup only: no cached-component claim and no inference.
                self.components_verified=False
                self.proof=[]
            else:
                for f in saved.get('component_proof',[]):
                    p=Path(f['path']).resolve()
                    original=Path(f.get('original_path',f['path'])).resolve()
                    if not original.is_relative_to(self.evidence_root) or (original.exists() and sha(original)!=f['sha256']):
                        raise RuntimeError('Resident component proof changed')
                    if not p.is_relative_to(self.evidence_root) or not p.is_file() or sha(p)!=f['sha256']:
                        raise RuntimeError('RESIDENT_PROOF_UNAVAILABLE: release resident Z through verified lifecycle cleanup before continuing')
                if self.components_verified and not saved.get('component_proof'):
                    raise RuntimeError('Missing resident component proof')
                self.proof=saved.get('component_proof',[])
            self.q_baseline=saved['q_only_available']
        else:
            self.proof=[]
        state=m.leases._read()
        if qid is not None:
            if not state.get('active') or state['active']['model_key']!=Q:
                raise RuntimeError('Qwen residency has no matching lease')
            result=m.recover_existing_ready(ModelLease(**state['active']),qid,
                successor=(self.job_id+'_pair','prototype-resident-pair'))
        else:
            if zid is not None:raise RuntimeError('Z resident without Qwen authority')
            if m.reconcile().status!='reconciled':raise RuntimeError('Unreleased model before Qwen start')
            stage=self.job_id+'_pair'
            result=m.acquire_model(Q,stage_id=stage,lease_owner='prototype-resident-pair',memory=b.resources(),
                diagnostic=DiagnosticPermit(b.targets[Q],stage,self.run/'residency-attempts'))
        if result.status!='ready':raise RuntimeError('Qwen resident acquisition: '+result.reason)
        self.qid=b.identify(b.targets[Q]);self.zid=zid
        if zid is None:self.q_baseline=b.resources().mem_available
        self.opened=True
        b.resident_session=self
        self.guard()
        atomic(self.run/'residency-open.json',{'lease':asdict(m.current_operation(m._active)),
            'qwen_identity':self.qid,'zimage_identity':self.zid,'profile':PROFILE})

    def submit(self,key,payload,label):
        if getattr(self,'drain_only',False):raise RuntimeError('Drain-only session cannot generate')
        if not self.lock.acquire(blocking=False):raise RuntimeError('Resident inference already busy')
        try:
            self.guard()
            b,m=self.b,self.m
            if b.identify(b.targets[Q])!=self.qid:
                raise RuntimeError('Resident Qwen identity changed')
            if b.inflight(b.targets[Q])!=0 or (self.zid and b.inflight(b.targets[Z])!=0):
                raise RuntimeError('External or concurrent model request')
            if key==Q:
                count=b.tokenize_prompt(payload)
                validate_request(Q,payload,count.input_tokens)
            else:
                validate_request(key,payload)
            target=b.freeze_workload(key,payload,'resident-'+label)
            b.preflight(target)
            m.adapters[key].target=target
            receipt=self.run/'residency-attempts'/(label+'-consumed.json')
            receipt.parent.mkdir(parents=True,exist_ok=True)
            lease=m.current_operation(m._active)
            with receipt.open('x') as stream:
                json.dump({'payload_sha256':digest(payload),'operation_id':lease.operation_id,
                    'lease_epoch':lease.lease_epoch,'model_key':key,'automatic_retries':0},stream)
                stream.flush();__import__('os').fsync(stream.fileno())
            if key==Q:
                m.adapters[Q].arm(lease,payload,receipt)
                value=m.submit(m.current_operation(m._active),payload)
            else:
                if self.zid is None:
                    if b.resources().mem_available < PROFILE['start_available_gib']*1024**3:
                        raise RuntimeError('RESIDENT_PAIR_START_REQUIRES_40_GIB_AVAILABLE')
                    m.adapters[Z].target=target
                    m.restore_idle_executor(Z,m.current_operation(m._active))
                    self.zid=b.identify(target)
                if b.identify(target)!=self.zid:raise RuntimeError('Z identity changed')
                value=b.infer(target,payload,lambda:self.guard(),context=m.current_operation(m._active))
                if not value.get('artifact_verified') or not value.get('components_verified'):
                    raise RuntimeError('Resident Z output not verified')
                current=[{'path':str(p.resolve()),'sha256':sha(p)} for p in b.out.glob('*-output.json')]
                if not current:raise RuntimeError('Missing real component output receipts')
                # Preserve the first uncached load evidence across later Jobs.
                combined={f['path']:f for f in self.proof}
                for f in current:
                    if f['path'] in combined and combined[f['path']]!=f:
                        raise RuntimeError('Resident component evidence overwritten')
                    combined[f['path']]=f
                self.proof=list(combined.values())
                self.components_verified=True
            self.guard()
            return value
        finally:
            self.lock.release()

    def release_z(self):
        self.guard(False)
        b=self.b;target=b.targets[Z]
        actual=b.identify(target)
        expected=self.zid or b.started_identities.get(Z)
        if actual is not None and (expected is None or actual!=expected):
            raise RuntimeError('Unowned Z process before release')
        if actual is None and b.port_closed(8188):return
        if b.healthy(target):b.drain(target,lambda:self.guard(False))
        b.stop(target,expected,lambda:self.guard(False))
        b.wait_process_exit(target,expected,lambda:self.guard(False))
        lease=self.m.current_operation(self.m._active)
        component=OperationContext(Z,lease.stage_id,lease.lease_owner,lease.lease_epoch,lease.operation_id)
        before=MemorySnapshot(self.q_baseline,b.clock(),0)
        evidence,receipt=b.release_evidence(target,component,expected,before,lambda:self.guard(False))
        self.m.monitor.verify_release(evidence,component)
        atomic(self.run/'resident-z-release.json',receipt)
        self.zid=None;self.components_verified=False;self.proof=[]

    def release_for_h3(self):
        return self.release_for_exclusive(H)

    def release_for_exclusive(self, target):
        if target not in (H, Z):
            raise ValueError('Unsupported exclusive model boundary')
        self.release_z()
        released=self.m.release_model(self.m.current_operation(self.m._active,cleanup=True))
        if released.status!='released':raise RuntimeError('Qwen release before exclusive model: '+released.reason)
        if self.m.reconcile().status!='reconciled':raise RuntimeError('Exclusive model blocked: release reconciliation failed')
        self.closed=True
        self.b.resident_session=None
        state = 'RELEASED_FOR_H3' if target == H else 'RELEASED_FOR_SERIAL_IMAGE'
        record={'schema':'prototype-resident-pair-1','state':state,'job_id':self.job_id}
        name = 'residency-h3-boundary.json' if target == H else 'residency-serial-image-boundary.json'
        atomic(self.marker,record);atomic(self.run/name,record)

    def close(self,success):
        if self.closed:return self.receipt
        if not self.opened:
            self.closed=True
            return None
        if not success:
            self.b.restoring=True
            self.release_z()
        self.guard(False)
        b,m=self.b,self.m
        if b.identify(b.targets[Q])!=self.qid or (self.zid is not None and b.identify(b.targets[Z])!=self.zid):
            raise RuntimeError('Resident identity changed before retention')
        if not b.healthy(b.targets[Q]) or b.inflight(b.targets[Q])!=0:
            raise RuntimeError('Qwen is not healthy idle; no retention claim')
        if m.get_model_status(Q).state.value!='READY':
            m.recover_existing_ready(m.current_operation(m._active),b.identify(b.targets[Q]))
        if self.zid is not None and (not b.healthy(b.targets[Z]) or b.inflight(b.targets[Z])!=0):
            raise RuntimeError('Z is not healthy idle; no retention claim')
        # Controller evidence outlives disposable workspace flows. Copy exact
        # bytes to content-addressed storage before publishing a resident marker.
        retained=[]
        for item in self.proof:
            source=Path(item['path']).resolve()
            if not source.is_relative_to(self.evidence_root) or sha(source)!=item['sha256']:
                raise RuntimeError('Resident proof changed before archival')
            import hashlib
            archive=self.evidence_root/'model-residency-proof'
            target=source if source.parent==archive.resolve() else archive/(item['sha256']+'-'+hashlib.sha256(str(source).encode()).hexdigest()[:16]+'.json')
            target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                if sha(target)!=item['sha256']:raise RuntimeError('Archived proof hash mismatch')
            else:
                import os
                with target.open('xb') as stream:
                    stream.write(source.read_bytes());stream.flush();os.fsync(stream.fileno())
                if sha(target)!=item['sha256']:raise RuntimeError('Proof archival verification failed')
            retained.append({'path':str(target),'sha256':item['sha256'],'original_path':item.get('original_path',str(source))})
        self.proof=retained
        record={'schema':'prototype-resident-pair-1','state':'READY' if self.zid else 'QWEN_ONLY',
            'profile':PROFILE['version'],'job_id':self.job_id,'lease':asdict(m.current_operation(m._active)),
            'qwen_identity':b.identify(b.targets[Q]),'zimage_identity':self.zid,
            'qwen_config':b.targets[Q].config_sha256,'zimage_config':b.targets[Z].config_sha256,
            'q_only_available':self.q_baseline,'components_verified':self.components_verified,
            'component_proof':self.proof}
        atomic(self.marker,record);atomic(self.run/'residency-retained.json',record)
        m.preserve_running(m.current_operation(m._active))
        self.closed=True;self.receipt=record;b.resident_session=None
        return record
