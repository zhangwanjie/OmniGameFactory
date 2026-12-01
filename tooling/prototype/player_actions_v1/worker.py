from app import deployment
"""Contract-selected action jobs over the existing Qwen/H3 lifecycle adapters."""
import json
import os
from pathlib import Path
import shutil
import sys
from dataclasses import asdict
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'tooling/prototype'),str(ROOT/'tooling/model-lifecycle')]
from video import VideoBackend, Q, Z, H
from app.prototype.registry import atomic,sha
from app.prototype.workspace_activity import observe
from app.prototype.player_actions_v1 import ActionPackages
from app.prototype.player_actions_v1.prompt import prepare_action_messages, validate_action_source, validate_message_envelope, validate_video_presentation
from app.prototype.asset_results import AssetResults, retained_files, quality_images, quality_frames, quality_video, token_metadata
from app.prototype.media import sprites_from_frames
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock,LeaseManager,ModelLease
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import QwenLifecycleAdapter,ZImageLifecycleAdapter,H3LifecycleAdapter,DiagnosticPermit,digest
from app.pilot.character import strict_json
from app.core.config import QWEN_SAMPLING
from live_backend import ROOTS


def action_messages(character_brief,package,action):
    return [{'role':'system','content':'Write one concise English MiniMax H3 reference-to-video prompt. Return only JSON with exactly one string field prompt. Preserve the supplied character identity, outfit, hairstyle, palette and existing weapon. Do not output code, markdown, labels or new equipment.'},
      {'role':'user','content':json.dumps({'visual_brief':character_brief,
       'action':action['action_id'],'motion':action['motion'],'reference_sha256':package['reference_file']['sha256'],
       'composition':'Use <Picture 1> as the exact identity. A character sheet contains multiple views: animate only one full-body figure, side view facing right. Locked camera, stable character scale, uniform green background, no shadows, props, text, cuts or other figures. Do not invent ribbons or accessories absent from the reference.'},ensure_ascii=False,sort_keys=True)}]


def action_graph(original,reference_name,prompt,namespace,*,lab_scope=False):
    if Path(reference_name).name!=reference_name or not reference_name.endswith('.png'):raise ValueError('Reference filename')
    graph=json.loads(json.dumps(original));g=graph['prompt']
    images=[n for n in g.values() if n['class_type']=='LoadImage'];motions=[n for n in g.values() if n['class_type']=='MiniMaxH3ReferenceToVideo']
    if len(images)!=1 or len(motions)!=1:raise ValueError('Verified H3 graph roles changed')
    p=motions[0]['inputs']
    if (p['width'],p['height'],p['length'])!=(320,320,22):raise ValueError('H3 settings drift')
    if [n['inputs']['steps'] for n in g.values() if n['class_type']=='BasicScheduler']!=[4]:raise ValueError('Turbo steps drift')
    images[0]['inputs']['image']=reference_name
    p['prompt']='Use <Picture 1> as the exact character reference. Only one complete figure including the full weapon and both feet. Locked side camera, zoomed-out medium-wide shot, solid green background. Keep the figure centered and stationary inside the central 55 percent of the canvas throughout all frames, with generous green margins on all sides so all wings, tails, and limbs stay safely inside without touching any frame boundary. No horizontal travel, camera tracking, zoom or cropping. '+prompt
    if lab_scope:
        p['prompt']=p['prompt'].replace('including the full weapon and both feet','including all existing equipment and limbs; do not add equipment absent from the reference')
    for n in g.values():
        if n['class_type']=='SaveVideo':n['inputs']['filename_prefix']='prototype/'+namespace+'/action'
    graph['client_id']='ogf-player-action-'+namespace
    return graph


