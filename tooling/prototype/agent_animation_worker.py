from app import deployment
"""Finite UI-only H3 animation batch on the existing Lab runner and Manager."""
import copy
import json
from pathlib import Path
import shutil
import time

from batch_worker import BatchBackend, BatchH3Adapter, consume
from serial_backend import SerialBackend
from live_backend import ROOTS
from resident_pair import ResidentPair, ResidentQAdapter
from worker import Q,Z,H
from app.prototype.registry import atomic,sha,digest,now
from app.prototype.workspace_activity import observed_inference, observe
from app.prototype.ui_agents import ROLES
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock,LeaseManager
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import ZImageLifecycleAdapter,DiagnosticPermit


DETAILS={
 'tester':'Preserve the green dinosaur hoodie and its spikes, brown face, magnifying glass, laptop and desk. The green clothing must remain green, never transparent or magenta.',
 'planner':'Preserve the purple hair, spiral glasses, cheerful face, brown shirt, papers, coffee and desk. Both hands stay holding the planning paper at desk height exactly as in the reference. The upper canvas contains only the original hair and plain background.',
 'artist':'Preserve the pink twin hair buns with smooth, compact hair contours, natural clean skin, non-green colorful clothing and drawing tablet. The paint brushes stay in their cup on the desk. Keep exactly the hairstyle and desk objects shown in Picture 1.',
 'architect':'Preserve the full cohesive white hair locks, moustache, blue glasses, blue holographic display, books, cup and desk. Keep hair opaque and naturally white, never green, transparent or shredded.'}
