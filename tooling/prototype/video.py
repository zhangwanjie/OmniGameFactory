from app import deployment
"""Approved-reference-only H3 pipeline over the existing five-component graph."""
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import sys
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'tooling/prototype'),str(ROOT/'tooling/model-lifecycle')]
from worker import PrototypeBackend,character_from_v5,Q,Z,H
from live_backend import LiveBackend,ROOTS
from serial_backend import SerialBackend
from app.prototype.registry import atomic,sha
from app.prototype.workspace_activity import observed_inference, observe
from app.prototype.asset_results import AssetResults, retained_files, quality_images, quality_frames, quality_video, token_metadata
from app.prototype.media import sprites_from_frames
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock,LeaseManager,ModelLease
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import QwenLifecycleAdapter,ZImageLifecycleAdapter,H3LifecycleAdapter,DiagnosticPermit,digest
from app.core.config import QWEN_SAMPLING
from app.pilot.character import strict_json
from resident_pair import ResidentPair,ResidentQAdapter


def prepare_graph(original,reference_name,prompt,namespace):
    payload=json.loads(json.dumps(original));g=payload['prompt']
    nodes=[n for n in g.values() if n['class_type']=='LoadImage'];motion=[n for n in g.values() if n['class_type']=='MiniMaxH3ReferenceToVideo']
    if len(nodes)!=1 or len(motion)!=1:raise ValueError('Verified H3 graph roles changed')
    if Path(reference_name).name!=reference_name or not reference_name.endswith('.png'):raise ValueError('Invalid reference filename')
    params=motion[0]['inputs']
    if (params['width'],params['height'],params['length'])!=(320,320,22):raise ValueError('H3 video settings drift')
    steps=[n['inputs']['steps'] for n in g.values() if n['class_type']=='BasicScheduler']
    if steps!=[4]:raise ValueError('Turbo steps changed')
    nodes[0]['inputs']['image']=reference_name
    params['prompt']='Use <Picture 1> as exact reference. One complete character, fixed side camera, running in place facing right, solid green chroma background, no other figures, no cuts. '+prompt
    for n in g.values():
        if n['class_type']=='SaveVideo':n['inputs']['filename_prefix']='prototype/'+namespace+'/run'
    payload['client_id']='ogf-prototype-'+namespace
    return payload


def approved_reference(reg,aid,*,video_revision=False,source_job_id=None,approved_override=None):
    m=reg.read();found=[a for vs in m['assets'].values() for a in vs if a['asset_id']==aid]
    if len(found)!=1:raise ValueError('Unknown reference asset')
    a=found[0]
    historical=bool(approved_override)
    if approved_override and (approved_override['asset_id']!=aid or m['reviews'][approved_override['review_id']]['request']['asset_id']!=aid or m['reviews'][approved_override['review_id']]['request']['decision']!='APPROVED'):raise ValueError('Replacement reference approval mismatch')
    if source_job_id is not None:
        source=m['jobs'][source_job_id]
        if source.get('parent')!=aid or source['status'] not in ('FAILED','COMPLETED'):raise ValueError('Regeneration reference source mismatch')
        historical=True
    if video_revision:
        if a!=m['assets'][a['slot']][-1] or a['review_status']!='REVISION_REQUESTED' or not a['metadata'].get('binding_ready'):
            raise ValueError('Revision must bind the latest reviewed video/sprite')
        source=a['metadata'].get('reference_asset_id');rid=a['metadata'].get('reference_approval_id')
        receipt=m['reviews'].get(rid,{})
        if receipt.get('request',{}).get('asset_id')!=source or receipt['request']['decision']!='APPROVED':raise ValueError('Historical reference approval missing')
        refs=[x for x in m['assets'][a['slot']] if x['asset_id']==source]
        if len(refs)!=1:raise ValueError('Historical reference missing')
        reg.verify_asset(a);a=refs[0];historical=True
    if a['metadata'].get('fixture_only'):raise ValueError('Fixture reference is forbidden')
    generation=a['metadata'].get('generation',{})
    if generation.get('evidence_level')!='observed_real' or generation.get('components_verified') is not True:
        raise ValueError('Real image generation provenance required')
    if a['slot'] not in ('playerRun','enemyBasic') or a['review_status']!='APPROVED':raise ValueError('User approval of reference required')
    if (not historical and a!=m['assets'][a['slot']][-1]) or a['metadata'].get('binding_ready'):raise ValueError('Reference version stale or already a final sprite')
    reg.verify_asset(a)
    reviews=[r for r in m['reviews'].values() if r['request']['asset_id']==aid and r['request']['decision']=='APPROVED']
    if len(reviews)!=1:raise ValueError('Reference review receipt missing')
    candidates=[f for f in a['files'] if f['path'].endswith('character_sheet.png')]
    if not candidates:candidates=[f for f in a['files'] if f['path'].endswith('portrait.png')]
    if len(candidates)!=1:raise ValueError('Reference file ambiguous')
    return a,candidates[0],reviews[0]['review_id']