def process_frames(frames,output,action,*,grid=False):
    from PIL import Image
    padding=4 if (action['frame_width'],action['frame_height']) in ((96,120),(96,96),(120,120)) else 2
    output=Path(output);metadata=sprites_from_frames(frames,output,frame_size=(action['frame_width'],action['frame_height']),allow_static=action['output']=='single_png',max_frames=9 if grid else 8,columns=3 if grid else None,padding=padding)
    if action['output']=='single_png':
        # The middle pose is selected before inference; never choose a frame to hide a failed pose.
        selected=len(frames)//2
        with Image.open(output) as sheet:
            w,h=action['frame_width'],action['frame_height'];pose=sheet.crop((selected*w,0,(selected+1)*w,h));pose.save(output.with_name('pose.png'))
            alpha=pose.getchannel('A')
            points=[(x,y) for y in range(max(0,round(h*.3)),min(h,round(h*.65))) for x in range(w) if alpha.getpixel((x,y))>127]
            if not points:raise ValueError('No visible mid-body weapon/arm silhouette')
            xmax=max(x for x,y in points);ys=[y for x,y in points if x==xmax];ymid=sum(ys)/len(ys)
            muzzle={'x':xmax/w,'y':ymid/h,'target_x':.96,'target_y':.47,
                    'method':'rightmost opaque mid-body silhouette estimate; user must check actual gun alignment'}
        binding=output.with_name('pose.png')
    else:binding=output
    return binding,{'columns':metadata['columns'],'rows':metadata['rows'],'frame_width':action['frame_width'],'frame_height':action['frame_height'],'frame_count':len(frames) if grid else action['target_frames'],'fps':action['fps'],'loop':action['loop'],
        'pivot':action['pivot'],'source_bounds':metadata['source_bounds'],'ground_baseline':action['ground_baseline'],
        'frame_indices':[0,3,6,9,12,15,18,21],
        'selected_pose_source_frame':12 if action['output']=='single_png' else None,
        'muzzle_anchor':muzzle if action['output']=='single_png' else None,
        'quality_status':'PENDING_HUMAN_IDENTITY_MOTION_AND_ANCHOR_REVIEW'}


