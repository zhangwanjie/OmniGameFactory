"""Durable bounded batch/preview tickets; model execution lives in existing tooling."""
import copy
import json
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4

from .registry import PrototypeRegistry,atomic,digest,sha,now
from .image_lab_contract import load_contract
from .image_lab_actions import safe_file

ORDER=('player_run','player_idle','enemy_run','player_airborne','player_shoot')
ORDER_V2=('player_run','enemy_run','player_airborne','player_shoot')

def batch_order(ticket):return ORDER_V2 if ticket.get('asset_contract_version')==2 else ORDER

ACTIVE=('QUEUED','RUNNING','OUTCOME_UNKNOWN')


def batch_action(key):
    if key not in ORDER:raise ValueError('Unregistered batch child')
    return 'jump' if key=='player_airborne' else key.split('_',1)[1]


def selection(lab, image_ids=None, *, contract_version=1):
    result={}
    roles=[('player','character_sheet','character_sheet.png'),('enemy','enemy','portrait.png'),('background','background','background.png')]
    if contract_version==2:roles.append(('idle','player_idle','pose.png'))
    for role,kind,suffix in roles:
        choices=[t for t in lab.tickets() if t['kind']==kind and t['status']=='COMPLETED' and t.get('design_mode')=='independent_user_design_v1'
                 and (image_ids is None or t['trial_id'] in image_ids)]
        if not choices:raise ValueError('Missing successful '+kind+' image')
        t=choices[-1];reg=PrototypeRegistry(lab.root/t['trial_id']/'data');m=reg.read()
        c=load_contract(reg,{'player':'player','enemy':'enemy','background':'background','idle':'player'}[role])
        assets=[a for vs in m['assets'].values() for a in vs if a['job_id']==t['job_id'] and not a['metadata'].get('derived_run_middle')]
        if len(assets)!=1:raise ValueError('Ambiguous '+role+' image asset')
        a=assets[0];reg.verify_asset(a)
        g=a['metadata'].get('generation',{})
        if a['metadata'].get('fixture_only') or g.get('evidence_level')!='observed_real' or g.get('components_verified') is not True:
            raise ValueError('Real image provenance required')
        if a['review_status'] not in ('PENDING_REVIEW','APPROVED'):raise ValueError('Reference rejected or withdrawn')
        files=[f for f in a['files'] if f['path'].endswith('/'+suffix)]
        if len(files)!=1:raise ValueError('Reference file ambiguous')
        result[role]={'trial_id':t['trial_id'],'asset_id':a['asset_id'],'version':a['version'],
                      'file':files[0],'design':c,'design_sha256':digest(c),'generation':g}
    return result


def verify_snapshot(reg,t):
    from .media import game_frame_size
    game_frame_size('playerRun',t.get('sprite_resolution_scale',1))
    if set(t['children'])!=set(batch_order(t)) or set(t['selection'])!=({'player','enemy','background','idle'} if t.get('asset_contract_version')==2 else {'player','enemy','background'}):raise ValueError('Batch inventory changed')
    for role,s in t['selection'].items():
        if digest(s['design'])!=s['design_sha256']:raise ValueError('Batch design changed')
        safe_file(reg.root,s['file'])
    if digest(t['selection'])!=t['selection_sha256']:raise ValueError('Batch selection changed')


