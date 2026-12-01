"""Image-lab action queue adapter over the existing Job, review and H3 workers."""
import copy
import json
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

from .registry import PrototypeRegistry, atomic, sha, digest, now
from .image_lab_contract import load_contract, character_input

ACTIVE = ('QUEUED', 'RUNNING', 'OUTCOME_UNKNOWN')
MOTION = ('idle', 'run', 'jump', 'shoot')


def safe_file(root, record):
    p=(root/record['path']).resolve()
    if not p.is_relative_to(root.resolve()) or not p.is_file() or sha(p)!=record['sha256']:
        raise ValueError('Reference/artifact SHA or path mismatch')
    return p


def validate_action_binding(reg, package):
    c=load_contract(reg,'player')
    if c is None or digest(c)!=package['image_lab_design_sha256']:
        raise ValueError('Action temporary design changed')
    if package['context']['character_brief']!=character_input(c,reg.read()['project_id']):
        raise ValueError('Action temporary identity changed')
    m=reg.read()
    reference=next(a for vs in m['assets'].values() for a in vs if a['asset_id']==package['reference_asset_id'])
    receipt=package['reference_review_receipt']
    if reference['review_status']!='APPROVED' or m['reviews'].get(receipt['review_id'])!=receipt or receipt['request']['expected_sha']!=digest(reference['files']):
        raise ValueError('Action reference approval changed')
    safe_file(reg.root,package['reference_file'])
    source=package.get('source_run')
    if source:
        safe_file(reg.root,source['video']);safe_file(reg.root,source['frame'])
        job=m['jobs'].get(source['job_id'],{})
        if job.get('status')!='COMPLETED' or job.get('action_id')!='run':
            raise ValueError('Source Run is not completed')
        p=m['player_action_packages'][job['package_id']]
        videos=[f for record in p['actions'].get('run',[]) for f in record['files'] if f['path'].endswith('.mp4')]
        ref=next(a for vs in m['assets'].values() for a in vs if a['asset_id']==package['reference_asset_id'])
        if (p.get('image_lab_design_sha256')!=digest(c) or source['frame_index']!=11
                or source.get('design_sha256')!=digest(c) or source['video'] not in videos
                or ref['metadata'].get('derived_run_middle')!=source):
            raise ValueError('Run design/frame binding mismatch')
        if package['reference_file']!=source['frame']:
            raise ValueError('Airborne reference must be the Run middle frame')


