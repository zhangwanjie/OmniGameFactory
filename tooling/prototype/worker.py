from app import deployment
"""Prototype-only explicit runner over accepted ModelManager/Lease adapters.

No formal database, migration, deployment or Gate A writes. Attempts are consumed
before transport; a failed or unknown generation is never automatically retried.
"""
import argparse
import asyncio
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import sys
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'tooling/model-lifecycle'),str(ROOT/'tooling/m3-r1')]
os.environ['DATABASE_URL']='sqlite+aiosqlite:///:memory:'
sys.dont_write_bytecode=True
from backend import CharacterBackend, Q, Z, H
from live_backend import LiveBackend, ROOTS
from app.prototype.registry import PrototypeRegistry, atomic, canonical, digest as design_digest
from app.prototype.workspace_activity import observed_inference, observe
from app.prototype.asset_results import AssetResults, retained_files, quality_images, quality_frames, token_metadata, retain_partial_images
from app.prototype.media import inspect_png, template_png
from app.pilot.comfy import image_workflow, one
from app.pilot.prompt_composer import creative_messages, parse_creative, compose_prompts
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock, LeaseManager, ModelLease
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import QwenLifecycleAdapter, ZImageLifecycleAdapter, H3LifecycleAdapter, DiagnosticPermit, digest
from app.harness.runtime_tokenizer import RuntimeTokenizer
from app.harness.context_policy import SERVICE_CONTEXT_POLICY
from app.harness.runtime_common import canonical as runtime_canonical
from app.core.config import QWEN_SAMPLING
from resident_pair import ResidentBackendMixin,ResidentPair,ResidentQAdapter


class PrototypeBackend(ResidentBackendMixin,CharacterBackend):
    def verify_zimage_weights(self):
        result=super().verify_zimage_weights()
        self.release_verified_weight_cache()
        return result

    def verify_weights(self):
        super().verify_weights()
        self.release_verified_weight_cache()

    def release_verified_weight_cache(self):
        # Spark UMA can fail CUDA initialization with a large clean page cache.
        # Advise only host-verified, stopped model files. Never touch active Qwen.
        records=[]
        for key in (Z,H):
            if self.identify(self.targets[key]) is not None:continue
            root=(ROOTS[key]/'modelscope-repo').resolve()
            for path,expected_stat in self.weight_identity.get(key,[]):
                path=Path(path).resolve();stat=path.stat()
                if not path.is_relative_to(root) or (stat.st_size,stat.st_mtime_ns,stat.st_ino)!=tuple(expected_stat):
                    raise RuntimeError('Verified weight identity changed before cache advice')
                with path.open('rb') as stream:
                    os.posix_fadvise(stream.fileno(),0,0,os.POSIX_FADV_DONTNEED)
                records.append({'model_key':key,'path':str(path),'bytes':stat.st_size,'operation':'read-only cache advice'})
        self.write('verified-weight-cache-advice.json',records)

    def wait_ready(self,target,pulse):
        if target.kind!='systemd_user':return super().wait_ready(target,pulse)
        import time
        deadline=self.clock()+600
        while self.clock()<deadline:
            pulse();self.check_memory()
            if self.healthy(target):return True
            state=self.unit(target.model_key)
            if state.get('ActiveState') in ('failed','inactive') and state.get('MainPID','0')=='0':
                log=self.command(['journalctl','--user','-u',target.identifier,
                    '--since','@'+str(int(self.since[target.model_key])), '--no-pager','-n','80'])
                if 'out of memory' in log.lower():
                    raise RuntimeError('MODEL_STARTUP_CUDA_OOM: 服务启动时CUDA内存不足，进程已退出；未提交生成请求')
                raise RuntimeError('MODEL_STARTUP_PROCESS_EXITED: 模型服务启动进程已退出，请查看本任务保存的systemd日志')
            time.sleep(1)
        raise TimeoutError('Model service loading timeout (process still initializing)')

    def tokenize_prompt(self,payload):
        r=asyncio.run(RuntimeTokenizer(context_policy=SERVICE_CONTEXT_POLICY).count(runtime_canonical(payload['messages'])))
        if r.max_model_len!=16384 or r.input_tokens+payload['max_tokens']+256+512>16384:raise ValueError('16K budget preflight failed')
        self.token_receipt=r;self.active_payload=payload
        self.write('tokenizer.json',{'receipt':r.manifest(),'output':payload['max_tokens'],'reserve':256,'safety':512})
        return r

    @observed_inference
    def infer(self,target,payload,pulse,*,context):
        if target.model_key==Q:
            if payload!=self.active_payload:raise ValueError('Tokenizer/payload binding')
            try:
                result=LiveBackend.infer(self,target,payload,pulse,context=context)
            except RuntimeError as error:
                raw_path=self.out/('response-'+Q+'-'+context.stage_id+'.json')
                if raw_path.is_file():
                    failed=json.loads(raw_path.read_bytes());choices=failed.get('choices',[])
                    if choices and choices[0].get('finish_reason')=='length':
                        raise RuntimeError('QWEN_OUTPUT_TRUNCATED: 输出达到'+str(payload['max_tokens'])+' Token上限，回复未完整结束；原始输出已保留，未自动重试') from error
                    if choices and not str(choices[0].get('message',{}).get('content') or '').strip():
                        raise RuntimeError('QWEN_EMPTY_RESPONSE: 模型返回空内容；原始响应已保留，未自动重试') from error
                raise

            raw=json.loads((self.out/('response-'+Q+'-'+context.stage_id+'.json')).read_bytes())
            if raw.get('model')!=payload['model'] or result['usage']['prompt_tokens']!=self.token_receipt.input_tokens:
                raise ValueError('Model/token identity mismatch')
            if not 0<result['usage']['completion_tokens']<=payload['max_tokens']:raise ValueError('Output budget mismatch')
            return result
        return super().infer(target,payload,pulse,context=context)