class LabBatches:
    def __init__(self,lab):
        self.lab=lab
        for p in lab.root.glob('batch_*/ticket.json'):
            t=json.loads(p.read_bytes())
            if t['status']=='RUNNING' or (t.get('workspace_flow_id') and t['status']=='COMPLETED' and t.get('services_restored') is not True):
                t.update(status='OUTCOME_UNKNOWN',error='Interrupted batch; no automatic replay')
                atomic(p,t);lab.halt(t['error'])
        for p in lab.root.glob('batch_*/previews/preview_*/ticket.json'):
            t=json.loads(p.read_bytes())
            if t['status']=='RUNNING':t.update(status='FAILED',error='Interrupted build; not activated');atomic(p,t)

    def root(self,bid):
        if not isinstance(bid,str) or not re.fullmatch('batch_[0-9a-f]{32}',bid):raise ValueError('Invalid batch ID')
        return self.lab.root/bid

    def read(self,bid):return json.loads((self.root(bid)/'ticket.json').read_bytes())

    def tickets(self):
        return sorted([json.loads(p.read_bytes()) for p in self.lab.root.glob('batch_*/ticket.json')],key=lambda t:t['created_at'])

    def choices(self):
        try:
            s=selection(self.lab);return {'available':True,'selection':s,'selection_sha256':digest(s)}
        except (ValueError,KeyError,FileNotFoundError) as e:return {'available':False,'reason':str(e)}

    def submit(self,data,*,workspace_flow=None,image_ids=None,execution_design=None, contract_version=1, _prepare=None):
        if type(contract_version) is not int or contract_version not in (1,2):raise ValueError('Unknown batch contract version')
        if workspace_flow is not None and (not re.fullmatch(r'flow_[0-9a-f]{32}',workspace_flow) or image_ids is None or execution_design is None):
            raise ValueError('Incomplete workspace batch binding')
        if type(data) is not dict or set(data)!={'request_id','selection_sha256','weapon_confirmed'}:raise ValueError('Invalid batch request')
        if data['weapon_confirmed'] is not True:raise ValueError('Confirm existing weapon in player reference')
        if not isinstance(data['request_id'],str) or not re.fullmatch('[A-Za-z0-9_-]{1,100}',data['request_id']):raise ValueError('Invalid request ID')
        with self.lab.lock:
            if self.lab.halted or (self.lab.root/'PAUSED.json').exists():raise ValueError('Queue paused or halted')
            for t in self.tickets():
                if t['request']['request_id']==data['request_id']:
                    if t['request']!=data or t.get('workspace_flow_id')!=workspace_flow or t.get('asset_contract_version',1)!=contract_version:raise ValueError('Batch idempotency conflict')
                    return t
            if any(t['status'] in ACTIVE for t in self.tickets()):raise ValueError('An active or unknown batch already exists')
            if sum(t['status'] in ACTIVE for t in self.lab.tickets()+(self.lab.actions.tickets() if self.lab.actions else []))+len(ORDER_V2 if contract_version==2 else ORDER)>20:raise ValueError('Queue capacity cannot admit batch children')
            s=selection(self.lab,image_ids,contract_version=contract_version)
            if digest(s)!=data['selection_sha256']:raise ValueError('Image selection changed; refresh preview')
            bid='batch_'+uuid4().hex;root=self.root(bid);dest=root/'data'
            source=PrototypeRegistry(self.lab.root/s['player']['trial_id']/'data');m=source.read()
            for n in m['protected_files']:
                p=source.root/n;out=dest/n;out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,out)
            for role,v in s.items():
                p=safe_file(self.lab.root/v['trial_id']/'data',v['file'])
                out=dest/'inputs'/role/p.name;out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,out)
                v['original_file']=v['file'];v['file']={'path':out.relative_to(dest).as_posix(),'sha256':sha(out),'bytes':out.stat().st_size}
            # Snapshot hash is distinct from the selection request hash (paths now frozen locally).
            children={key:{'job_id':'assetjob_'+uuid4().hex,'status':'QUEUED','qwen_calls':0,'h3_calls':0,'files':[]} for key in (ORDER_V2 if contract_version==2 else ORDER)}
            m.update(jobs={},events=[],assets={},reviews={},asset_results={},player_action_packages={})
            for key,child in children.items():
                m['jobs'][child['job_id']]={'job_id':child['job_id'],'slot':'enemyBasic' if key=='enemy_run' else 'playerRun',
                    'status':'QUEUED','stage':'batch_waiting','purpose':'lab_batch_action','batch_id':bid,'action_id':batch_action(key),
                    'request_key':bid+'-'+key,'automatic_retries':0,'created_at':now(),'prototype_only':True}
            atomic(dest/'manifests/prototype.json',m)
            from .media import GAME_SPRITE_SCALE
            t={'asset_contract_version':contract_version,'sprite_resolution_scale':GAME_SPRITE_SCALE,'batch_id':bid,'request':copy.deepcopy(data),'selection':s,'selection_sha256':digest(s),'children':children,
               'status':'QUEUED','stage':'queued','created_at':time.time(),'test_only':True,'automatic_retries':0,
               'confirmation':{'actor':'local_browser_user','at':now(),'reference_images_confirmed':True,
                 'run_middle_recipe_authorized':True,'run_middle_visually_reviewed':False,'generated_assets_approved':False}}
            if workspace_flow is not None:
                t.update(workspace_flow_id=workspace_flow,execution_design=copy.deepcopy(execution_design),execution_design_sha256=digest(execution_design))
            if _prepare is not None:_prepare(t)
            atomic(root/'ticket.json',t);return t

    def revise(self,bid,key,feedback,*,request_id,image_ids,execution_design,workspace_flow):
        old=self.read(bid);verify_snapshot(PrototypeRegistry(self.root(bid)/'data'),old)
        if old.get('asset_contract_version')!=2 or old['status']!='COMPLETED' or old.get('services_restored') is not True:
            raise ValueError('仅已结束且恢复完成的新版批次可以调整')
        if key not in batch_order(old):raise ValueError('Unknown action')
        selected=selection(self.lab,image_ids,contract_version=2)
        def prepare(t):
            # A partial revision keeps the pixel profile of its reused actions.
            t['sprite_resolution_scale']=old.get('sprite_resolution_scale',1)
            # Under lab.lock, fully prepare the successor before its QUEUED ticket exists.
            redo={key,'player_airborne'} if key=='player_run' else {key}
            src=self.root(bid)/'data';dst=self.root(t['batch_id'])/'data'
            reg=PrototypeRegistry(dst);manifest=reg.read();source=PrototypeRegistry(src).read()
            for name,child in old['children'].items():
                if name in redo:continue
                for file in child['files']:
                    from .image_lab_actions import safe_file
                    p=safe_file(src,file);out=dst/file['path'];out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,out)
                manifest['jobs'].pop(t['children'][name]['job_id'])
                manifest['jobs'][child['job_id']]=copy.deepcopy(source['jobs'][child['job_id']])
                t['children'][name]=copy.deepcopy(child)
                t['children'][name]['reused_from']={'batch_id':bid,'child_sha256':digest(child)}
            for name in redo:t['children'][name]['presentation_feedback']=feedback if name==key else 'Follow updated Run reference; retain original airborne contract.'
            t.update(revision_of=bid,revision_key=key)
            atomic(reg.path,manifest)
        return self.submit({'request_id':request_id,'selection_sha256':digest(selected),'weapon_confirmed':True},
            workspace_flow=workspace_flow,image_ids=image_ids,execution_design=execution_design,contract_version=2,_prepare=prepare)

    def execute(self,t):
        from batch_worker import run_batch
        run_batch(self,t)

    def request_preview(self,bid,data):
        if type(data) is not dict or set(data)!={'request_id','batch_sha256'}:raise ValueError('Invalid assembly request')
        if not isinstance(data['request_id'],str) or not re.fullmatch('[A-Za-z0-9_-]{1,100}',data['request_id']):raise ValueError('Invalid assembly ID')
        with self.lab.lock:
            root=self.root(bid)
            for p in root.glob('previews/preview_*/ticket.json'):
                old=json.loads(p.read_bytes())
                if old['request']['request_id']==data['request_id']:
                    if old['request']!=data:raise ValueError('Assembly idempotency conflict')
                    return old
            t=self.read(bid)
            if self.lab.halted or t['status']!='COMPLETED' or t.get('services_restored') is not True:raise ValueError('Complete and restore the entire batch first')
            if digest(t)!=data['batch_sha256']:raise ValueError('Batch version changed')
            reg=PrototypeRegistry(root/'data');verify_snapshot(reg,t)
            for child in t['children'].values():
                if child['status']!='COMPLETED':raise ValueError('Incomplete batch')
                if not child.get('binding') or not child.get('sprite'):raise ValueError('Missing action binding/sprite')
                for f in child['files']:safe_file(reg.root,f)
            pid='preview_'+uuid4().hex
            v={'preview_id':pid,'batch_id':bid,'request':data,'status':'QUEUED','created_at':time.time(),
               'label':'UNREVIEWED_INTERNAL_PREVIEW','assets_approved':False,'activated':False}
            if t.get('workspace_flow_id'):v['workspace_flow_id']=t['workspace_flow_id']
            atomic(root/'previews'/pid/'ticket.json',v);return v

    def previews(self):
        return sorted([json.loads(p.read_bytes()) for p in self.lab.root.glob('batch_*/previews/preview_*/ticket.json')],key=lambda t:t['created_at'])

    def execute_preview(self,t):
        from lab_preview import build_preview
        root=self.root(t['batch_id'])/'previews'/t['preview_id'];atomic(root/'ticket.json',t)
        try:
            build_preview(self,t);t.update(status='COMPLETED',activated=True)
        except Exception as e:t.update(status='FAILED',activated=False,error=type(e).__name__+': '+str(e))
        t['finished_at']=time.time();atomic(root/'ticket.json',t)
