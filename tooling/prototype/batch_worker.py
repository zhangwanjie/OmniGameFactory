from app import deployment
"""Finite five-child Qwen/H3 batch. No execution on import or automatic replay."""
from dataclasses import asdict
import copy
import json
import os
from pathlib import Path
import re
import shutil

from worker import Q,Z,H
from video import VideoBackend
from live_backend import LiveBackend,ROOTS
from serial_backend import SerialBackend
from resident_pair import ResidentPair,ResidentQAdapter
from app.prototype.registry import PrototypeRegistry,atomic,sha,digest as canonical_digest,now
from app.prototype.workspace_activity import observed_inference, observe
from app.prototype.image_lab_batches import ORDER,batch_action,verify_snapshot,batch_order
from app.prototype.image_lab_contract import character_input
from app.prototype.image_lab_actions import safe_file
from app.prototype.asset_results import quality_video,quality_frames
from app.prototype.player_actions_v1.core import validate_contract
from app.prototype.player_actions_v1.prompt import validate_video_presentation
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock,LeaseManager
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import H3LifecycleAdapter,ZImageLifecycleAdapter,DiagnosticPermit,digest
from app.core.config import QWEN_SAMPLING
from app.pilot.character import strict_json
from player_actions_v1.worker import action_graph,process_frames


def action_spec(key,template_root,*,resolution_scale=1):
    c=json.loads((template_root/'tooling/prototype/player_actions_v1/contract.json').read_bytes())
    aid=batch_action(key);a=copy.deepcopy(next(a for a in c['actions'] if a['action_id']==aid))
    a.update(production='video',reference_required=True);a.pop('reuse_slot',None)
    if aid=='run':a['motion']='One complete character actively running in place facing right in dynamic motion. Vigorous continuous in-place running cycle; never standing still or stationary; no travel, attacks, new equipment or camera motion. Keep all limbs, wings and tails safely inside canvas with generous green margins.'
    if aid=='jump':a['motion']='Stationary airborne hold or hover pose. Describe a stationary aerial hover or airborne hold with zero vertical movement. Keep the exact body, head, limb and equipment pose, position and scale of the actual supplied Run middle frame unchanged. Only existing hair and clothes flutter backward to the left. No takeoff, rising, falling, landing, limb cycling or new accessories.'
    if aid=='shoot':a['motion']='One character holding only its exact existing reference weapon, in a stable readable aiming/firing pose facing right. Do not add or replace equipment. Extract one transparent pose from the resulting video.'
    if key=='enemy_run':a.update(frame_width=48,frame_height=48,ground_baseline=46)
    from app.prototype.media import scaled_action
    a=scaled_action(a,resolution_scale)
    c['actions']=[a];validate_contract(c);return a


def prompt_messages(t,key,spec):
    role='enemy' if key=='enemy_run' else 'player';s=t['selection'][role]
    recipe=({'kind':'run_middle_frame','source_child':'player_run','zero_based_index':11,
             'binding_stage':'host binds actual frame after Run completes'} if key=='player_airborne'
            else {'kind':'frozen_reference_image','sha256':s['file']['sha256']})
    return [{'role':'system','content':'Write one concise English H3 reference-to-video prompt. Return only JSON with exactly one prompt string. Preserve supplied identity, colors, clothing and existing equipment. For run actions, describe active continuous in-place running animation, never standing still or stationary. For jump or airborne actions, describe a stationary airborne hold or hover pose, and NEVER use the words "jump", "jumping", or "mid-jump". Maintain zoomed-out scale with wide green padding on all sides so tails, wings and limbs stay safely inside without edge clipping. No code or markdown. Follow the host motion contract; do not invent missing hair, garments or weapons.'},
            {'role':'user','content':json.dumps({'temporary_character_requirements':s['design']['requirements'],
                'design_sha256':s['design_sha256'],'reference_recipe':recipe,'action':batch_action(key),'motion':spec['motion'],
                'presentation_feedback':t['children'][key].get('presentation_feedback',''),
                'camera':'One complete figure facing right; locked side camera, zoomed-out medium-wide shot with generous green margins on all four sides. Scale figure down to occupy at most 55 percent of canvas height and width, keeping all wings, tails, limbs and equipment completely inside without touching any frame boundary; uniform solid green background, no other figures, text, cuts or ground shadows.'},ensure_ascii=False,sort_keys=True)}]