class LabActions:
    def __init__(self, lab):
        self.lab=lab
        for p in lab.root.glob('action_*/ticket.json'):
            t=json.loads(p.read_bytes())
            if t['status']=='RUNNING':
                t.update(status='OUTCOME_UNKNOWN',error='Interrupted action; no automatic replay')
                lab.atomic(p,t);lab.halt(t['error'])

    def tickets(self):
        result=[]
        for p in self.lab.root.glob('action_*/ticket.json'):
            t=json.loads(p.read_bytes())
            if t.get('job_id'):
                reg=self.registry(t['source_trial_id']);job=reg.read()['jobs'].get(t['job_id'],{})
                t['pipeline_stage']=t.get('lifecycle_stage') or job.get('stage')
                f=reg.root/'prompts'/(t['job_id']+'-h3-frozen.json')
                if f.exists():
                    g=json.loads(f.read_bytes())['prompt']
                    prompts=[n['inputs']['prompt'] for n in g.values() if n['class_type']=='MiniMaxH3ReferenceToVideo']
                    if len(prompts)==1:t['video_prompt']=prompts[0]
            result.append(t)
        return sorted(result,key=lambda t:t['created_at'])

    def registry(self, tid):
        if not isinstance(tid,str) or not re.fullmatch(r'trial_[0-9a-f]{32}',tid):raise ValueError('Invalid source trial')
        return PrototypeRegistry(self.lab.root/tid/'data')

    def reference(self,tid,action):
        if action not in MOTION:raise ValueError('Unsupported action')
        ticket_path=self.lab.root/tid/'ticket.json'
        # Validate ID before any file read.
        reg=self.registry(tid)
        t=json.loads(ticket_path.read_bytes())
        if t['status']!='COMPLETED' or t.get('design_mode')!='independent_user_design_v1':
            raise ValueError('Complete an independent-design image first')
        if t['kind']=='background' or (t['kind']=='enemy' and action!='run'):
            raise ValueError('Unsupported actor/action')
        phase='enemy' if t['kind']=='enemy' else 'player'
        c=load_contract(reg,phase)
        if c is None:raise ValueError('Temporary design required')
        m=reg.read();source_run=None
        if action=='jump':
            runs=[x for x in self.tickets() if x['source_trial_id']==tid and x['action']=='run' and x['status']=='COMPLETED' and x.get('middle_reference')]
            if not runs:raise ValueError('Generate a successful Run first')
            run=runs[-1];aid=run['middle_reference']['asset_id'];source_run=run['source_run']
            safe_file(reg.root,source_run['video']);safe_file(reg.root,source_run['frame'])
            source_job=m['jobs'][source_run['job_id']]
            if source_job['status']!='COMPLETED':raise ValueError('Run is not completed')
        else:
            assets=[a for vs in m['assets'].values() for a in vs if a['job_id']==t['job_id']]
            if len(assets)!=1:raise ValueError('Image asset ambiguous')
            a=assets[0];aid=a['asset_id']
            generation=a['metadata'].get('generation',{})
            if generation.get('evidence_level')!='observed_real' or generation.get('components_verified') is not True:
                raise ValueError('Real image provenance required')
        found=[a for vs in m['assets'].values() for a in vs if a['asset_id']==aid]
        if len(found)!=1:raise ValueError('Reference asset missing')
        a=found[0];reg.verify_asset(a)
        if a['metadata'].get('fixture_only'):raise ValueError('Fixture reference forbidden')
        if a['review_status'] not in ('PENDING_REVIEW','APPROVED'):raise ValueError('Reference rejected or withdrawn')
        suffix='middle.png' if action=='jump' else 'portrait.png' if phase=='enemy' else 'character_sheet.png'
        refs=[f for f in a['files'] if f['path'].endswith('/'+suffix)]
        if len(refs)!=1:raise ValueError('Reference image ambiguous')
        return reg,c,a,refs[0],source_run

    def options(self,tid):
        result=[]
        for action in MOTION:
            try:
                reg,c,a,f,source=self.reference(tid,action)
                result.append({'action':action,'available':True,'asset_id':a['asset_id'],'asset_version':a['version'],
                               'file':f,'design_sha256':digest(c),'source_run':source})
            except (ValueError,KeyError,FileNotFoundError) as e:
                result.append({'action':action,'available':False,'reason':str(e)})
        return result

    def submit(self,tid,data):
        fields={'action','reference_asset_id','reference_sha256','design_sha256','source_run','weapon_confirmed','request_id'}
        if type(data) is not dict or set(data)!=fields or type(data['weapon_confirmed']) is not bool:
            raise ValueError('Invalid action request')
        rid=data['request_id']
        if not isinstance(rid,str) or not re.fullmatch('[A-Za-z0-9_-]{1,100}',rid):raise ValueError('Invalid request ID')
        with self.lab.lock:
            if self.lab.halted or (self.lab.root/'PAUSED.json').exists():raise ValueError('Queue paused or halted')
            for t in self.tickets():
                if t['request_id']==rid:
                    if t['source_trial_id']!=tid or t['request']!=data:raise ValueError('Action idempotency conflict')
                    return t
            reg,c,a,f,source=self.reference(tid,data['action'])
            if (data['reference_asset_id'],data['reference_sha256'],data['design_sha256'],data['source_run'])!=(a['asset_id'],f['sha256'],digest(c),source):
                raise ValueError('Reference version changed; refresh preview')
            if data['action']=='shoot' and not data['weapon_confirmed']:raise ValueError('Confirm an existing weapon in the reference')
            tickets=self.tickets()
            if any(t['source_trial_id']==tid and t['action']==data['action'] and t['status'] in ACTIVE for t in tickets):
                raise ValueError('Action already active or unknown')
            if sum(t['status'] in ACTIVE for t in tickets+self.lab.tickets())>=20:raise ValueError('Queue limit 20')
            token='action_'+uuid4().hex
            from .media import GAME_SPRITE_SCALE
            t={'action_trial_id':token,'source_trial_id':tid,'request_id':rid,'request':copy.deepcopy(data),
               'sprite_resolution_scale':GAME_SPRITE_SCALE,
               'action':data['action'],'reference':copy.deepcopy(f),'reference_asset_id':a['asset_id'],
               'reference_version':a['version'],'design_sha256':digest(c),'source_run':source,
               'status':'QUEUED','created_at':time.time(),'test_only':True,'automatic_retries':0,'files':[]}
            # This durable ticket is also the user's explicit per-action decision receipt.
            t['confirmation']={'actor':'local_browser_user','identity_assurance':'local prototype UI; not authenticated ChatGPT identity',
                'at':now(),'request':copy.deepcopy(data),'scope':'reference frame/image only; no animation or game approval'}
            if a['review_status']=='PENDING_REVIEW':
                reg.review(a['asset_id'],expected_sha=digest(a['files']),decision='APPROVED',feedback='',request_id=token)
            self.lab.atomic(self.lab.root/token/'ticket.json',t)
            return t

    def prepare(self,t):
        # Freeze the submitted Run version, not whichever happens to be newest later.
        if t['source_run']:
            reg=self.registry(t['source_trial_id']);c=load_contract(reg,'player')
            source=t['source_run'];m=reg.read()
            a=next(a for vs in m['assets'].values() for a in vs if a['asset_id']==t['reference_asset_id']);f=t['reference']
        else:
            reg,c,a,f,source=self.reference(t['source_trial_id'],t['action'])
        if digest(c)!=t['design_sha256'] or f!=t['reference'] or a['asset_id']!=t['reference_asset_id']:
            raise ValueError('Queued reference binding changed')
        reg.verify_asset(a)
        if a['review_status'] not in ('PENDING_REVIEW','APPROVED'):raise ValueError('Reference approval withdrawn')
        if source:safe_file(reg.root,source['video']);safe_file(reg.root,source['frame'])
        if a['review_status']=='PENDING_REVIEW':
            receipt=reg.review(a['asset_id'],expected_sha=digest(a['files']),decision='APPROVED',feedback='',request_id=t['action_trial_id'])
        else:
            receipts=[r for r in reg.read()['reviews'].values() if r['request']['asset_id']==a['asset_id'] and r['request']['decision']=='APPROVED']
            if len(receipts)!=1:raise ValueError('Reference approval receipt missing')
            receipt=receipts[0]
        a=next(x for vs in reg.read()['assets'].values() for x in vs if x['asset_id']==a['asset_id'])
        if c['kind']=='enemy':
            job=reg.new_job('enemyBasic',t['action_trial_id'],parent=a['asset_id'],purpose='video')
        else:
            from .player_actions_v1 import ActionPackages
            job=ActionPackages(reg).create_lab_action(contract=c,character=character_input(c,reg.read()['project_id']),reference=a,
                reference_file=f,receipt=receipt,action=t['action'],request_id=t['action_trial_id'],source_run=source,
                resolution_scale=t.get('sprite_resolution_scale',1))
        t['job_id']=job['job_id'];self.lab.atomic(self.lab.root/t['action_trial_id']/'ticket.json',t)
        return reg,job

    def execute(self,t):
        """Called only by the one lab queue consumer, never by GET/submit."""
        from .asset_results import retained_files
        from player_actions_v1.worker import run_action
        from video import run_video
        from restore import run as restore
        reg,job=self.prepare(t);jid=job['job_id']
        if job['purpose']=='player_action':ok=run_action(reg,jid,resident_pair=True)
        else:ok=run_video(reg,jid,resident_pair=True,frame_scale=t.get('sprite_resolution_scale',1))
        result=json.loads((reg.root/'jobs'/jid/'result.json').read_bytes())
        t['lifecycle_stage']='restore_qwen' if not result.get('residency_ready') else 'retained_qwen'
        self.lab.atomic(self.lab.root/t['action_trial_id']/'ticket.json',t)
        if result.get('cleanup_error'):ready=False
        elif result.get('residency_ready') or result.get('message_preflight_rejected'):ready=True
        else:ready=restore(reg.root,verify_zimage=False)
        m=reg.read();j=m['jobs'][jid]
        t.update(status='COMPLETED' if ok else j['status'],error=result.get('error'),services_restored=ready)
        files=[]
        if ok:
            a=result['asset'];files=a['files'];t['asset_id']=a['asset_id']
            if t['action']=='run' and job['purpose']=='player_action':
                try:
                    self.register_middle(reg,t,a)
                    files=files+[t['source_run']['frame']]
                except Exception as e:
                    t.update(status='FAILED',error='Run middle-frame preparation failed: '+str(e))
        else:
            for path in retained_files(reg,jid):
                if path.is_file() and path.suffix in ('.png','.mp4','.json'):
                    files.append({'path':path.relative_to(reg.root).as_posix(),'sha256':sha(path),'bytes':path.stat().st_size})
        t['files']=files
        if not ready:t.update(status='RESOURCE_RECOVERY_FAILED');self.lab.halt('Action resource restoration failed')
        if j['status']=='OUTCOME_UNKNOWN':self.lab.halt('Unknown action outcome; manual reconciliation required')
        t['lifecycle_stage']='finished' if ready else 'resource_recovery_failed'

    def register_middle(self,reg,t,record,command=None):
        """CPU-only: exact decoded frame 11 from the verified original 22-frame video."""
        from .asset_results import quality_video,quality_frames
        def local(argv,**kwargs):
            return subprocess.check_output(argv,stderr=subprocess.STDOUT,timeout=kwargs.get('timeout',30)).decode('utf8')
        command=command or local
        videos=[f for f in record['files'] if f['path'].endswith('.mp4')]
        if len(videos)!=1:raise ValueError('Run video ambiguous')
        video=videos[0];p=safe_file(reg.root,video)
        if any(x.get('passed') is False for x in quality_video(p,command)):raise ValueError('Run video profile failed')
        frame=p.with_name('middle.png')
        command(['ffmpeg','-v','error','-i',str(p),'-vf','select=eq(n\\,11)','-frames:v','1',str(frame)],timeout=30)
        if any(x.get('passed') is False for x in quality_frames([frame])):raise ValueError('Run middle frame is clipped or blank')
        f={'path':frame.relative_to(reg.root).as_posix(),'sha256':sha(frame),'bytes':frame.stat().st_size}
        source={'job_id':t['job_id'],'video':video,'frame':f,'frame_index':11,'frame_count':22,'design_sha256':t['design_sha256']}
        def insert(m):
            a={'asset_id':'asset_'+uuid4().hex,'slot':'playerRun','version':len(m['assets']['playerRun'])+1,
               'job_id':t['job_id'],'created_at':now(),'review_status':'PENDING_REVIEW','files':[f],
               'metadata':{'test_only':True,'binding_ready':False,'derived_run_middle':source},'prototype_only':True}
            m['assets']['playerRun'].append(a);reg.event(m,'image_lab.run_middle_prepared',asset_id=a['asset_id'],source_run=source)
            return a
        a=reg.change(insert);t['middle_reference']={'asset_id':a['asset_id'],'file':f};t['source_run']=source