INDICES=[i*21//15 for i in range(16)]


def fixed_prompt(role):
    color='bright solid magenta (#FF00FF)' if role=='tester' else 'bright solid green (#00FF00)'
    return ('Use <Picture 1> as the exact illustration reference. A silent speaking loop of this same seated cartoon office agent. '
      'Keep the original seated pose, framing, body proportions, clothes, desk and every existing prop in exactly the same place. '
      +DETAILS[role]+' Animate only clearly visible small mouth opening and closing, subtle facial expressions and tiny head motions. '
      'Keep hands, limbs, torso and props still. Fixed camera, no zoom, pan, cuts or translation. '
      'Keep the whole reference illustration inside the original padded square canvas. Replace only the plain background with '+color+'. '
      'Uniform flat chroma background, no gradients, shadows, text, extra people, objects or equipment. '
      'Return naturally to the initial expression for a seamless short loop. No speech audio or music.')


def prepare_reference(source,dest,color):
    from PIL import Image
    from collections import deque
    im=Image.open(source).convert('RGBA');pixels=list(im.getdata());w,h=im.size
    native_alpha=im.getchannel('A').getextrema()[0]<255
    # Generated transparent references already contain their authoritative matte.
    # White hair/highlights must not be mistaken for legacy white background.
    candidate=[not native_alpha and min(p[:3])>=240 and max(p[:3])-min(p[:3])<=15 for p in pixels]
    seen=bytearray(w*h);queue=deque()
    def add(y,x):
        if 0<=y<h and 0<=x<w:
            n=y*w+x
            if candidate[n] and not seen[n]:seen[n]=1;queue.append((y,x))
    for x in range(w):add(0,x);add(h-1,x)
    for y in range(h):add(y,0);add(y,w-1)
    while queue:
        y,x=queue.popleft()
        for yy,xx in ((y-1,x),(y+1,x),(y,x-1),(y,x+1)):add(yy,xx)
    im.putdata([(*p[:3],0) if seen[n] else p for n,p in enumerate(pixels)])
    im.thumbnail((272,272),Image.Resampling.LANCZOS)
    canvas=Image.new('RGBA',(320,320),(255,0,255,255) if color=='magenta' else (0,255,0,255))
    # One common transform, no foreground segmentation or alterations to clothing.
    canvas.alpha_composite(im,((320-im.width)//2,(320-im.height)//2));canvas.convert('RGB').save(dest)


def graph(original,reference,prompt,namespace):
    p=copy.deepcopy(original);g=p['prompt']
    loaders=[n for n in g.values() if n['class_type']=='LoadImage']
    motion=[n for n in g.values() if n['class_type']=='MiniMaxH3ReferenceToVideo']
    if len(loaders)!=1 or len(motion)!=1:raise ValueError('H3 graph roles drift')
    args=motion[0]['inputs']
    if (args['width'],args['height'],args['length'])!=(320,320,22):raise ValueError('H3 video profile drift')
    if [n['inputs']['steps'] for n in g.values() if n['class_type']=='BasicScheduler']!=[4]:raise ValueError('H3 step profile drift')
    if [n['inputs']['fps'] for n in g.values() if n['class_type']=='CreateVideo']!=[24]:raise ValueError('H3 FPS drift')
    loaders[0]['inputs']['image']=reference;args['prompt']=prompt
    for n in g.values():
        if n['class_type']=='SaveVideo':n['inputs']['filename_prefix']='ui-agents/'+namespace+'/talk'
    p['client_id']='ogf-ui-agent-'+namespace
    return p


class AgentBackend(BatchBackend):
    def inference_key(self,key,context):
        if key!=H or self.child not in self.registered_roles:raise RuntimeError('Unregistered UI animation transport')
        return key,context.operation_id,self.child

    @observed_inference
    def infer(self,target,payload,pulse,*,context):
        if target.model_key!=H or self.child not in self.registered_roles:raise RuntimeError('Only registered H3 UI jobs allowed')
        parent=self.out;self.out=self.batch_root/'jobs'/self.jobs[self.child]/'evidence'/H
        self.out.mkdir(parents=True,exist_ok=True)
        try:
            value=SerialBackend.infer(self,target,payload,pulse,context=context)
            receipt=self.out/'component-receipt.json'
            atomic(receipt,{'child':self.child,'payload_sha256':digest(payload),'parent_operation_id':context.operation_id,
              'anchor':self.component_anchor,'component_execution':value['component_execution'],
              'previous':copy.deepcopy(getattr(self,'component_proofs',[])),
              'evidence_level':'observed_same_process_cache_reuse' if any(x['cached'] for x in value['component_execution']) else 'observed_fresh_load'})
            self.component_proofs=getattr(self,'component_proofs',[])+[{'path':str(receipt),'sha256':sha(receipt)}]
            return value
        finally:self.out=parent


class AgentH3Adapter(BatchH3Adapter):
    def arm(self,context,payload,key,receipt):
        self.guard(context)
        if key not in self.backend.registered_roles or key not in ROLES:raise RuntimeError('Unregistered UI Agent')
        r=json.loads(receipt.read_bytes())
        if r['payload_sha256']!=digest(payload) or r['operation_id']!=context.operation_id or r['child']!=key:raise RuntimeError('UI submission receipt mismatch')
        if key in getattr(self,'used',set()):raise RuntimeError('UI Agent call already consumed')
        self.armed=(key,digest(payload),sha(receipt));self.target=self.backend.targets[H]


def postprocess(video,dest,color,command,source,*,matte_profile='legacy',version=1):
    from PIL import Image
    probe=json.loads(command(['ffprobe','-v','error','-count_frames','-select_streams','v:0','-show_entries',
      'stream=width,height,nb_read_frames,r_frame_rate','-of','json',str(video)]))['streams'][0]
    if (probe['width'],probe['height'],int(probe['nb_read_frames']),probe['r_frame_rate'])!=(320,320,22,'24/1'):
        raise ValueError('UI video must be 320x320 / 22 frames / 24 FPS')
    command(['ffmpeg','-v','error','-i',str(video),'-f','null','-'],timeout=30)
    frames=[];checks=[];atlas=Image.new('RGBA',(1280,1280))
    for n,index in enumerate(INDICES):
        raw=dest/f'raw-{n:02}.png'
        command(['ffmpeg','-v','error','-i',str(video),'-vf',f'select=eq(n\\,{index})','-frames:v','1',str(raw)],timeout=30)
        im=Image.open(raw).convert('RGBA');pixels=list(im.getdata());result=[];xs=[];ys=[];key_count=green_count=0
        for pos,pixel in enumerate(pixels):
            r,g,b=pixel[:3]
            key=(r>90 and b>90 and min(r,b)-g>40 and min(r,b)>g*1.25) if color=='magenta' else (g>80 and g-max(r,b)>40 and g>r*1.25 and g>b*1.25)
            result.append((r,g,b,0 if key else 255))
            if key:key_count+=1
            else:
                xs.append(pos%320);ys.append(pos//320)
                if g>r*1.25 and g>b*1.25:green_count+=1
        if len(xs)<320*320*.015:raise ValueError('UI foreground blank')
        if key_count<320*320*.08:raise ValueError('UI chroma background not detected')
        edge=min(xs)==0 or max(xs)==319 or min(ys)==0 or max(ys)==319
        checks.append({'frame':n,'source_frame':index,'foreground_fraction':len(xs)/(320*320),'key_fraction':key_count/(320*320),
          'bounds':[min(xs),min(ys),max(xs),max(ys)],'edge_clipping':edge,'green_pixels_preserved':green_count})
        out=Image.new('RGBA',(320,320));out.putdata(result)
        if matte_profile=='ui_green_soft_hair_v2':
            if color!='green':raise ValueError('UI hair profile requires green background')
            from app.prototype.ui_agent_matte import green_hair_matte
            out,details=green_hair_matte(im)
            checks[-1]['matte']=details
            if out.getchannel('A').getbbox() is None:raise ValueError('Soft matte foreground blank')
            edge_pixels=[out.getpixel((x,y))[3] for x in range(320) for y in (0,319)]+[out.getpixel((x,y))[3] for y in range(320) for x in (0,319)]
            if any(edge_pixels):raise ValueError('Soft matte foreground touches canvas boundary')
        elif matte_profile!='legacy':raise ValueError('Unknown UI matte profile')
        out.save(dest/f'frame-{n:02}.png');frames.append(out);atlas.paste(out,((n%4)*320,(n//4)*320))
    atomic(dest/'quality.json',{'method':'ui_only_color_key_v1' if matte_profile=='legacy' else matte_profile,'key_color':color,'frames':checks,
      'manual_review_required':['identity','mouth_motion','green_clothing','hair_and_props_edges','loop_seam','office_display']})
    if any(x['edge_clipping'] for x in checks):raise ValueError('UI foreground touches canvas boundary; retained raw video/frames')
    atlas.save(dest/'sheet.png');frames[0].save(dest/'preview.webp',save_all=True,append_images=frames[1:],duration=[63,62]*8,loop=0,lossless=True)
    metadata={'schema':'ogf-ui-agent-sprites-1','version':version,'columns':4,'rows':4,'frame_width':320,'frame_height':320,
      'frame_count':16,'fps':16,'frame_order':list(range(16)),'source_frame_indices':INDICES,'source':source,
      'video_sha256':sha(video),'sheet_sha256':sha(dest/'sheet.png'),'transform':'fixed_original_canvas_no_individual_crop',
      'key_color':color,'audio':False,'manual_review_required':True,'matte_profile':matte_profile}
    atomic(dest/'animation.json',metadata);return metadata


def run(store,t):
    root=store.root(t['agent_animation_id']);manager=pair=None;restored=False;cleanup_failed=False;current=None
    roles=t.get('execution_order',list(t['children']))
    if len(roles)!=len(set(roles)) or set(roles)!=set(t['children']) or not set(roles)<=set(ROLES):raise ValueError('Invalid UI Agent execution order')
    b=AgentBackend(root/'evidence',{'scope':'workspace_ui_only'})
    b.batch_root=root;b.registered_roles=tuple(roles);b.jobs={k:v['job_id'] for k,v in t['children'].items()}
    def save():atomic(root/'ticket.json',t)
    def stage(value,role=None,**extra):
        t['stage']=value
        if role:t['children'][role].update(stage=value,**extra)
        t['events'].append({'at':now(),'stage':value,'agent_id':role});save()
    try:
        if t['source_snapshot_sha256']!=digest({k:c['source'] for k,c in t['children'].items()}):raise ValueError('UI frozen references changed')
        for role in roles:
            c=t['children'][role]
            src=store.file(t['agent_animation_id'],c['source']['path'])
            dest=root/'assets'/role;dest.mkdir(parents=True,exist_ok=False)
            prepare_reference(src,dest/'reference.png',c['key_color']);c['prepared_reference']=store.record(root,dest/'reference.png')
            c['prompt']=fixed_prompt(role);atomic(root/'jobs'/c['job_id']/'fixed-prompt.json',{'prompt':c['prompt'],'source':'host_fixed_prompt','qwen_calls':0})
        stage('preflight');targets=b.capture();b.start_sampling();b.verify_weights();original=copy.deepcopy(b.workloads[H])
        shared=deployment.lifecycle_dir()
        manager=ModelManager(candidate_registry(),LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json'),ResourceMonitor(psi_policy='observe'),
          {Q:ResidentQAdapter(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:AgentH3Adapter(targets[H],b)})
        pair=ResidentPair(manager,b,root,t['agent_animation_id']);pair.open();stage('release_qwen_zimage');pair.release_for_h3()
        first=roles[0];c=t['children'][first]
        ref=ROOTS[H]/'input'/(t['agent_animation_id']+'-'+first+'.png');shutil.copyfile(root/c['prepared_reference']['path'],ref)
        initial=graph(original,ref.name,c['prompt'],t['agent_animation_id']+'-'+first)
        target=b.freeze_workload(H,initial,'ui-agent-h3');manager.adapters[H].target=target
        sid=t['agent_animation_id']+'_h3';stage('load_h3')
        ready=manager.acquire_model(H,stage_id=sid,lease_owner='ui-agent-animation',memory=b.resources(),diagnostic=DiagnosticPermit(target,sid,root/'load-attempt'))
        if ready.status!='ready':raise RuntimeError('H3 loading failed: '+ready.reason)
        for role in roles:
            c=t['children'][role]
            current=role;b.child=role;c['status']='RUNNING'
            src=store.file(t['agent_animation_id'],c['source']['path'])
            ref=ROOTS[H]/'input'/(t['agent_animation_id']+'-'+role+'.png');shutil.copyfile(root/c['prepared_reference']['path'],ref)
            if sha(ref)!=c['prepared_reference']['sha256']:raise ValueError('UI reference copy changed')
            payload=graph(original,ref.name,c['prompt'],t['agent_animation_id']+'-'+role)
            path=root/'jobs'/c['job_id'];atomic(path/'h3-request.json',payload)
            target=b.freeze_workload(H,payload,'ui-agent-'+role);manager.adapters[H].target=target
            lease=manager.current_operation(manager._active);receipt=path/'h3-consumed.json';consume(receipt,lease,payload,role)
            manager.adapters[H].arm(lease,payload,role,receipt);c['h3_calls']=1;stage('h3_video',role)
            value=manager.submit(lease,payload);atomic(path/'h3-response.json',value)
            dest=root/'assets'/role;raw=dest/'raw.mp4';shutil.copyfile(value['path'],raw)
            stage('postprocess',role)
            video=dest/'talk.mp4';b.command(['ffmpeg','-v','error','-i',str(raw),'-map','0:v:0','-an','-c:v','copy',str(video)],timeout=30)
            with observe(root/'evidence', 'tester', '视频与精灵图检查中'):
                c['animation']=postprocess(video,dest,c['key_color'],b.command,{'original':c['source'],'reference':c['prepared_reference']},
                    matte_profile='ui_green_soft_hair_v2' if role=='architect' else 'legacy',version=c.get('version',1))
            c['files']=[store.record(root,p) for p in sorted(dest.iterdir()) if p.is_file()]
            c['asset_sha256']=store.asset_sha(c);c['status']='COMPLETED';stage('awaiting_manual_review',role)
        t['status']='COMPLETED';save()
    except Exception as e:
        unknown=False
        if current:
            c=t['children'][current];path=root/'jobs'/c['job_id']
            unknown=(path/'h3-consumed.json').exists() and not (path/'h3-response.json').exists()
            c.update(status='OUTCOME_UNKNOWN' if unknown else 'FAILED',error=type(e).__name__+': '+str(e))
        t.update(status='OUTCOME_UNKNOWN' if unknown else 'FAILED',error=type(e).__name__+': '+str(e))
        for c in t['children'].values():
            if c['status']=='QUEUED':c.update(status='CANCELLED',stage='batch_stopped')
        save()
    finally:
        for role,c in t['children'].items():
            dest=root/'assets'/role
            if dest.exists():c['files']=[store.record(root,p) for p in sorted(dest.iterdir()) if p.is_file()]
        try:
            if pair is not None and not pair.closed:pair.close(False);restored=pair.receipt is not None
            elif manager and manager._active:
                stage('release_h3');released=manager.release_model(manager.current_operation(manager._active,cleanup=True))
                if released.status!='released':raise RuntimeError('H3 release not verified: '+released.reason)
            if not restored and manager and manager._active is None:
                from restore import run as restore
                stage('restore_qwen');restored=restore(root,verify_zimage=False)
        except Exception as e:cleanup_failed=True;t['cleanup_error']=str(e)
        if manager:manager.close()
        b.close();t['services_restored']=bool(restored and not cleanup_failed);t['finished_at']=time.time()
        if not t['services_restored']:t['status']='RESOURCE_RECOVERY_FAILED';store.lab.halt('UI Agent service restoration failed')
        if t['status']=='OUTCOME_UNKNOWN':store.lab.halt('UI Agent H3 result unknown; never replay')
        stage('awaiting_manual_review' if t['status']=='COMPLETED' else 'stopped')
