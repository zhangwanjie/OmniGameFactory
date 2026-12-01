"""Additive action records in the existing PrototypeRegistry, with no model I/O.

This module plans work; it does not submit it to the legacy five-slot dispatcher.
The action executor must be integrated and validated before production begins.
"""
import copy
import json
from pathlib import Path
from uuid import uuid4
from jsonschema import Draft202012Validator
from ..registry import digest, now, sha
from ..media import inspect_png


def validate_contract(contract):
    schema=json.loads(Path(__file__).with_name('contract.schema.json').read_text(encoding='utf8'))
    Draft202012Validator(schema).validate(contract)
    actions=contract['actions']
    if len({a['action_id'] for a in actions})!=len(actions):raise ValueError('Duplicate action ID')
    if len({a['load_key'] for a in actions})!=len(actions):raise ValueError('Duplicate load key')
    if not any(a['required'] for a in actions):raise ValueError('No required actions')
    for a in actions:
        if a['ground_baseline']>a['frame_height']:raise ValueError('Ground baseline outside canvas')
        if a['output']=='single_png' and (a['target_frames']!=1 or a['fps']!=0 or a['loop']):raise ValueError('Single PNG contract')
        if a['output']=='sprite_sheet' and (a['target_frames']<2 or a['fps']<=0):raise ValueError('Animated output contract')
        # Video may yield an animated sheet or a single extracted shooting pose.
        if a['production']=='existing_asset' and a.get('reuse_slot')!='playerRun':raise ValueError('Explicit legacy reuse slot required')
    return copy.deepcopy(contract)


def package_status(contract, records):
    required=[a['action_id'] for a in contract['actions'] if a['required']]
    states=[records.get(a,[])[-1]['review_status'] if records.get(a) else 'PLANNED' for a in required]
    if all(s=='APPROVED' for s in states):return 'APPROVED'
    if any(s in ('FAILED','REJECTED') for s in states):return 'FAILED'
    if any(s=='GENERATING' for s in states):return 'GENERATING'
    if any(s=='APPROVED' for s in states):return 'PARTIALLY_APPROVED'
    if any(s=='PENDING_REVIEW' for s in states):return 'PENDING_REVIEW'
    return 'PLANNED'


def plan_actions(contract, records, executor_capabilities):
    validate_contract(contract);result=[]
    for a in contract['actions']:
        versions=records.get(a['action_id'],[]);latest=versions[-1] if versions else None
        item={'action_id':a['action_id'],'required':a['required'],'production_route':a['production'],
              'output':a['output'],'model_sequence':[],'status':'NEEDS_PRODUCTION'}
        if latest and latest['review_status']=='APPROVED':
            if (latest['dimensions']!=[a['frame_width']*a['target_frames'],a['frame_height']]
                    or latest['frame_count']!=a['target_frames'] or latest['fps']!=a['fps']
                    or latest['loop']!=a['loop'] or latest['pivot']!=a['pivot']):
                raise ValueError('Existing action does not match the template contract')
            item.update(status='REUSE',asset_id=latest['asset_id'],asset_version=latest['asset_version'])
        elif a['production']=='existing_asset':
            item.update(status='BLOCKED',reason='Required approved legacy asset missing; regeneration forbidden')
        else:
            capability=executor_capabilities.get(a['production'],{})
            item['model_sequence']=['qwen_coder_16k',{'video':'h3_ref2va_int8','image':'zimage_turbo'}[a['production']]]
            if not capability.get('available'):
                item.update(status='BLOCKED',reason='Production route unavailable')
            elif a['reference_required'] and not capability.get('reference_image_conditioning'):
                item.update(status='BLOCKED',reason='Actual reference-image conditioning unverified')
            elif a['target_frames']>capability.get('max_frames',8):
                item.update(status='BLOCKED',reason='Action frame count exceeds the registered executor profile')
        result.append(item)
    return result


