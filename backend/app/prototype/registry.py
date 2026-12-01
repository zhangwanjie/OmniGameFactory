import copy
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

SLOTS = ('playerRun', 'enemyBasic', 'background', 'ground', 'projectile')
BASELINE_SHA = 'cf035bd553b5e14aa4010933e645a9ab485050bf718799af58d3ff992ffeb7c7'  # Published template defaults, not user approval


def canonical(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(x):
    return hashlib.sha256(canonical(x)).hexdigest()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.' + path.name + '.' + uuid4().hex + '.tmp')
    try:
        with temp.open('xb') as f:
            f.write(canonical(value)); f.flush(); os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists(): temp.unlink()


class PrototypeRegistry:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / 'manifests/prototype.json'

    @contextmanager
    def lock(self):
        p = self.root / 'manifests/registry.lock'
        p.parent.mkdir(parents=True, exist_ok=True)
        # Never steal a possibly live lock. A crash requires explicit inspection.
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, str(os.getpid()).encode()); os.close(fd)
            yield
        finally:
            p.unlink()

    def read(self):
        m = json.loads(self.path.read_bytes())
        d = json.loads((self.root/'design/game_design_v5.json').read_bytes())
        e = json.loads((self.root/'design/source_provenance_v5.json').read_bytes())
        if digest({'content': d['content'], 'candidate': e['candidate']}) != m['design_sha256']:
            raise ValueError('Prototype original design changed')
        if m['design_sha256'] != BASELINE_SHA or not m['prototype_only']:
            raise ValueError('Wrong distribution baseline identity')
        for name, h in m['protected_files'].items():
            if sha(self.root/name) != h: raise ValueError('Protected prototype input changed: '+name)
        return m

    def create(self,source,template):
        source,template=Path(source),Path(template)
        with self.lock():
            if self.path.exists():return self.read()
            d=json.loads((source/'game_design_v5.json').read_bytes())
            e=json.loads((source/'source_provenance_v5.json').read_bytes())
            full=digest({'content':d['content'],'candidate':e['candidate']})
            if full!=BASELINE_SHA or digest(d['content'])!=d['content_sha256']:raise ValueError('Distribution template default changed')
            t=json.loads((template/'manifest.json').read_bytes())
            sources={p.relative_to(template/'game').as_posix():{'bytes':p.stat().st_size,'sha256':sha(p)} for p in (template/'game/src').rglob('*.js')}
            if digest(sources)!=t['source_sha256']:raise ValueError('Execution template source drift')
            for name in ('design','prompts','assets/player','assets/enemies','assets/background','assets/ground','assets/projectile','review','revisions','runtime','reports','jobs'):(self.root/name).mkdir(parents=True,exist_ok=True)
            protected={}
            for name in ('game_design_v5.json','source_provenance_v5.json','FREEZE_PREVIEW.json','asset_requirements_v5.json'):
                dest=self.root/'design'/name
                with dest.open('xb') as f:f.write((source/name).read_bytes())
                protected['design/'+name]=sha(dest)
            shutil.copytree(template,self.root/'runtime/template')
            for p in (self.root/'runtime/template').rglob('*'):
                if p.is_file():protected[p.relative_to(self.root).as_posix()]=sha(p)
            m={'schema':'prototype-project-1','prototype_only':True,'project_id':'distribution-workspace','design_id':d['design_id'],'design_version':d['version'],
               'design_sha256':full,'content_sha256':d['content_sha256'],'preview_sha256':digest(json.loads((source/'FREEZE_PREVIEW.json').read_bytes())),
               'template_id':t['template_id'],'template_version':t['template_version'],'template_source_sha256':t['source_sha256'],
               'created_at':now(),'updated_at':now(),'project_status':'ASSET_PRODUCTION','asset_status':{s:'NOT_STARTED' for s in SLOTS},
               'assets':{},'jobs':{},'events':[],'reviews':{},'protected_files':protected,'formal_frozen_design':False,'formal_project_registration':False,
               'source_kind':'distribution_template_defaults','user_approved':False}
            atomic(self.path,m);return m

    def change(self, fn):
        with self.lock():
            m = self.read(); result = fn(m); m['updated_at']=now(); atomic(self.path,m); return result

    @staticmethod
    def event(m, kind, **details):
        m['events'].append({'id':uuid4().hex,'type':kind,'at':now(),**details})

    def new_job(self, slot, request_key, *, feedback=None, parent=None, purpose='image',running=False):
        if running and purpose!='sprite_postprocessing':raise ValueError('Only CPU postprocessing can start atomically')
        if slot not in SLOTS or not isinstance(request_key,str) or not 1 <= len(request_key) <= 120:
            raise ValueError('Invalid job request')
        def write(m):
            found=[j for j in m['jobs'].values() if j['request_key']==request_key]
            if found:
                if (found[0]['slot'],found[0]['feedback'],found[0]['parent'],found[0].get('purpose','image')) != (slot,feedback,parent,purpose): raise ValueError('Idempotency conflict')
                return found[0]
            if any(j['slot']==slot and j['status'] in ('QUEUED','RUNNING','OUTCOME_UNKNOWN') for j in m['jobs'].values()):
                raise ValueError('Asset already has an active or unknown Job')
            jid='assetjob_'+uuid4().hex
            j={'job_id':jid,'slot':slot,'status':'RUNNING' if running else 'QUEUED','request_key':request_key,'created_at':now(),
               'feedback':feedback,'parent':parent,'purpose':purpose,'prototype_only':True,'stage':'queued','automatic_retries':0}
            m['jobs'][jid]=j; self.event(m,'asset.job_created',job_id=jid,slot=slot); return j
        return self.change(write)

    def job_state(self,jid,status,stage,**details):
        if status not in ('RUNNING','FAILED','OUTCOME_UNKNOWN'):raise ValueError('Invalid executable Job state')
        def update(m):
            j=m['jobs'][jid]
            if j['status'] in ('COMPLETED','FAILED','OUTCOME_UNKNOWN'): raise ValueError('Terminal Job cannot restart')
            j.update(status=status,stage=stage,**details)
            m['asset_status'][j['slot']]='GENERATING' if status=='RUNNING' else ('WAITING_USER_DECISION' if jid in m.get('asset_results',{}) else 'FAILED')
            self.event(m,'asset.job_'+status.lower(),job_id=jid,stage=stage)
        self.change(update)

    def publish(self,jid,files,metadata):
        def update(m):
            j=m['jobs'][jid]; slot=j['slot']
            if j['status']!='RUNNING': raise ValueError('Job not running')
            v=len(m['assets'].get(slot,[]))+1; aid='asset_'+uuid4().hex
            records=[]
            for f in files:
                p=Path(f).resolve()
                if not p.is_relative_to(self.root) or not p.is_file(): raise ValueError('Unsafe output')
                records.append({'path':p.relative_to(self.root).as_posix(),'sha256':sha(p),'bytes':p.stat().st_size})
            a={'asset_id':aid,'slot':slot,'version':v,'job_id':jid,'created_at':now(),'review_status':'PENDING_REVIEW',
               'files':records,'metadata':copy.deepcopy(metadata),'prototype_only':True}
            m['assets'].setdefault(slot,[]).append(a);m['asset_status'][slot]='PENDING_REVIEW'
            self.event(m,'asset.generated',asset_id=aid,job_id=jid)
            j.update(status='COMPLETED',stage='review',completed_at=now())
            self.event(m,'asset.pending_review',asset_id=aid,job_id=jid);return a
        return self.change(update)

    def verify_asset(self,a):
        for f in a['files']:
            p=(self.root/f['path']).resolve()
            if not p.is_relative_to(self.root) or not p.is_file() or sha(p)!=f['sha256']: raise ValueError('Asset SHA/path mismatch')

    def review(self,aid,*,expected_sha,decision,feedback,request_id,chat_evidence=None):
        if not isinstance(decision,str) or decision not in ('APPROVED','REJECTED','REVISION_REQUESTED'): raise ValueError('Bad review decision')
        if not isinstance(request_id,str) or not 1<=len(request_id)<=120 or not all(c.isalnum() or c in '_-' for c in request_id):raise ValueError('Invalid review request ID')
        if not isinstance(expected_sha,str) or len(expected_sha)!=64 or any(c not in '0123456789abcdef' for c in expected_sha):raise ValueError('Invalid asset manifest SHA')
        if not isinstance(feedback,str) or len(feedback)>4000 or (decision=='REVISION_REQUESTED' and not feedback.strip()): raise ValueError('Feedback required')
        # Host-only evidence for an actual explicit chat approval. The HTTP route
        # still accepts its original four fields and cannot select this source.
        if chat_evidence is not None:
            if (not isinstance(chat_evidence,dict) or set(chat_evidence)!={'kind','asset_id','question_id','answer'}
                or chat_evidence['kind']!='chat_confirmation' or chat_evidence['asset_id']!=aid
                or chat_evidence['answer']!='通过' or decision!='APPROVED'
                or not isinstance(chat_evidence['question_id'],str) or not chat_evidence['question_id']):
                raise ValueError('Invalid explicit chat approval evidence')
        payload={'asset_id':aid,'expected_sha':expected_sha,'decision':decision,'feedback':feedback}
        def update(m):
            if request_id in m['reviews']:
                if m['reviews'][request_id]['request'] != payload: raise ValueError('Review idempotency conflict')
                if m['reviews'][request_id].get('approval_evidence') != chat_evidence:raise ValueError('Review evidence/source conflict')
                return m['reviews'][request_id]
            found=[a for vs in m['assets'].values() for a in vs if a['asset_id']==aid]
            if len(found)!=1: raise ValueError('Unknown asset')
            a=found[0];self.verify_asset(a)
            if digest(a['files'])!=expected_sha or a != m['assets'][a['slot']][-1]: raise ValueError('Stale version/SHA')
            allowed=a['review_status']=='PENDING_REVIEW' or (a['review_status']=='APPROVED' and decision=='REVISION_REQUESTED')
            if not allowed: raise ValueError('Asset already reviewed')
            if decision=='REVISION_REQUESTED' and any(j['slot']==a['slot'] and j['status'] in ('QUEUED','RUNNING','OUTCOME_UNKNOWN') for j in m['jobs'].values()):
                raise ValueError('Asset has an active or unknown Job; revision waits for completion')
            a['review_status']=decision;m['asset_status'][a['slot']]=decision
            r={'review_id':request_id,'request':payload,'at':now(),'actor':'local_browser_user',
               'identity_assurance':'local prototype UI action; not authenticated ChatGPT identity','prototype_only':True}
            if m.get('fixture_only'):
                r.update(actor='offline_fixture_reviewer',identity_assurance='isolated automated UI fixture; not a user approval')
            if chat_evidence is not None:
                r.update(actor='chat_participant_unverified',
                    identity_assurance='Explicit chat approval; no web click observed; no authenticated account identity asserted',
                    recorded_by='codex_host',approval_evidence=copy.deepcopy(chat_evidence))
            j=m.get('asset_results',{}).get(a['job_id'])
            if j:j['decision_status']='APPROVED' if decision=='APPROVED' else 'WAITING_USER_DECISION' if decision=='REVISION_REQUESTED' else 'REJECTED'
            m['reviews'][request_id]=r;self.event(m,'asset.reviewed',asset_id=aid,decision=decision)
            return r
        return self.change(update)