def video_messages(reg,a):
    from app.prototype.image_lab_contract import load_contract,character_input
    lab=load_contract(reg,'enemy' if a['slot']=='enemyBasic' else 'player')
    d=json.loads((reg.root/'design/game_design_v5.json').read_bytes())
    return [{'role':'system','content':'Write one English MiniMax H3 reference-to-video prompt. Return only JSON with exactly one string field prompt. Preserve every supplied identity, costume, color and equipment constraint. No code or markdown.'},
        {'role':'user','content':json.dumps({'template':'prototype-run-video-1','slot':a['slot'],
        'visual_brief':character_input(lab,reg.read()['project_id']) if lab else d['content']['asset_requirements'][a['slot']]['visual_brief'],
        'motion':'one full-body character facing right, running in place, continuous readable run cycle, stable proportions',
        'camera':'locked orthographic side view, no pan, zoom, cuts or shake',
        'background':'flat uniform chroma green, no ground shadows, props, other characters, text or scene',
        'reference_asset_id':a['asset_id'],'requirements':'Use <Picture 1> as the exact identity reference. If it is a character sheet, animate only one character, not multiple views. Do not add attacks, injury or death animations.'},ensure_ascii=False,sort_keys=True)}]


class VideoBackend(PrototypeBackend):
    def command(self,argv,**kwargs):return LiveBackend.command(self,argv,**kwargs)
    def start(self,target,pulse):
        if target.model_key!=H:return super().start(target,pulse)
        for k in (Q,Z):
            if self.identify(self.targets[k]) or not self.port_closed(self.targets[k].port):raise RuntimeError('Conflicting service not released')
        return LiveBackend.start(self,target,pulse)
    @observed_inference
    def infer(self,target,payload,pulse,*,context):
        if target.model_key==H:return SerialBackend.infer(self,target,payload,pulse,context=context)
        return super().infer(target,payload,pulse,context=context)