class ActionPackages:
    """Uses Registry.change/events/jobs/files; never creates another asset database."""
    def __init__(self, registry, *, allow_fixture=False):
        self.registry=registry;self.allow_fixture=allow_fixture

    def create(self, contract, *, reference_asset_id, executor_capabilities, reuse_from_package_id=None):
        c=validate_contract(contract);reg=self.registry;m=reg.read()
        if c['fixture_only'] and not self.allow_fixture:raise ValueError('Offline template fixture cannot enter real production')
        if c['base_template']!={'template_id':m['template_id'],'template_version':m['template_version'],
                              'source_sha256':m['template_source_sha256']}:raise ValueError('Base template identity mismatch')
        refs=[a for a in m['assets'].get('playerRun',[]) if a['asset_id']==reference_asset_id]
        if len(refs)!=1 or refs[0]['review_status']!='APPROVED':raise ValueError('Approved character reference required')
        reference=refs[0];reg.verify_asset(reference)
        sources=[]
        for relative,expected in m['protected_files'].items():
            if not relative.startswith('design/') or not relative.endswith('.json'):continue
            document=json.loads((reg.root/relative).read_bytes())
            if (document.get('design_id')==m['design_id'] and
                    isinstance(document.get('content',{}).get('asset_requirements',{}).get(c['top_level_slot']),dict)):
                sources.append((relative,expected,document['content']['asset_requirements'][c['top_level_slot']]['visual_brief']))
        if len(sources)!=1:raise ValueError('Unambiguous protected player design context required')
        candidates=[f for f in reference['files'] if f['path'].endswith('character_sheet.png')]
        if len(candidates)!=1:raise ValueError('Unambiguous approved character sheet required')
        if not c['fixture_only'] and reference['metadata'].get('fixture_only'):raise ValueError('Fixture reference forbidden')
        rid=[r for r in m['reviews'].values() if r['request']['asset_id']==reference_asset_id and r['request']['decision']=='APPROVED']
        if len(rid)!=1:raise ValueError('Reference review receipt required')
        reuse={}
        if reuse_from_package_id is not None:
            parent=self.read(reuse_from_package_id)
            if any(parent[k]!=m[k] for k in ('design_id','design_version','design_sha256')) or parent['reference_file']!=candidates[0] or parent['fixture_only']!=c['fixture_only']:
                raise ValueError('Reuse design/reference identity mismatch')
            old_contract={a['action_id']:a for a in parent['contract']['actions']}
            for action in c['actions']:
                versions=parent['actions'].get(action['action_id'],[])
                if not versions or versions[-1]['review_status']!='APPROVED':continue
                record=versions[-1];receipt=record['review_receipt']
                if old_contract.get(action['action_id'])!=action:raise ValueError('Approved action contract changed')
                if (receipt['request']['decision']!='APPROVED' or receipt['request']['asset_id']!=record['asset_id']
                        or m['reviews'].get(receipt['review_id'])!=receipt):raise ValueError('Reuse approval receipt mismatch')
                reuse[action['action_id']]=copy.deepcopy(record)
        cid=digest(c);request={'contract':cid,'design':m['design_sha256'],'reference':reference_asset_id}
        if reuse_from_package_id is not None:request['reuse_from']=reuse_from_package_id
        key=digest(request)
        def insert(m):
            packages=m.setdefault('player_action_packages',{})
            found=[p for p in packages.values() if p['request_key']==key]
            if found:return found[0]
            pid='playerpkg_'+uuid4().hex;records={}
            for a in c['actions']:
                if a['action_id'] in reuse:
                    record=copy.deepcopy(reuse[a['action_id']])
                    record.update(package_id=pid,template_version=c['candidate_version'],source_package_id=reuse_from_package_id,
                                  provenance_note='Exact approved action reused; original approval identity and receipt retained; no model call')
                    records[a['action_id']]=[record]
                    continue
                if a['production']!='existing_asset':continue
                existing=m['assets'].get(a['reuse_slot'],[])
                if not existing or existing[-1]['review_status']!='APPROVED':raise ValueError('Required approved legacy action missing')
                old=existing[-1];reg.verify_asset(old)
                if not c['fixture_only'] and old['metadata'].get('fixture_only'):raise ValueError('Fixture Run forbidden')
                binding=old['metadata'].get('binding_file');files=[f for f in old['files'] if f['path']==binding]
                reviews=[r for r in m['reviews'].values() if r['request']['asset_id']==old['asset_id'] and r['request']['decision']=='APPROVED' and 'package_id' not in r['request']]
                if len(files)!=1 or len(reviews)!=1:raise ValueError('Legacy binding/review missing')
                sprite=old['metadata']['sprite'];animation=sprite['animations']['run'];f=files[0]
                media=inspect_png(reg.root/f['path'],transparent=True)
                records[a['action_id']]=[{'package_id':pid,'action_id':a['action_id'],'asset_id':old['asset_id'],
                    'asset_version':old['version'],'design_id':m['design_id'],'design_version':m['design_version'],
                    'template_id':c['base_template']['template_id'],'template_version':c['candidate_version'],
                    'production_route':'existing_asset','prompt_id':old['metadata'].get('prompts',{}).get('source_response_path'),
                    'job_id':old['job_id'],'model_id':'h3_ref2va_int8',
                    'artifact_path':f['path'],'artifact_sha256':f['sha256'],'files':[copy.deepcopy(f)],
                    'dimensions':[media['width'],media['height']],'frame_count':sprite['frameCount'],
                    'fps':animation['frameRate'],'loop':animation['repeat']==-1,'pivot':copy.deepcopy(a['pivot']),
                    'anchor':{'ground_baseline':a['ground_baseline']},'review_status':'APPROVED',
                    'review_receipt':copy.deepcopy(reviews[0]),'legacy_review_receipt':copy.deepcopy(reviews[0]),'created_at':old['created_at'],
                    'legacy_source_asset_id':old['asset_id'],'provenance_note':'Original full asset metadata and receipt retained; no new model call'}]
            plans=plan_actions(c,records,executor_capabilities)
            package={'package_id':pid,'schema_version':'player-action-package-1','request_key':key,
                'design_id':m['design_id'],'design_version':m['design_version'],'design_sha256':m['design_sha256'],
                'template_id':m['template_id'],'template_version':c['candidate_version'],'base_template':copy.deepcopy(c['base_template']),
                'contract':c,'contract_sha256':cid,'role':c['role'],'top_level_slot':'playerRun',
                'reference_asset_id':reference_asset_id,'reference_file':copy.deepcopy(candidates[0]),
                'context':{'source_document':sources[0][0],'source_document_sha256':sources[0][1],'character_brief':copy.deepcopy(sources[0][2])},
                'reference_review_receipt':copy.deepcopy(rid[0]),'actions':records,'plans':plans,
                'status':package_status(c,records),'production_blocked':any(i['required'] and i['status']=='BLOCKED' for i in plans),
                'fixture_only':c['fixture_only'],'prototype_only':True,'created_at':now()}
            if reuse_from_package_id is not None:package['supersedes_package_id']=reuse_from_package_id
            packages[pid]=package
            if not c['fixture_only']:m['pending_player_package_id']=pid
            reg.event(m,'player_package.planned',package_id=pid,contract_sha256=cid)
            return package
        return reg.change(insert)

    def read(self, package_id):
        p=self.registry.read()['player_action_packages'][package_id]
        if digest(p['contract'])!=p['contract_sha256']:raise ValueError('Contract SHA changed')
        for versions in p['actions'].values():
            for record in versions:
                for f in record['files']:
                    path=(self.registry.root/f['path']).resolve()
                    if not path.is_relative_to(self.registry.root) or sha(path)!=f['sha256']:raise ValueError('Action artifact changed')
        return p

    def create_lab_action(self, *, contract, character, reference, reference_file, receipt,
                          action, request_id, source_run=None, resolution_scale=1):
        """One explicit image-lab action; normal V5 create/enqueue gates unchanged."""
        from ..image_lab_contract import load_contract
        reg=self.registry;m=reg.read();lab=load_contract(reg,'player')
        if lab is None or digest(lab)!=digest(contract):raise ValueError('Lab design mismatch')
        if reference['review_status']!='APPROVED' or receipt['request']['asset_id']!=reference['asset_id'] or receipt['request']['decision']!='APPROVED':
            raise ValueError('Lab reference approval required')
        reg.verify_asset(reference)
        if reference_file not in reference['files']:raise ValueError('Lab reference file mismatch')
        c=json.loads((Path(__file__).resolve().parents[4]/'tooling/prototype/player_actions_v1/contract.json').read_bytes())
        c.update(contract_id='image-lab-single-action-1',candidate_version='0.2.0+image-lab.candidate')
        c['base_template']={'template_id':m['template_id'],'template_version':m['template_version'],'source_sha256':m['template_source_sha256']}
        a=copy.deepcopy(next(x for x in c['actions'] if x['action_id']==action));a['production']='video';a['reference_required']=True;a.pop('reuse_slot',None)
        if action=='run':a['motion']='One complete character running in place facing right, readable repeating run cycle, no travel or new equipment.'
        if action=='shoot':a['motion']='One character holding the exact existing reference weapon in a stable side-view aiming/firing pose facing right. Preserve its original equipment, body, face, hair and clothing. Host extracts one pose frame; do not add a gun or replace the reference weapon.'
        if action=='jump':
            if source_run is None:raise ValueError('Run middle frame required')
            a['motion']='Stationary airborne hold / hover. Preserve the reference body, head, limbs and equipment pose, position and scale exactly. Only existing hair and clothing flutter backward to the left. No takeoff, rising, falling, landing, running, limb cycling or new accessories.'
        from ..media import scaled_action
        a=scaled_action(a,resolution_scale)
        c['actions']=[a];validate_contract(c)
        def insert(m):
            for j in m['jobs'].values():
                if j['request_key']==request_id:
                    if j.get('lab_request')!={'action':action,'reference':reference_file,'design_sha256':digest(lab),'source_run':source_run}:raise ValueError('Lab action idempotency conflict')
                    return j
            pid='playerpkg_'+uuid4().hex;jid='assetjob_'+uuid4().hex
            package={'package_id':pid,'schema_version':'player-action-package-1','request_key':request_id,
                'design_id':m['design_id'],'design_version':m['design_version'],'design_sha256':m['design_sha256'],
                'template_id':m['template_id'],'template_version':c['candidate_version'],'base_template':c['base_template'],
                'contract':c,'contract_sha256':digest(c),'role':'player','top_level_slot':'playerRun',
                'reference_asset_id':reference['asset_id'],'reference_file':copy.deepcopy(reference_file),
                'reference_review_receipt':copy.deepcopy(receipt),'context':{'source_document':'lab_design_contract.json',
                    'source_document_sha256':sha(reg.root/'lab_design_contract.json'),'character_brief':character},
                'actions':{},'plans':[],'status':'PLANNED','production_blocked':False,'fixture_only':False,
                'prototype_only':True,'test_only':True,'image_lab_design_sha256':digest(lab),'source_run':source_run,'created_at':now()}
            job={'job_id':jid,'slot':'playerRun','package_id':pid,'action_id':action,'status':'QUEUED','purpose':'player_action',
                 'stage':'queued','created_at':now(),'request_key':request_id,'feedback':None,'parent':reference['asset_id'],
                 'automatic_retries':0,'prototype_only':True,'lab_request':{'action':action,'reference':reference_file,'design_sha256':digest(lab),'source_run':source_run}}
            m.setdefault('player_action_packages',{})[pid]=package;m['jobs'][jid]=job
            reg.event(m,'image_lab.action_created',job_id=jid,package_id=pid,action_id=action)
            return job
        return reg.change(insert)

    def enqueue_next(self, package_id, *, executor_version):
        if executor_version!='player-actions-1':raise ValueError('Action executor is not registered')
        reg=self.registry
        def write(m):
            p=m['player_action_packages'][package_id]
            if p.get('paused'):return None
            if p['production_blocked']:raise ValueError('Required production capability blocked')
            own=[j for j in m['jobs'].values() if j.get('package_id')==package_id]
            if any(j['status'] in ('FAILED','OUTCOME_UNKNOWN') for j in own):raise ValueError('Consumed or unknown action Job; no automatic retry')
            active=[j for j in own if j['status'] in ('QUEUED','RUNNING')]
            if active:return active[0]
            if any(j['slot']=='playerRun' and j['status'] in ('QUEUED','RUNNING','OUTCOME_UNKNOWN') for j in m['jobs'].values()):
                raise ValueError('Player slot already has an active or unknown Job')
            for a in p['contract']['actions']:
                if a['production']=='existing_asset' or p['actions'].get(a['action_id']):continue
                if any(j['action_id']==a['action_id'] for j in own):raise ValueError('Action already attempted')
                jid='assetjob_'+uuid4().hex
                j={'job_id':jid,'slot':'playerRun','package_id':package_id,'action_id':a['action_id'],
                   'status':'QUEUED','purpose':'player_action','stage':'queued','created_at':now(),
                   'request_key':package_id+'-'+a['action_id'],'feedback':None,'parent':p['reference_asset_id'],
                   'automatic_retries':0,'prototype_only':True}
                m['jobs'][jid]=j;reg.event(m,'player_action.job_created',job_id=jid,package_id=package_id,action_id=a['action_id'])
                return j
            return None
        return reg.change(write)

    def job_state(self,jid,status,stage,**details):
        if status not in ('RUNNING','FAILED','OUTCOME_UNKNOWN'):raise ValueError('Action Job state')
        def write(m):
            j=m['jobs'][jid]
            if j.get('purpose')!='player_action' or j['status'] not in ('QUEUED','RUNNING'):raise ValueError('Consumed action Job')
            j.update(status=status,stage=stage,**details)
            p=m['player_action_packages'][j['package_id']];p['status']='GENERATING' if status=='RUNNING' else ('WAITING_USER_DECISION' if jid in m.get('asset_results',{}) else 'FAILED')
            self.registry.event(m,'player_action.'+status.lower(),job_id=jid,stage=stage)
        return self.registry.change(write)

    def enqueue_independent(self, package_id, *, request_id):
        """Explicit user continuation of an unattempted branch; never retry a failure."""
        if not isinstance(request_id,str) or not 1 <= len(request_id) <= 120:raise ValueError('Continuation ID required')
        reg=self.registry
        def write(m):
            p=m['player_action_packages'][package_id]
            if p.get('paused') or p['production_blocked']:raise ValueError('Package paused or capability blocked')
            key='continue-'+package_id+'-'+request_id
            existing=[j for j in m['jobs'].values() if j['request_key']==key]
            if existing:return existing[0]
            if any(j['slot']=='playerRun' and j['status'] in ('QUEUED','RUNNING','OUTCOME_UNKNOWN') for j in m['jobs'].values()):
                raise ValueError('Player production already active or unknown')
            for action in p['contract']['actions']:
                aid=action['action_id']
                if action['production']=='existing_asset' or p['actions'].get(aid):continue
                if any(j.get('package_id')==package_id and j.get('action_id')==aid for j in m['jobs'].values()):continue
                jid='assetjob_'+uuid4().hex
                j={'job_id':jid,'slot':'playerRun','package_id':package_id,'action_id':aid,'purpose':'player_action',
                   'status':'QUEUED','stage':'queued','created_at':now(),'request_key':key,'feedback':None,
                   'parent':p['reference_asset_id'],'automatic_retries':0,'prototype_only':True,'user_continuation':True}
                m['jobs'][jid]=j;reg.event(m,'player_action.independent_requested',job_id=jid,action_id=aid)
                return j
            raise ValueError('No unattempted independent branch')
        return reg.change(write)

    def publish(self,jid,files,metadata):
        reg=self.registry
        def write(m):
            j=m['jobs'][jid]
            if j.get('purpose')!='player_action' or j['status']!='RUNNING':raise ValueError('Action Job not running')
            p=m['player_action_packages'][j['package_id']];a=next(a for a in p['contract']['actions'] if a['action_id']==j['action_id'])
            if a['production']=='existing_asset':raise ValueError('Legacy action cannot be regenerated')
            if metadata.get('reference_sha256')!=j.get('reference_override',{}).get('file',p['reference_file'])['sha256']:raise ValueError('Reference binding mismatch')
            if not p['fixture_only'] and (metadata.get('fixture_only') or not metadata.get('generation',{}).get('artifact_verified')
                    or not metadata.get('generation',{}).get('components_verified')):raise ValueError('Real model provenance required')
            records=[]
            for f in files:
                path=Path(f).resolve()
                if not path.is_relative_to(reg.root) or not path.is_file():raise ValueError('Action artifact path')
                records.append({'path':path.relative_to(reg.root).as_posix(),'sha256':sha(path),'bytes':path.stat().st_size})
            binding=metadata['binding_file'];match=[f for f in records if f['path']==binding]
            if len(match)!=1:raise ValueError('Action binding file missing')
            if a['production']=='video' and not any(f['path'].endswith('.mp4') for f in records):raise ValueError('Video provenance file missing')
            media=inspect_png(reg.root/binding,(a['frame_width']*a['target_frames'],a['frame_height']),True)
            if metadata['frame_count']!=a['target_frames'] or metadata['fps']!=a['fps'] or metadata['pivot']!=a['pivot']:
                raise ValueError('Action metadata mismatch')
            if a['output']=='single_png' and not metadata.get('muzzle_anchor'):raise ValueError('Shooting pose needs a visual muzzle anchor')
            prompt=reg.root/metadata['prompt_id']
            if not prompt.resolve().is_relative_to(reg.root/'prompts') or not prompt.is_file():raise ValueError('Frozen prompt missing')
            versions=p['actions'].setdefault(j['action_id'],[])
            record={'package_id':p['package_id'],'action_id':j['action_id'],'asset_id':'asset_'+uuid4().hex,
                'asset_version':len(versions)+1,'design_id':p['design_id'],'design_version':p['design_version'],
                'template_id':p['template_id'],'template_version':p['template_version'],'production_route':a['production'],
                'prompt_id':metadata['prompt_id'],'job_id':jid,'model_id':'h3_ref2va_int8' if a['production']=='video' else 'zimage_turbo',
                'artifact_path':binding,'artifact_sha256':match[0]['sha256'],'files':records,'dimensions':[media['width'],media['height']],
                'frame_count':a['target_frames'],'fps':a['fps'],'loop':a['loop'],'pivot':copy.deepcopy(a['pivot']),
                'anchor':{'ground_baseline':a['ground_baseline']},'review_status':'PENDING_REVIEW','review_receipt':None,
                'metadata':copy.deepcopy(metadata),'created_at':now()}
            versions.append(record);j.update(status='COMPLETED',stage='review',completed_at=now())
            p['status']=package_status(p['contract'],p['actions'])
            reg.event(m,'player_action.pending_review',package_id=p['package_id'],action_id=j['action_id'],asset_id=record['asset_id'])
            return record
        return reg.change(write)

    def review(self,package_id,action_id,*,asset_id,expected_sha,decision,request_id,feedback=''):
        if decision not in ('APPROVED','REJECTED','REVISION_REQUESTED'):raise ValueError('Action review decision')
        if not isinstance(request_id,str) or not 1<=len(request_id)<=120:raise ValueError('Action review ID')
        if not isinstance(feedback,str) or len(feedback)>4000 or (decision=='REVISION_REQUESTED' and not feedback.strip()):raise ValueError('Action review feedback required')
        def write(m):
            p=m['player_action_packages'][package_id];r=p['actions'][action_id][-1]
            if r['asset_id']!=asset_id or digest(r['files'])!=expected_sha:raise ValueError('Stale action version/SHA')
            for f in r['files']:
                if sha(self.registry.root/f['path'])!=f['sha256']:raise ValueError('Action artifact changed')
            payload={'asset_id':asset_id,'package_id':package_id,'action_id':action_id,'expected_sha':expected_sha,'decision':decision,'feedback':feedback}
            if request_id in m['reviews']:
                if m['reviews'][request_id]['request']!=payload:raise ValueError('Action review conflict')
                return m['reviews'][request_id]
            legacy_confirmation=r.get('legacy_source_asset_id') and 'package_id' not in r['review_receipt']['request']
            if r['review_status']!='PENDING_REVIEW' and not legacy_confirmation:raise ValueError('Action already reviewed')
            receipt={'review_id':request_id,'request':payload,'at':now(),'actor':'offline_fixture_reviewer' if p['fixture_only'] else 'local_browser_user',
                     'identity_assurance':'offline fixture' if p['fixture_only'] else 'local prototype UI action; no authenticated account identity asserted','prototype_only':True}
            result=m.get('asset_results',{}).get(r['job_id'])
            if result:result['decision_status']='APPROVED' if decision=='APPROVED' else 'WAITING_USER_DECISION' if decision=='REVISION_REQUESTED' else 'REJECTED'
            m['reviews'][request_id]=receipt;r.update(review_status=decision,review_receipt=receipt)
            p['status']=package_status(p['contract'],p['actions'])
            self.registry.event(m,'player_action.reviewed',package_id=package_id,action_id=action_id,decision=decision)
            return receipt
        return self.registry.change(write)

    def binding_manifest(self, package_id):
        p=self.read(package_id)
        if p['fixture_only']:raise ValueError('Offline fixture cannot bind a real game')
        if package_status(p['contract'],p['actions'])!='APPROVED':raise ValueError('All required actions need independent approval')
        m=self.registry.read()
        for asset_id in [p['reference_asset_id']]+[v[-1]['legacy_source_asset_id'] for v in p['actions'].values() if v[-1].get('legacy_source_asset_id')]:
            found=[a for a in m['assets']['playerRun'] if a['asset_id']==asset_id]
            if len(found)!=1 or found[0]['review_status']!='APPROVED':raise ValueError('Legacy source approval changed')
            self.registry.verify_asset(found[0])
        for versions in p['actions'].values():
            record=versions[-1];job=m['jobs'].get(record['job_id'],{});override=job.get('reference_override')
            if override:
                ref=next(a for a in m['assets']['playerRun'] if a['asset_id']==override['asset_id'])
                if ref['review_status']!='APPROVED' or m['reviews'][override['review_id']]['request']['decision']!='APPROVED':raise ValueError('Replacement reference approval changed')
                self.registry.verify_asset(ref)
                if sha(self.registry.root/override['file']['path'])!=override['file']['sha256']:raise ValueError('Replacement reference SHA changed')
        return {'package_id':package_id,'contract_sha256':p['contract_sha256'],
                'actions':{a:copy.deepcopy(v[-1]) for a,v in p['actions'].items()}}