def character_from_v5(reg,slot='playerRun'):
    m=reg.read();d=json.loads((reg.root/'design/game_design_v5.json').read_bytes());v=d['content']['asset_requirements']['playerRun']['visual_brief']
    if slot=='enemyBasic':
        a=d['content']['asset_requirements'][slot];v=a['visual_brief']
        return {'project_id':m['project_id'],'design_version':m['design_version'],'frozen_design_sha256':m['design_sha256'],
          'character_id':'frontier-run-patrol-robot','character_description':v['appearance'],'visual_style':a['brief']['style'],
          'appearance_anchors':[v['body_shape'],v['distinction_from_player']], 'costume_anchors':[v['body_shape']],
          'weapon_or_accessory':'Match the approved compact patrol robot; do not add unrequested equipment.',
          'color_palette':[v['color']],'required_character_assets':['portrait','character_sheet'],
          'source':{'scope':'distribution_template_default','kind':'not_user_approved','formal_frozen_game_design':False,'design_id':m['design_id']}}
    return {'project_id':m['project_id'],'design_version':m['design_version'],'frozen_design_sha256':m['design_sha256'],
      'character_id':'distribution-template-placeholder','character_description':v['identity'],'visual_style':v['style'],
      'appearance_anchors':[v[k] for k in ('body_form','appearance','head_or_hair')],
      'costume_anchors':[v['clothing']],'weapon_or_accessory':v['weapon_appearance'],
      'color_palette':[v['primary_color'],v['secondary_color']], 'required_character_assets':['portrait','character_sheet'],
      'source':{'scope':'distribution_template_default','kind':'not_user_approved',
                'formal_frozen_game_design':False,'design_id':m['design_id']}}


def background_messages(reg,feedback=None):
    d=json.loads((reg.root/'design/game_design_v5.json').read_bytes())
    return [{'role':'system','content':'You write an English image prompt for a fixed 2D side-scroller background. Return only JSON with exactly prompt and negative_prompt string fields. Preserve all supplied design constraints; no characters, weapons, text or new gameplay. Do not include markdown.'},
      {'role':'user','content':json.dumps({'template_version':'prototype-background-1','visual_brief':d['content']['asset_requirements']['background']['visual_brief'],
        'composition':'wide panoramic layered distant scenery, bright low contrast, clear gameplay foreground, no ground platforms drawn in foreground',
        'feedback':feedback,'constraints':'Feedback may change presentation only; never alter the approved light science-fiction frontier cartoon theme.'},ensure_ascii=False,sort_keys=True)}]


