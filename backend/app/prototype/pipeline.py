from pathlib import Path
import json
import shutil
from uuid import uuid4
from .registry import PrototypeRegistry, SLOTS, atomic, digest, sha
from .media import template_png, inspect_png


def generate_template(reg,slot,key):
    if slot not in ('ground','projectile'):raise ValueError('Only template routes')
    j=reg.new_job(slot,key)
    if j['status']=='COMPLETED':return j
    if j['status']!='QUEUED':raise ValueError('Job already consumed')
    reg.job_state(j['job_id'],'RUNNING','template_png')
    p=reg.root/'assets'/slot/j['job_id']/(slot+'.png');p.parent.mkdir(parents=True)
    with p.open('xb') as f:f.write(template_png(slot))
    size=(64,64) if slot=='ground' else (18,10)
    info=inspect_png(p,size,slot=='projectile')
    return reg.publish(j['job_id'],[p],{'route':'template','generator':'prototype-template-png-1',
        'visual_source':'V5 '+slot+' visual_brief','model_calls':0,'media':info,'binding_ready':True,
        'physics_changed':False,'preview_kind':'image'})


def bind_approved(reg):
    m=reg.read();chosen={}
    for slot in SLOTS:
        if not m['assets'].get(slot):raise ValueError('Missing asset: '+slot)
        a=m['assets'][slot][-1]
        if a['review_status']!='APPROVED':raise ValueError('Asset not approved: '+slot)
        reg.verify_asset(a)
        if a['metadata'].get('binding_ready') is not True:raise ValueError('Production chain incomplete: '+slot)
        meta=a['metadata']
        if meta.get('fixture_only') or meta.get('evidence_level') in ('fixture','offline_fixture','mock'):
            raise ValueError('Fixture material is not a generated Frontier Run asset')
        expected={'playerRun':'image_video_sprite_sheet','enemyBasic':'video','background':'image','ground':'template','projectile':'template'}
        if meta.get('route')!=expected[slot]:raise ValueError('Wrong production route: '+slot)
        if slot in ('playerRun','enemyBasic'):
            if not any(f['path'].endswith('.mp4') for f in a['files']) or not meta.get('reference_approval_id'):
                raise ValueError('Missing approved reference / real video provenance')
            if meta['reference_approval_id'] not in m['reviews'] or m['reviews'][meta['reference_approval_id']]['request']['decision']!='APPROVED':
                raise ValueError('Reference approval is not a user review')
        chosen[slot]=a
    out=reg.root/'runtime'/('assembled-'+uuid4().hex)
    shutil.copytree(reg.root/'runtime/template/game',out)
    assets={}; bindings=[]
    for slot,a in chosen.items():
        meta=a['metadata'];name=meta.get('binding_file',a['files'][0]['path'])
        if name not in {f['path'] for f in a['files']}:raise ValueError('Unregistered binding file')
        p=reg.root/name;im=inspect_png(p,transparent=slot in ('playerRun','enemyBasic','projectile'))
        if slot in ('background','ground','projectile'):
            expected_size={'background':(3600,540),'ground':(64,64),'projectile':(18,10)}[slot]
            if (im['width'],im['height'])!=expected_size:raise ValueError('Slot image dimensions')
        target=out/'assets/generated/frontier-run'/f'{slot}.png';target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
        entry={'type':'spritesheet' if slot in ('playerRun','enemyBasic') else 'image',
               'key':'frontier-'+slot,'path':'/assets/generated/frontier-run/'+slot+'.png'}
        if entry['type']=='spritesheet':
            sprite=meta['sprite'];w,h,n=(sprite[k] for k in ('frameWidth','frameHeight','frameCount'))
            if not all(type(v)==int and v>0 for v in (w,h,n)) or n<2 or n>(8 if slot=='playerRun' else 64):raise ValueError('Sprite count')
            if im['width']%w or im['height']%h or im['width']//w*(im['height']//h)<n:raise ValueError('Sprite dimensions')
            entry.update({k:sprite[k] for k in ('frameWidth','frameHeight','frameCount','animations')})
            if slot=='enemyBasic':entry['sha256']=sha(target)
        assets[slot]=entry;bindings.append({'asset_id':a['asset_id'],'version':a['version'],'sha256':sha(target),'slot':slot})
    manifest={'schemaVersion':'1.1.0','assets':assets}
    from jsonschema import Draft202012Validator
    Draft202012Validator(json.loads((out/'schemas/asset-manifest.schema.json').read_bytes())).validate(manifest)
    atomic(out/'config/asset-manifest.json',manifest)
    atomic(out/'PROTOTYPE_BINDING.json',{'prototype_only':True,'design_sha256':m['design_sha256'],'bindings':bindings})
    return out