class BatchH3Adapter(H3LifecycleAdapter):
    def arm(self,context,payload,key,receipt):
        self.guard(context)
        if key not in ORDER or not receipt.is_file():raise RuntimeError('Unregistered H3 batch child')
        value=json.loads(receipt.read_bytes())
        if value['payload_sha256']!=digest(payload) or value['operation_id']!=context.operation_id or value['child']!=key:
            raise RuntimeError('H3 batch receipt mismatch')
        if key in getattr(self,'used',set()):raise RuntimeError('H3 child already consumed')
        self.armed=(key,digest(payload),sha(receipt));self.target=self.backend.targets[H]

    def submit(self,context,payload):
        self.guard(context,'submit');armed=getattr(self,'armed',None);self.armed=None
        if armed is None or armed[1]!=digest(payload) or self.backend.child!=armed[0]:raise RuntimeError('Unarmed H3 batch submission')
        self.used=getattr(self,'used',set());self.used.add(armed[0])
        self.submission_started=True
        result=self.backend.infer(self.target,payload,lambda:self.guard(context),context=context)
        if not result.get('artifact_verified') or not result.get('components_verified'):raise RuntimeError('H3 component/artifact evidence incomplete')
        self.loaded_receipt=result;self.loaded_state=True;return result


class BatchBackend(VideoBackend):
    child=None
    def inference_key(self,key,context):
        if self.child not in ORDER or key not in (Q,H):raise RuntimeError('Unregistered batch transport')
        return (key,context.operation_id,self.child)

    def tokenize_prompt(self,payload):
        if self.child not in ORDER:raise RuntimeError('Batch child not selected')
        parent=self.out;self.out=self.batch_root/'data/jobs'/self.jobs[self.child]/'evidence'/Q
        self.out.mkdir(parents=True,exist_ok=True)
        try:
            return super().tokenize_prompt(payload)
        finally:
            self.out=parent

    def component_execution_valid(self,target,loaders,ancestors,required):
        if target.model_key!=H:return super().component_execution_valid(target,loaders,ancestors,required)
        names={Path(v).name for item in loaders for v in item['inputs'].values() if isinstance(v,str)}
        if len(loaders)!=5 or not required<=names or not all(x['node_id'] in ancestors for x in loaders):return False
        identity=self.identify(target)
        signature=digest([{k:x[k] for k in ('node_id','class_type','inputs')} for x in loaders])
        weights=[(str(p),tuple(v)) for p,v in self.weight_identity[H]]
        for p,expected in self.weight_identity[H]:
            stat=p.stat()
            if (stat.st_size,stat.st_mtime_ns,stat.st_ino)!=expected:raise RuntimeError('H3 weights changed during batch')
        prior=getattr(self,'component_anchor',None)
        if prior is None:
            if any(x['cached'] for x in loaders):return False
            self.component_anchor={'identity':identity,'config':target.config_sha256,'loaders':signature,'weights':weights}
        elif prior!={'identity':identity,'config':target.config_sha256,'loaders':signature,'weights':weights}:
            raise RuntimeError('Cached H3 component identity changed')
        for record in getattr(self,'component_proofs',[]):
            if sha(Path(record['path']))!=record['sha256']:raise RuntimeError('H3 component proof altered')
        if prior is not None and not getattr(self,'component_proofs',[]):return False
        return True

    @observed_inference
    def infer(self,target,payload,pulse,*,context):
        if self.child not in ORDER:raise RuntimeError('Batch child not selected')
        parent=self.out;self.out=self.batch_root/'data/jobs'/self.jobs[self.child]/'evidence'/target.model_key
        self.out.mkdir(parents=True,exist_ok=True)
        try:
            if target.model_key==Q:
                if payload!=self.active_payload:raise RuntimeError('Tokenizer/payload mismatch')
                result=LiveBackend.infer(self,target,payload,pulse,context=context)
                raw=json.loads((self.out/('response-'+Q+'-'+context.stage_id+'.json')).read_bytes())
                if raw.get('model')!=payload['model'] or result['usage']['prompt_tokens']!=self.token_receipt.input_tokens:
                    raise RuntimeError('Qwen model/tokenizer identity mismatch')
                if not 0<result['usage']['completion_tokens']<=payload['max_tokens']:raise RuntimeError('Qwen output budget mismatch')
            else:
                result=SerialBackend.infer(self,target,payload,pulse,context=context)
                receipt=self.out/'component-receipt.json'
                proof={'child':self.child,'payload_sha256':digest(payload),'parent_operation_id':context.operation_id,
                       'anchor':self.component_anchor,'component_execution':result['component_execution'],
                       'previous':copy.deepcopy(getattr(self,'component_proofs',[])),
                       'evidence_level':'observed_fresh_load' if not any(x['cached'] for x in result['component_execution']) else 'observed_same_process_cache_reuse'}
                atomic(receipt,proof);self.component_proofs=getattr(self,'component_proofs',[])+[{'path':str(receipt),'sha256':sha(receipt)}]
                result['component_receipt']=self.component_proofs[-1]
            return result
        finally:self.out=parent