def run(reg,phase,job_id=None,*,resident_pair=False):
    from app.prototype import image_lab_contract
    lab_design = image_lab_contract.load_contract(reg,phase)
    slot={'player':'playerRun','enemy':'enemyBasic'}.get(phase,phase)
    if phase=='enemy' and lab_design is None:
        player=reg.read()['assets'].get('playerRun',[])
        if not player or player[-1]['review_status']!='APPROVED' or not player[-1]['metadata'].get('binding_ready'):
            raise ValueError('Complete and approve player video/sprite before enemy phase')
    job=reg.read()['jobs'][job_id] if job_id else reg.new_job(slot,'initial-'+phase+'-v5')
    if job['slot']!=slot:raise ValueError('Job/phase mismatch')
    if job['status']!='QUEUED':raise ValueError('Existing job consumed; no automatic retry')
    results=AssetResults(reg)
    jid=job['job_id'];run=reg.root/'jobs'/jid;run.mkdir(parents=True,exist_ok=False)
    reg.job_state(jid,'RUNNING','preflight')
    character = (image_lab_contract.character_input(lab_design,reg.read()['project_id'])
                 if lab_design and phase!='background' else character_from_v5(reg,slot))
    b=PrototypeBackend(run/'evidence',character);manager=None;pair=None;serial_images=False;result={'job_id':jid,'prototype_only':True,'calls':{Q:0,Z:0,H:0},'passed':False}
    if lab_design:
        result['image_lab_design_sha256']=design_digest(lab_design)
        atomic(run/'lab-design.json',lab_design)
    shared=deployment.lifecycle_dir()
    def release():
        b.phase='verified_release'
        lease=manager.current_operation(manager._active,cleanup=True)
        r=manager.release_model(lease)
        if r.status!='released':raise RuntimeError('Model release not verified: '+r.reason)
        return asdict(r)
    def invoke(key,payload,label):
        payload,cached=results.replay(job,key,label,payload)
        atomic(reg.root/'prompts'/(jid+'-effective-'+label+'.json'),payload)
        if cached is not None:return cached
        results.begin(jid,key,label,payload)
        if pair is not None:
            reg.job_state(jid,'RUNNING','resident_'+label);b.phase='resident_'+label
            output=pair.submit(key,payload,label)
            result['calls'][key]+=1 if key==Q else len(payload['images'])
            results.finish_stage(jid,label,output)
            return output
        b.phase='loading_'+key+'_'+label
        target=b.freeze_workload(key,payload,label);manager.adapters[key].target=target
        stage=jid+'_'+label
        reg.job_state(jid,'RUNNING',label)
        a=manager.acquire_model(key,stage_id=stage,lease_owner='prototype-worker',memory=b.resources(),diagnostic=DiagnosticPermit(target,stage,run/'attempts'))
        if a.status!='ready':raise RuntimeError('Model acquire: '+a.status+' '+a.reason)
        lease=manager.current_operation(a.lease)
        if key==Q:b.tokenize_prompt(payload)
        with (run/(label+'-consumed.json')).open('x',encoding='utf8') as f:
            json.dump({'payload_sha256':digest(payload),'operation':asdict(lease),'automatic_retries':0},f);f.flush();os.fsync(f.fileno())
        result['calls'][key]+=1 if key==Q else len(payload['images'])
        b.phase='inference_'+key+'_'+label
        output=manager.submit(lease,payload)
        results.finish_stage(jid,label,output)
        result[label+'_release']=release()
        return output
    try:
        targets=b.capture();b.start_sampling()
        b.verify_zimage_weights()
        adapters={Q:(ResidentQAdapter if resident_pair else QwenLifecycleAdapter)(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:H3LifecycleAdapter(targets[H],b)}
        manager=ModelManager(candidate_registry(),LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json'),ResourceMonitor(psi_policy='observe'),adapters)
        if resident_pair:
            pair=ResidentPair(manager,b,run,jid);pair.open()
        else:
            persisted=manager.leases._read()
            if persisted['active']:
                expected=ModelLease(**persisted['active']);t=targets[expected.model_key]
                recovered=manager.recover_existing_ready(expected,b.identify(t),successor=(jid+'_resident_drain','prototype-worker'))
                if recovered.status!='ready':raise RuntimeError('Resident takeover failed: '+recovered.reason)
                result['resident_release']=release()
            for k,t in targets.items():
                if b.identify(t) is not None:
                    manager.adopt_for_drain(k,stage_id=jid+'_drain_'+k,lease_owner='prototype-worker')
                    result['drain_'+k]=release()
            r=manager.reconcile()
            if r.status!='reconciled':raise RuntimeError('Global reconcile failed: '+r.reason)
        feedback=job.get('feedback')
        if phase in ('ground','projectile'):
            if not feedback:raise ValueError('Initial template generation is deterministic, no model needed')
            messages=[{'role':'system','content':'You select a deterministic texture presentation. Return JSON with exactly variant and reason. variant must be standard, soft, or unsupported. Only reducing contrast or glow is allowed. Preserve size, sci-fi stone ground or warm yellow oval projectile, and all V5 gameplay. Unsupported requests must use unsupported.'},
                {'role':'user','content':json.dumps({'slot':slot,'feedback':feedback},ensure_ascii=False)}]
        else:
            messages=(image_lab_contract.background_messages(lab_design) if lab_design and phase=='background'
                      else background_messages(reg,feedback) if phase=='background' else creative_messages(b.character))
        if job.get('host_diagnosis'):
            if phase!='background':raise ValueError('Host correction is limited to background metadata leakage')
            from app.prototype.background_prompt import append_user_context
            messages=append_user_context(messages,{'host_observed_defect':job['host_diagnosis'],
                'instructions':'Write only scenery descriptions in the prompt. Do not include audit headings, field names, approval wording, JSON fragments or any text to render. Preserve the supplied V5 visual constraints. This is host defect evidence, not a quoted user review.'})
        if feedback and not lab_design:
            parent=next((a for vs in reg.read()['assets'].values() for a in vs if a['asset_id']==job.get('parent')),{'metadata':{}})
            from app.prototype.background_prompt import append_user_context
            messages=append_user_context(messages,{'user_revision_feedback':feedback,'previous_prompts':parent['metadata'].get('prompts',parent['metadata']),
                'limits':'Preserve the approved V5 immutable identity, palette, costume, theme and equipment. Adjust presentation only, within the output schema. Never introduce new gameplay.'})
        payload={'model':'Qwen3-Coder-30B-A3B-Instruct-FP8','messages':messages,**QWEN_SAMPLING,'max_tokens':2048,'stream':False}
        atomic(reg.root/'prompts'/(jid+'-frozen-request.json'),payload)
        output=invoke(Q,payload,'prompt')
        if phase in ('ground','projectile'):
            from app.pilot.character import strict_json
            choice=strict_json(output['text'])
            if set(choice)!={'variant','reason'} or choice['variant'] not in ('standard','soft'):raise ValueError('Feedback outside fixed template presentation')
            p=reg.root/'assets'/slot/jid/(slot+'.png');p.parent.mkdir(parents=True);p.write_bytes(template_png(slot,choice['variant']))
            if job.get('parent'):
                parent=next((a for vs in reg.read()['assets'].values() for a in vs if a['asset_id']==job.get('parent')),{'metadata':{}})
                if any(f['sha256']==__import__('hashlib').sha256(p.read_bytes()).hexdigest() for f in parent['files']):raise ValueError('Feedback produced no visual change')
            result['asset']=reg.publish(jid,[p],{'route':'template','variant':choice['variant'],'prompt_response':output,'binding_ready':True,'preview_kind':'image','physics_changed':False})
            result['passed']=True
            return True
        original=b.workloads[Z]['prompt']
        if phase=='background':
            from app.pilot.character import strict_json
            creative=strict_json(output['text'])
            if set(creative)!={'prompt','negative_prompt'} or any(not isinstance(v,str) or not 1<=len(v)<=6000 for v in creative.values()):raise ValueError('Background prompt schema')
            d=json.loads((reg.root/'design/game_design_v5.json').read_bytes())
            from app.prototype.background_prompt import compose_background
            from app.prototype.prompt_normalization import normalize_visual
            adapted=normalize_visual(creative['prompt'],'background')
            atomic(run/'background-prompt-normalization.json',adapted)
            creative={**creative,'prompt':adapted['normalized']}
            prompts=(image_lab_contract.compose_background(creative,lab_design) if lab_design
                     else compose_background(creative,d['content']['asset_requirements']['background']['visual_brief']))
            image=image_workflow(original,prompts,'portrait','prototype/'+jid,2026112007)
            one(image['prompt'],'EmptySD3LatentImage').update(width=1280,height=192)
            image['size']=[1280,192];image['workflow_sha256']=digest(image['prompt'])
            images=[image]
        else:
            creative=parse_creative(output['text'],b.character)
            prompts=(image_lab_contract.compose_static_idle(b.character,creative)
                     if lab_design and lab_design['kind']=='player_idle'
                     else compose_prompts(b.character,creative))
            # The lab no longer produces a separate player portrait. Historical
            # V5 jobs retain their original two-image contract and are not replayed.
            kinds = (('portrait',) if phase == 'enemy' else
                     ('portrait',) if lab_design and lab_design['kind'] == 'player_idle' else
                     ('character_sheet',) if lab_design and lab_design['kind'] == 'character_sheet' else
                     ('portrait', 'character_sheet'))
            images=[image_workflow(original,prompts,k,'prototype/'+jid,2026112010+('portrait','character_sheet').index(k)) for k in kinds]
        if lab_design and lab_design['kind']=='player_idle':
            for image in images:
                graph=image['prompt'];positive=one(graph,'KSampler')['positive'][0]
                if graph[positive]['class_type']!='CLIPTextEncode':raise ValueError('Idle conditioning changed')
                if graph[positive]['inputs']['text'] != prompts['portrait_prompt']:
                    raise ValueError('Idle effective prompt differs from composed green-screen prompt')
                image['positive_prompt']=graph[positive]['inputs']['text']
                image['workflow_sha256']=digest(graph)
        atomic(reg.root/'prompts'/(jid+'-composed.json'),prompts)
        if pair is not None and (phase=='background' or lab_design and lab_design['kind'] in ('character_sheet','enemy','background','player_idle')):
            # Both prompt and graph are durable before releasing resident models.
            pair.release_for_exclusive(Z)
            serial_images=True
            pair=None
            result['scheduling_policy']='background_qwen_then_zimage_exclusive' if phase=='background' else 'image_qwen_then_zimage_exclusive'
        produced=invoke(Z,{'client_id':'prototype-'+jid,'images':images},'images')
        dest=reg.root/'assets'/('background' if phase=='background' else 'enemies' if phase=='enemy' else 'player')/jid;dest.mkdir(parents=True)
        files=[]
        for im in produced['images']:
            p=dest/(im['asset_type']+'.png');p.write_bytes(Path(im['original_file_path']).read_bytes());inspect_png(p,im['size']);files.append(p)
        with observe(run/'evidence', 'tester', '图片质量检查中'):
            checks=[]
            for im in produced['images']:
                checks.extend(quality_images([dest/(im['asset_type']+'.png')],im['size']))
            results.quality(jid,checks,files)
            if any(c.get('passed') is False for c in checks):raise ValueError('Image quality validation failed')
        if phase=='background':
            from PIL import Image
            p=dest/'background.png';Image.open(files[0]).resize((3600,540),Image.Resampling.LANCZOS).save(p);files.append(p)
        if lab_design and lab_design['kind']=='player_idle':
            from app.prototype.media import sprites_from_frames,game_frame_size
            idle_scale=reg.read()['image_lab'].get('sprite_resolution_scale',1)
            idle_size=game_frame_size('playerRun',idle_scale)
            pose=dest/'pose.png'
            sprites_from_frames([files[0]],pose,frame_size=idle_size,max_frames=1,allow_static=True,padding=4 if idle_scale=='square120' else 2*idle_scale)
            inspect_png(pose,idle_size,True);files.append(pose)
        meta={'route':'image' if phase=='background' else 'video' if phase=='enemy' else 'image_video_sprite_sheet','model':'Z-Image-Turbo',
              'prompt_response':output,'prompts':prompts,'generation':produced,'binding_ready':phase=='background',
              'binding_file':files[-1].relative_to(reg.root).as_posix() if phase=='background' else None,
              'preview_kind':'image','next_stage':None if phase=='background' else 'WAITING_FOR_USER_APPROVED_ENEMY_REFERENCE' if phase=='enemy' else 'WAITING_FOR_USER_APPROVED_CHARACTER_SHEET',
              'formal_frozen_game_design':False,'token_receipt':token_metadata(b,reg,job)}
        if lab_design:
            meta.update(test_only=True,binding_ready=False,binding_file=None,
                        image_lab_design_sha256=design_digest(lab_design),
                        requirements=lab_design['requirements'])
        if lab_design and lab_design['kind']=='player_idle':
            meta.update(route='image',preview_kind='static_idle',next_stage=None,static_idle=True,
                        normalized_dimensions=list(idle_size),sprite_resolution_scale=idle_scale)
        if job.get('host_diagnosis'):
            meta['correction_source']={'kind':'host_observed_defect','description':job['host_diagnosis'],
                'parent_asset_id':job.get('parent'),'user_visual_feedback_submitted':False}
        result['asset']=reg.publish(jid,files,meta);results.published(jid,result['asset']['asset_id']);result['passed']=True
    except Exception as error:
        result['error']=type(error).__name__+': '+str(error)
        if pair is not None:
            try:result['residency']=pair.close(False)
            except Exception as e:result['cleanup_error']=str(e)
        elif manager and manager._active:
            try:result['failure_release']=release()
            except Exception as e:result['cleanup_error']=str(e)
        qresponses=list(b.out.glob('response-'+Q+'-*.json'))
        zhistories=list(b.out.glob('*-history.json'))
        qposts=sum(x['method']=='POST' and x['port']==8001 and x['path']=='/v1/chat/completions' for x in b.http)
        zposts=sum(x['method']=='POST' and x['port']==8188 and x['path']=='/prompt' for x in b.http)
        known_response=len(qresponses)>=qposts and len(zhistories)>=zposts
        partial=retain_partial_images(reg,jid,b.out,ROOTS[Z]/'generated')
        if partial:results.quality(jid,quality_images(partial)+[{'check':'complete_image_batch','passed':False,'reason':result['error']}],partial)
        results.observe_histories(jid,b.out)
        results.stopped(jid,result['error'],unknown=any(result['calls'].values()) and not known_response,paths=retained_files(reg,jid))
        try:reg.job_state(jid,'OUTCOME_UNKNOWN' if any(result['calls'].values()) and not known_response else 'FAILED','stopped',error=result['error'])
        except Exception as e:result['state_error']=str(e)
    finally:
        if pair is not None and not pair.closed and not result.get('cleanup_error'):
            try:result['residency']=pair.close(result['passed'])
            except Exception as e:result['cleanup_error']=str(e);result['passed']=False
        result['residency_ready']=pair is not None and pair.receipt is not None and not result.get('cleanup_error')
        if manager:
            result['final_lease']=manager.leases._read();manager.close()
        if serial_images:
            from restore import run as restore_qwen
            restored=restore_qwen(reg.root,verify_zimage=False)
            result['serial_services_restored']=restored
            result['residency_ready']=restored and not result.get('cleanup_error')
            if not result['residency_ready']:result['passed']=False
            result['final_lease']=manager.leases._read()
        result['services']=b.status_all();b.close()
        result['actual_http_generations']={Q:sum(x['port']==8001 and x['path']=='/v1/chat/completions' and x['method']=='POST' for x in b.http),
            Z:sum(x['port']==8188 and x['path']=='/prompt' and x['method']=='POST' for x in b.http),
            H:sum(x['port']==8189 and x['path']=='/prompt' and x['method']=='POST' for x in b.http)}
        if pair is not None:result['calls']=dict(result['actual_http_generations'])
        atomic(run/'result.json',result)
    print(json.dumps({'passed':result['passed'],'job_id':jid,'calls':result['calls'],'error':result.get('error')}),flush=True)
    return result['passed']


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root');p.add_argument('phase',choices=['background','player','enemy','ground','projectile']);p.add_argument('--job');a=p.parse_args()
    raise SystemExit(0 if run(PrototypeRegistry(a.root),a.phase,a.job) else 1)