def run_action(reg,jid,*,resident_pair=False):
    store=ActionPackages(reg);job=reg.read()['jobs'][jid]
    if job['status']!='QUEUED' or job['purpose']!='player_action':raise ValueError('Action Job consumed')
    results=AssetResults(reg)
    package=store.read(job['package_id']);action=next(a for a in package['contract']['actions'] if a['action_id']==job['action_id'])
    if package.get('test_only'):
        from app.prototype.image_lab_actions import validate_action_binding
        validate_action_binding(reg,package)
    if job.get('reference_override'):
        import copy
        package=copy.deepcopy(package);package['reference_asset_id']=job['reference_override']['asset_id'];package['reference_file']=job['reference_override']['file']
    if action['production']!='video':raise ValueError('Only the user-authorized H3 action route is enabled')
    run=reg.root/'jobs'/jid;run.mkdir(parents=True,exist_ok=False);store.job_state(jid,'RUNNING','preflight')
    from resident_pair import ResidentPair,ResidentQAdapter
    b=VideoBackend(run/'evidence',package['context']['character_brief']);manager=None;pair=None;result={'passed':False,'job_id':jid,'action_id':action['action_id'],'prototype_only':True}
    def release():
        r=manager.release_model(manager.current_operation(manager._active,cleanup=True))
        if r.status!='released':raise RuntimeError('Model release unverified: '+r.reason)
        return asdict(r)
    def invoke(key,payload,label):
        payload,cached=results.replay(job,key,label,payload)
        if key==Q:validate_message_envelope(payload['messages'])
        if key==H:
            if package.get('test_only'):validate_action_binding(reg,package)
            for node in payload['prompt'].values():
                if node['class_type']=='MiniMaxH3ReferenceToVideo':validate_video_presentation(node['inputs']['prompt'],action_id=action['action_id'])
        atomic(reg.root/'prompts'/(jid+'-effective-'+label+'.json'),payload)
        if cached is not None:return cached
        results.begin(jid,key,label,payload)
        if pair is not None and not pair.closed:
            if key==Q:
                store.job_state(jid,'RUNNING','resident_'+label)
                value=pair.submit(key,payload,label);results.finish_stage(jid,label,value);return value
            if key==H:
                store.job_state(jid,'RUNNING','release_pair_for_h3')
                pair.release_for_h3()
        if key==H:
            for node in payload['prompt'].values():
                if node['class_type']=='LoadImage' and sha(ROOTS[H]/'input'/node['inputs']['image'])!=package['reference_file']['sha256']:raise ValueError('Replay reference SHA mismatch')
        target=b.freeze_workload(key,payload,label);manager.adapters[key].target=target;stage=jid+'_'+label
        store.job_state(jid,'RUNNING',label);b.phase='loading_'+key
        acquired=manager.acquire_model(key,stage_id=stage,lease_owner='player-actions-v1',memory=b.resources(),diagnostic=DiagnosticPermit(target,stage,run/'attempts'))
        if acquired.status!='ready':raise RuntimeError('Acquire failed: '+acquired.reason)
        lease=manager.current_operation(acquired.lease)
        if key==Q:b.tokenize_prompt(payload)
        with (run/(label+'-consumed.json')).open('x') as f:json.dump({'payload_sha256':digest(payload),'lease':asdict(lease)},f);f.flush();os.fsync(f.fileno())
        b.phase='inference_'+key;value=manager.submit(lease,payload);results.finish_stage(jid,label,value);b.phase='release_'+key;result[label+'_release']=release();return value
    try:
        m=reg.read();refs=[a for a in m['assets']['playerRun'] if a['asset_id']==package['reference_asset_id']]
        if len(refs)!=1 or refs[0]['review_status']!='APPROVED':raise ValueError('Reference approval withdrawn')
        reg.verify_asset(refs[0]);ref=package['reference_file']
        if sha(reg.root/ref['path'])!=ref['sha256']:raise ValueError('Reference SHA changed')
        # Pure validation happens before capture, model manager construction,
        # resident draining, weights verification, or any model loading.
        context=package['context']
        if sha(reg.root/context['source_document'])!=context['source_document_sha256']:raise ValueError('Protected player context changed')
        original_messages=action_messages(context['character_brief'],package,action)
        validate_action_source(original_messages,character_brief=context['character_brief'],reference_sha256=ref['sha256'],action=action)
        messages=prepare_action_messages(original_messages,job.get('feedback'),action_id=action['action_id'])
        payload={'model':'Qwen3-Coder-30B-A3B-Instruct-FP8','messages':messages,**QWEN_SAMPLING,'max_tokens':768,'stream':False}
        prompt_path=reg.root/'prompts'/(jid+'-action-request.json');atomic(prompt_path,payload)
        targets=b.capture();b.start_sampling();b.verify_weights();shared=deployment.lifecycle_dir()
        manager=ModelManager(candidate_registry(),LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json'),ResourceMonitor(psi_policy='observe'),
            {Q:(ResidentQAdapter if resident_pair else QwenLifecycleAdapter)(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:H3LifecycleAdapter(targets[H],b)})
        if resident_pair:
            pair=ResidentPair(manager,b,run,jid);pair.open()
        else:
            persisted=manager.leases._read()
            if persisted['active']:
                old=ModelLease(**persisted['active']);r=manager.recover_existing_ready(old,b.identify(targets[old.model_key]),successor=(jid+'_drain','player-actions-v1'))
                if r.status!='ready':raise RuntimeError('Resident recovery failed')
                result['resident_release']=release()
            for key,target in targets.items():
                if b.identify(target):manager.adopt_for_drain(key,stage_id=jid+'_drain_'+key,lease_owner='player-actions-v1');release()
            if manager.reconcile().status!='reconciled':raise RuntimeError('Global reconciliation failed')
        q=invoke(Q,payload,'action_prompt');creative=strict_json(q['text'])
        if set(creative)!={'prompt'} or not isinstance(creative['prompt'],str) or not 1<=len(creative['prompt'])<=6000:raise ValueError('Action prompt schema')
        from app.prototype.prompt_normalization import normalize_visual
        adapted=normalize_visual(creative['prompt'],action['action_id'])
        atomic(run/'video-prompt-normalization.json',adapted)
        creative['prompt']=adapted['normalized']
        validate_video_presentation(creative['prompt'],action_id=action['action_id'])
        refpath=ROOTS[H]/'input'/('player-action-'+jid+'.png');refpath.write_bytes((reg.root/ref['path']).read_bytes())
        if sha(refpath)!=ref['sha256']:raise ValueError('Reference copy changed')
        graph=action_graph(b.workloads[H],refpath.name,creative['prompt'],jid,**({'lab_scope':True} if package.get('test_only') else {}))
        atomic(reg.root/'prompts'/(jid+'-h3-frozen.json'),graph)
        h=invoke(H,graph,'action_video');dest=reg.root/'assets/player/actions'/package['package_id']/action['action_id']/jid;dest.mkdir(parents=True)
        video=dest/'action.mp4';shutil.copy2(h['path'],video);frames=[]
        with observe(run/'evidence', 'tester', '视频与精灵图检查中'):
            video_checks=quality_video(video,b.command);results.quality(jid,video_checks,[video])
            if any(c.get('passed') is False for c in video_checks):raise ValueError('Video decode validation failed')
            for i,index in enumerate((0,3,6,9,12,15,18,21)):
                frame=dest/f'raw-{i:02}.png';b.command(['ffmpeg','-v','error','-i',str(video),'-vf',f'select=eq(n\\,{index})','-frames:v','1',str(frame)],timeout=30);frames.append(frame)
            checks=video_checks+quality_frames(frames);results.quality(jid,checks,[video]+frames)
            from app.prototype.asset_results import blocking_quality_checks, visual_quality_warnings
            if blocking_quality_checks(checks):raise ValueError('Video technical validation failed')
            binding,metadata=process_frames(frames,dest/'sheet.png',action)
            atomic(dest/'sprite.json',{**metadata,'source_video_sha256':sha(video)})
            metadata.update(binding_file=binding.relative_to(reg.root).as_posix(),prompt_id=(reg.root/'prompts'/(jid+'-effective-action_prompt.json')).relative_to(reg.root).as_posix(),
                reference_sha256=ref['sha256'],reference_asset_id=package['reference_asset_id'],generation=h,qwen=q,
                quality_warnings=visual_quality_warnings(checks),program_quality_passed=not visual_quality_warnings(checks),
                token_receipt=token_metadata(b,reg,job),preview_kind='video_and_sprite')
            if package.get('test_only'):
                metadata.update(test_only=True,binding_ready=False,image_lab_design_sha256=package['image_lab_design_sha256'],source_run=package.get('source_run'))
            result.update(passed=True,asset=store.publish(jid,[video]+list(dest.glob('*.png'))+[dest/'sprite.json'],metadata))
            results.published(jid,result['asset']['asset_id'])
    except Exception as error:
        result['error']=type(error).__name__+': '+str(error)
        result['message_preflight_rejected']=manager is None and not b.http and str(error).startswith('ACTION_')
        if pair is not None and not pair.closed:
            try:result['residency']=pair.close(False)
            except Exception as cleanup:result['cleanup_error']=str(cleanup)
        elif manager and manager._active:
            try:result['failure_release']=release()
            except Exception as cleanup:result['cleanup_error']=str(cleanup)
        unknown=(any(x['method']=='POST' and x['path']=='/prompt' for x in b.http) and not (b.out/('history-'+H+'.json')).exists()) or (
            any(x['method']=='POST' and x['path']=='/v1/chat/completions' for x in b.http) and not list(b.out.glob('response-'+Q+'-*.json')))
        results.observe_histories(jid,b.out)
        results.stopped(jid,result['error'],unknown=unknown,paths=retained_files(reg,jid))
        store.job_state(jid,'OUTCOME_UNKNOWN' if unknown else 'FAILED','stopped',error=result['error'])
    finally:
        if pair is not None and not pair.closed and not result.get('cleanup_error'):
            try:result['residency']=pair.close(result['passed'])
            except Exception as cleanup:result['cleanup_error']=str(cleanup);result['passed']=False
        result['residency_ready']=pair is not None and pair.receipt is not None and not result.get('cleanup_error')
        if manager:result['final_lease']=manager.leases._read();manager.close()
        b.close();result['http_audit']=b.http;atomic(run/'result.json',result)
    return result['passed']