def consume(path,context,payload,key):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf8') as f:
        json.dump({'operation_id':context.operation_id,'child':key,'payload_sha256':digest(payload),'automatic_retries':0},f)
        f.flush();os.fsync(f.fileno())


def submit_armed_child(manager, lease, graph, key, receipt):
    # arm() performs a manager pulse which can renew the same operation.
    # Resolve its current receipt, preserving strict foreign-operation fencing.
    manager.adapters[H].arm(lease, graph, key, receipt)
    return manager.submit(manager.current_operation(lease), graph)


def run_batch(store,t,*,backend_factory=BatchBackend,manager_factory=ModelManager,pair_factory=ResidentPair,restorer=None):
    root=store.root(t['batch_id']);reg=PrototypeRegistry(root/'data');verify_snapshot(reg,t)
    factory=Path(__file__).resolve().parents[2]
    resolution_scale=t.get('sprite_resolution_scale',1)
    order=batch_order(t);specs={k:action_spec(k,factory,resolution_scale=resolution_scale) for k in order}
    pending=[k for k in order if t['children'][k]['status']!='COMPLETED']
    b=backend_factory(root/'evidence',character_input(t['selection']['player']['design'],reg.read()['project_id']))
    b.batch_root=root;b.jobs={k:v['job_id'] for k,v in t['children'].items()}
    manager=None;pair=None;cleanup_failed=False;restored=False;current=None
    def save():atomic(root/'ticket.json',t)
    def state(key,status,stage,**details):
        child=t['children'][key];child.update(status=status,stage=stage,**details)
        def update(m):
            m['jobs'][child['job_id']].update(status=status,stage=stage,**details)
            reg.event(m,'lab_batch.child_state',job_id=child['job_id'],status=status,stage=stage)
        reg.change(update);save()
    try:
        from app.prototype.workspace_flows import reset_requested
        def check_reset():
            if reset_requested(store.lab.root,t.get('workspace_flow_id')):
                raise RuntimeError('Workspace reset requested; remaining generation cancelled')
        check_reset()
        targets=b.capture();b.start_sampling();b.verify_weights();original=copy.deepcopy(b.workloads[H])
        shared=deployment.lifecycle_dir()
        adapters={Q:ResidentQAdapter(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:BatchH3Adapter(targets[H],b)}
        # Tests inject a manager without constructing a real host lease manager.
        leases=LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json') if manager_factory is ModelManager else None
        manager=manager_factory(candidate_registry(),leases,ResourceMonitor(psi_policy='observe'),adapters)
        pair=pair_factory(manager,b,root,t['batch_id']);pair.open()
        for key in pending:
            check_reset()
            current=key;b.child=key;child=t['children'][key];state(key,'RUNNING','qwen_prompt')
            payload={'model':'Qwen3-Coder-30B-A3B-Instruct-FP8','messages':prompt_messages(t,key,specs[key]),**QWEN_SAMPLING,'max_tokens':768,'stream':False}
            path=reg.root/'jobs'/child['job_id'];atomic(path/'qwen-request.json',payload)
            # ResidentPair counts and consumes before the real generation transport.
            result=pair.submit(Q,payload,key+'_prompt');child['qwen_calls']=1
            atomic(path/'qwen-response.json',result);v=strict_json(result['text'])
            if set(v)!={'prompt'}:raise ValueError('Batch video prompt schema')
            prompt_str = v['prompt']
            from app.prototype.prompt_normalization import normalize_visual
            adapted=normalize_visual(prompt_str,batch_action(key))
            atomic(path/'video-prompt-normalization.json',adapted)
            prompt_str=adapted['normalized']
            validate_video_presentation(prompt_str, action_id=batch_action(key))
            child['video_prompt'] = prompt_str
            child['token_receipt']=b.token_receipt.manifest();state(key,'RUNNING','waiting_h3')
        check_reset()
        current=None;t['stage']='release_pair_for_h3';save();pair.release_for_h3()
        check_reset()
        stage=t['batch_id']+'_h3';first_key=pending[0]
        first=t['children']['player_run']['middle_frame'] if first_key=='player_airborne' else t['selection']['enemy' if first_key=='enemy_run' else 'player']['file']
        first_ref=ROOTS[H]/'input'/('lab-'+t['batch_id']+'-player_run.png');shutil.copyfile(safe_file(reg.root,first),first_ref)
        first_graph=action_graph(original,first_ref.name,t['children'][first_key]['video_prompt'],t['batch_id']+'-'+first_key,lab_scope=True)
        # Loading permit is separate from the five immutable submission receipts.
        target=b.freeze_workload(H,first_graph,'batch-h3-profile');manager.adapters[H].target=target
        ready=manager.acquire_model(H,stage_id=stage,lease_owner='image-lab-batch',memory=b.resources(),diagnostic=DiagnosticPermit(target,stage,root/'load-attempt'))
        if ready.status!='ready':raise RuntimeError('H3 batch load failed: '+ready.reason)
        for key in pending:
            check_reset()
            current=key;b.child=key;child=t['children'][key];spec=specs[key]
            verify_snapshot(reg,t)
            reference=t['children']['player_run']['middle_frame'] if key=='player_airborne' else t['selection']['enemy' if key=='enemy_run' else 'player']['file']
            ref=safe_file(reg.root,reference)
            refpath=ROOTS[H]/'input'/('lab-'+t['batch_id']+'-'+key+'.png');shutil.copyfile(ref,refpath)
            if sha(refpath)!=reference['sha256']:raise RuntimeError('Reference copy changed')
            graph=action_graph(original,refpath.name,child['video_prompt'],t['batch_id']+'-'+key,lab_scope=True)
            path=reg.root/'jobs'/child['job_id'];atomic(path/'h3-request.json',graph);child['reference']=reference
            if key=='player_airborne':child['source_run']={'job_id':t['children']['player_run']['job_id'],'video':t['children']['player_run']['video'],'frame':reference,'frame_index':11}
            target=b.freeze_workload(H,graph,'batch-'+key);manager.adapters[H].target=target
            lease=manager.current_operation(manager._active);receipt=path/'h3-consumed.json';consume(receipt,lease,graph,key)
            child['h3_calls']=1;state(key,'RUNNING','h3_video')
            value=submit_armed_child(manager,lease,graph,key,receipt);atomic(path/'h3-response.json',value)
            dest=reg.root/'assets/batch'/key;dest.mkdir(parents=True,exist_ok=False)
            video=dest/'action.mp4';shutil.copyfile(value['path'],video)
            child['files']=[file_record(reg,video)];child['video']=child['files'][0];state(key,'RUNNING','postprocess')
            with observe(root/'evidence', 'tester', '视频与精灵图检查中'):
                checks=quality_video(video,b.command)
                if any(x.get('passed') is False and x.get('check') in ('video_decode','video_profile') for x in checks):
                    raise ValueError('Video decode/profile failure')
                frames=[]
                indices=([round(i*21/8) for i in range(9)] if t.get('asset_contract_version')==2 and key!='player_shoot' else [0,3,6,9,12,15,18,21])
                for n,index in enumerate(indices):
                    p=dest/f'raw-{n:02}.png';b.command(['ffmpeg','-v','error','-i',str(video),'-vf',f'select=eq(n\\,{index})','-frames:v','1',str(p)],timeout=30);frames.append(p)
                frame_checks=quality_frames(frames);checks+=frame_checks
                failed=[c for c in checks if c.get('passed') is False]
                quality_warning=None
                if failed:
                    details='; '.join(f"{c['check']}"+(f"(frame {c['frame']})" if 'frame' in c else '')+f": {c.get('reason') or c.get('observed')}" for c in failed)
                    quality_warning=f'Quality warning: {details}'
                binding,metadata=process_frames(frames,dest/'sheet.png',spec,grid=t.get('asset_contract_version')==2 and key!='player_shoot')
                metadata.update(frame_indices=indices,sprite_resolution_scale=resolution_scale,source_video_sha256=sha(video))
                atomic(dest/'sprite.json',metadata)
                if key=='player_run':
                    mid=dest/'middle.png';b.command(['ffmpeg','-v','error','-i',str(video),'-vf','select=eq(n\\,11)','-frames:v','1',str(mid)],timeout=30)
                    mid_checks=quality_frames([mid])
                    if any(x.get('reason')=='Blank character frame (no foreground detected)' for x in mid_checks):
                        raise ValueError('Run middle frame completely blank')
                    child['middle_frame']=file_record(reg,mid)
                child.update(binding=file_record(reg,binding),sprite=metadata,quality_checks=checks,quality_passed=(len(failed)==0),
                             quality_warning=quality_warning,
                             files=[file_record(reg,p) for p in sorted(dest.iterdir()) if p.is_file()],
                             review_status='PENDING_REVIEW' if not failed else 'NEEDS_ATTENTION')
            state(key,'COMPLETED','completed' if not failed else 'completed_with_warnings')
        t['status']='COMPLETED';t['stage']='release_h3';save()
    except Exception as e:
        # A consumed call without a durable response is unknown, never retryable.
        unknown=False
        if current:
            child=t['children'][current];path=reg.root/'jobs'/child['job_id']
            hunknown=(path/'h3-consumed.json').exists() and not (path/'h3-response.json').exists()
            qunknown=(root/'residency-attempts'/(current+'_prompt-consumed.json')).exists() and not (path/'qwen-response.json').exists()
            if (root/'residency-attempts'/(current+'_prompt-consumed.json')).exists():child['qwen_calls']=1
            unknown=hunknown or qunknown
            # Retain physical partial media even when transport/component verification failed.
            records={f['path']:f for f in child.get('files',[])}
            for p in path.rglob('*'):
                if p.is_file() and p.suffix.lower() in ('.mp4','.png') and p.resolve().is_relative_to(reg.root):
                    f=file_record(reg,p);records[f['path']]=f
            child['files']=list(records.values())
            state(current,'OUTCOME_UNKNOWN' if unknown else 'FAILED','stopped',error=type(e).__name__+': '+str(e))
        t.update(status='OUTCOME_UNKNOWN' if unknown else 'FAILED',error=type(e).__name__+': '+str(e))
        for key in pending:
            if t['children'][key]['status'] in ('QUEUED','RUNNING'):state(key,'CANCELLED','batch_stopped')
        save()
    finally:
        try:
            if pair is not None and not pair.closed:
                pair.close(False);restored=pair.receipt is not None
            elif manager and manager._active:
                t['stage']='release_h3';save()
                result=manager.release_model(manager.current_operation(manager._active,cleanup=True))
                if result.status!='released':raise RuntimeError('H3 release not verified: '+result.reason)
            if not restored and manager and manager._active is None:
                from restore import run as restore
                restore=restorer or restore
                t['stage']='restore_qwen';save();restored=restore(reg.root,verify_zimage=False)
        except Exception as e:cleanup_failed=True;t['cleanup_error']=str(e)
        if manager:manager.close()
        b.close();t['services_restored']=restored and not cleanup_failed;t['finished_at']=__import__('time').time()
        if not t['services_restored']:t['status']='RESOURCE_RECOVERY_FAILED';store.lab.halt('Batch service restoration failed')
        if t['status']=='OUTCOME_UNKNOWN':store.lab.halt('Unknown batch model outcome')
        t['stage']='finished' if t['services_restored'] else 'resource_recovery_failed';save()


def file_record(reg,p):return {'path':p.relative_to(reg.root).as_posix(),'sha256':sha(p),'bytes':p.stat().st_size}