def run_video(reg,jid,*,resident_pair=False,frame_scale=1):
    from app.prototype.media import game_frame_size
    game_frame_size('playerRun',frame_scale)
    job=reg.read()['jobs'][jid]
    if job['status']!='QUEUED' or job.get('purpose') not in ('video','video_revision','video_transport_recovery'):raise ValueError('Video Job consumed or wrong purpose')
    results=AssetResults(reg)
    a,reference,review_id=approved_reference(reg,job['parent'],video_revision=job.get('purpose')=='video_revision',source_job_id=None if job.get('reference_override') else job.get('source_job_id'),approved_override=job.get('reference_override'))
    run=reg.root/'jobs'/jid;run.mkdir(parents=True,exist_ok=False);reg.job_state(jid,'RUNNING','video_preflight')
    from app.prototype.image_lab_contract import load_contract,character_input
    lab=load_contract(reg,'enemy' if a['slot']=='enemyBasic' else 'player')
    b=VideoBackend(run/'evidence',character_input(lab,reg.read()['project_id']) if lab else character_from_v5(reg));m=None;pair=None;result={'passed':False,'job_id':jid,'prototype_only':True}
    def release():
        r=m.release_model(m.current_operation(m._active,cleanup=True))
        if r.status!='released':raise RuntimeError('Release unverified: '+r.reason)
        return asdict(r)
    def invoke(key,payload,label):
        payload,cached=results.replay(job,key,label,payload)
        atomic(reg.root/'prompts'/(jid+'-effective-'+label+'.json'),payload)
        if cached is not None:return cached
        results.begin(jid,key,label,payload)
        if pair is not None and not pair.closed:
            if key==Q:
                reg.job_state(jid,'RUNNING','resident_'+label)
                output=pair.submit(key,payload,label);results.finish_stage(jid,label,output);return output
            if key==H:
                reg.job_state(jid,'RUNNING','release_pair_for_h3')
                pair.release_for_h3()
        if key==H:
            for node in payload['prompt'].values():
                if node['class_type']=='LoadImage' and sha(ROOTS[H]/'input'/node['inputs']['image'])!=reference['sha256']:raise ValueError('Replay reference SHA mismatch')
        t=b.freeze_workload(key,payload,label);m.adapters[key].target=t;stage=jid+'_'+label
        reg.job_state(jid,'RUNNING',label);b.phase='loading_'+key
        acquired=m.acquire_model(key,stage_id=stage,lease_owner='prototype-video',memory=b.resources(),diagnostic=DiagnosticPermit(t,stage,run/'attempts'))
        if acquired.status!='ready':raise RuntimeError('Model acquire failed: '+acquired.reason)
        lease=m.current_operation(acquired.lease)
        if key==Q:b.tokenize_prompt(payload)
        # Immutable attempt marker is created before submit. Existing marker rejects rerun.
        with (run/(label+'-consumed.json')).open('x') as f:json.dump({'payload_sha256':digest(payload),'lease':asdict(lease)},f);f.flush();__import__('os').fsync(f.fileno())
        b.phase='inference_'+key;output=m.submit(lease,payload);results.finish_stage(jid,label,output);b.phase='release_'+key;result[label+'_release']=release();return output
    try:
        targets=b.capture();b.start_sampling();b.verify_weights()
        shared=deployment.lifecycle_dir()
        m=ModelManager(candidate_registry(),LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json'),ResourceMonitor(psi_policy='observe'),
            {Q:(ResidentQAdapter if resident_pair else QwenLifecycleAdapter)(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:H3LifecycleAdapter(targets[H],b)})
        if resident_pair:
            pair=ResidentPair(m,b,run,jid);pair.open()
        else:
            state=m.leases._read()
            if state['active']:
                old=ModelLease(**state['active']);t=targets[old.model_key]
                r=m.recover_existing_ready(old,b.identify(t),successor=(jid+'_drain','prototype-video'))
                if r.status!='ready':raise RuntimeError('Resident recovery failed')
                result['resident_release']=release()
            for k,t in targets.items():
                if b.identify(t):m.adopt_for_drain(k,stage_id=jid+'_drain_'+k,lease_owner='prototype-video');release()
            if m.reconcile().status!='reconciled':raise RuntimeError('Global reconciliation failed')
        if job.get('purpose')=='video_transport_recovery':
            from recover_video_transport import load_saved_prompt
            q=load_saved_prompt(reg,job['source_failed_job']);v=strict_json(q['text'])
            atomic(reg.root/'prompts'/(jid+'-reused-video-prompt.json'),q)
            result['new_qwen_calls']=0
        else:
            payload={'model':'Qwen3-Coder-30B-A3B-Instruct-FP8','messages':video_messages(reg,a),**QWEN_SAMPLING,'max_tokens':768,'stream':False}
            if job.get('feedback'):
                parent=next(x for vs in reg.read()['assets'].values() for x in vs if x['asset_id']==job['parent'])
                payload['messages'].append({'role':'user','content':json.dumps({'revision_feedback':job['feedback'],'previous_video_prompt':parent['metadata']['prompts'],
                    'limits':'Change only permitted run presentation. Preserve V5 identity, costume, colors, fixed camera, green background and run-only animation.'},ensure_ascii=False)})
            atomic(reg.root/'prompts'/(jid+'-video-request.json'),payload)
            q=invoke(Q,payload,'video_prompt');v=strict_json(q['text']);result['new_qwen_calls']=1
        if set(v)!={'prompt'} or not isinstance(v['prompt'],str) or not 1<=len(v['prompt'])<=6000:raise ValueError('Video prompt schema')
        # Copy an approved source byte-for-byte. No guessed panel crop or new reference image.
        ref=ROOTS[H]/'input'/('prototype-'+jid+'.png');ref.write_bytes((reg.root/reference['path']).read_bytes())
        if sha(ref)!=reference['sha256']:raise ValueError('Reference copy SHA')
        payload=prepare_graph(b.workloads[H],ref.name,v['prompt'],jid)
        atomic(reg.root/'prompts'/(jid+'-h3-frozen.json'),payload)
        h=invoke(H,payload,'video')
        dest=reg.root/'assets'/('player' if a['slot']=='playerRun' else 'enemies')/jid;dest.mkdir(parents=True)
        video=dest/'run.mp4';shutil.copy2(h['path'],video)
        with observe(run/'evidence', 'tester', '视频与精灵图检查中'):
            video_checks=quality_video(video,b.command);results.quality(jid,video_checks,[video])
            if any(c.get('passed') is False for c in video_checks):raise ValueError('Video decode validation failed')
            frames=[]
            for i,index in enumerate((0,3,6,9,12,15,18,21)):
                frame=dest/f'raw-{i:02}.png';b.command(['ffmpeg','-v','error','-i',str(video),'-vf',f'select=eq(n\\,{index})','-frames:v','1',str(frame)],timeout=30);frames.append(frame)
            checks=video_checks+quality_frames(frames);results.quality(jid,checks,[video]+frames)
            from app.prototype.asset_results import blocking_quality_checks, visual_quality_warnings
            if blocking_quality_checks(checks):raise ValueError('Video technical validation failed')
            sheet=dest/'sheet.png';sprite=sprites_from_frames(frames,sheet,frame_size=game_frame_size(a['slot'],frame_scale),padding=4 if frame_scale=='square120' else 2*frame_scale)
            sprite['sprite_resolution_scale']=frame_scale
            atomic(dest/'sprite.json',{**sprite,'source_video_sha256':sha(video),'frame_indices':[0,3,6,9,12,15,18,21]})
            files=[reg.root/f['path'] for f in a['files']]+[video]+list(dest.glob('*.png'))+[dest/'sprite.json']
            asset=reg.publish(jid,files,{'route':'image_video_sprite_sheet' if a['slot']=='playerRun' else 'video',
              'prompts':v,'qwen':q,'generation':h,'binding_ready':True,'binding_file':sheet.relative_to(reg.root).as_posix(),
              'reference_asset_id':a['asset_id'],'reference_approval_id':review_id,'reference_sha256':reference['sha256'],
              'sprite':sprite,'preview_kind':'video_and_sprite','quality_status':'PENDING_USER_MOTION_REVIEW',
              'quality_warnings':visual_quality_warnings(checks),'program_quality_passed':not visual_quality_warnings(checks),
              **({'test_only':True,'binding_ready':False,'image_lab_design_sha256':digest(lab)} if lab else {})})
            results.published(jid,asset['asset_id'])
            result.update(passed=True,asset=asset)
    except Exception as e:
        result['error']=type(e).__name__+': '+str(e)
        if pair is not None and not pair.closed:
            try:result['residency']=pair.close(False)
            except Exception as cleanup:result['cleanup_error']=str(cleanup)
        elif m and m._active:
            try:result['failure_release']=release()
            except Exception as cleanup:result['cleanup_error']=str(cleanup)
        unknown=(any(x['method']=='POST' and x['path']=='/prompt' for x in b.http) and not (b.out/('history-'+H+'.json')).exists()) or (
            any(x['method']=='POST' and x['path']=='/v1/chat/completions' for x in b.http) and not list(b.out.glob('response-'+Q+'-*.json')))
        results.observe_histories(jid,b.out)
        results.stopped(jid,result['error'],unknown=unknown,paths=retained_files(reg,jid))
        reg.job_state(jid,'OUTCOME_UNKNOWN' if unknown else 'FAILED','stopped',error=result['error'])
    finally:
        if pair is not None and not pair.closed and not result.get('cleanup_error'):
            try:result['residency']=pair.close(result['passed'])
            except Exception as cleanup:result['cleanup_error']=str(cleanup);result['passed']=False
        result['residency_ready']=pair is not None and pair.receipt is not None and not result.get('cleanup_error')
        if m:result['final_lease']=m.leases._read();m.close()
        b.close();result['http_audit']=b.http;atomic(run/'result.json',result)
    return result['passed']
