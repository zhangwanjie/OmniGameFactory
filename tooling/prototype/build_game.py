"""Build and real ten-case gameplay gate for user-approved prototype assets only."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'backend'))
from app.prototype.registry import atomic,digest,sha
from app.prototype.pipeline import bind_approved
from app.harness.browser_runner import container_arguments,verify_container,image_lock,docker_command,remove_container


async def validate(reg,dist,report,*,lab_profile=False,actual_source_sha256=None,record_progress=False):
    host=report/'host';tool=host/'tooling/browser-test';shutil.copytree(str(ROOT/'tooling/browser-test'),tool)
    original=(reg.root/'runtime/template/tests/gameplay.mjs').read_text(encoding='utf8')
    historical_original=original
    if lab_profile:
        from lab_preview import browser_script
        visual_manifest=json.loads((dist.parent/'assembled/config/asset-manifest.json').read_bytes())
        original=browser_script(original,static_idle=visual_manifest['assets'].get('playerIdle',{}).get('type')=='image')
    script=original.replace("img-src 'self' data:; connect-src 'none'", "img-src 'self' data: blob:; connect-src 'self'")
    if (dist/'assets/bgm/track.mp3').is_file():
        # Local, registered audio only; no external media or relaxed error assertions.
        script=script.replace("worker-src 'none'", "media-src 'self'; worker-src 'none'")
        script=script.replace("name.endsWith('.js')?'text/javascript':'application/octet-stream'", "name.endsWith('.js')?'text/javascript':name.endsWith('.mp3')?'audio/mpeg':'application/octet-stream'")
    anchor='const actual=await readAssetEvidence();'
    extra='''const actual=await readAssetEvidence();
  const enemyFrames=()=>page.evaluate(()=>window.__OGF_PHASER_GAME__.scene.keys.GameScene.getActiveEnemies().map(e=>({key:e.anims?.currentAnim?.key,playing:e.anims?.isPlaying,frame:e.frame?.name})));
  const beforeEnemy=await enemyFrames(); await page.waitForTimeout(180); const afterEnemy=await enemyFrames();
  check(beforeEnemy.some(e=>e.key==='enemyBasicRun'&&e.playing),'Actual enemy Run animation required');
  check(afterEnemy.some((e,i)=>e.key==='enemyBasicRun'&&e.frame!==beforeEnemy[i]?.frame),'Enemy frames must actually advance');'''
    if script.count(anchor)!=1:raise ValueError('Host gameplay test anchor changed')
    script=script.replace(anchor,extra)
    if record_progress:
        from app.prototype.gameplay_progress import instrument_script
        script,progress_case_ids=instrument_script(script)
    (tool/'run.mjs').write_text(script,encoding='utf8')
    atomic(report/'test-source.json',{'original_sha256':__import__('hashlib').sha256(historical_original.encode()).hexdigest(),'actual_sha256':sha(tool/'run.mjs'),
        'preserved_original_assertions':not lab_profile,'profile':'lab-four-actions-1' if lab_profile else 'approved-prototype-1',
        'changed_expectation':'Idle uses the candidate image/animation contract after release' if lab_profile else None,
        'added':'real enemyBasicRun frame advancement within existing BOOT case; lab profile additionally checks actual four-action textures and advancing frames',
        'case_count':10,'display_progress_observation':record_progress})
    name='ogf-browser-'+uuid4().hex;lock=image_lock(host);docker=shutil.which('docker');config=report/'docker-config';config.mkdir()
    files={p.relative_to(dist).as_posix():{'sha256':sha(p),'bytes':p.stat().st_size} for p in dist.rglob('*') if p.is_file()}
    manifest=json.loads((dist.parent/'assembled/config/asset-manifest.json').read_bytes())
    input_contract={'source_sha256':actual_source_sha256 or reg.read()['template_source_sha256'],'browser_run_id':name.removeprefix('ogf-browser-'),
        'files':files,'asset_manifest':manifest,'prototype_only':True,'fixture_only':False}
    atomic(report/'input-contract.json',input_contract)
    if record_progress:
        from app.prototype.gameplay_progress import initialize_progress
        initialize_progress(report,progress_case_ids,input_contract)
    try:
        args=container_arguments(host,report,dist,name,lock['reference'],uid=os.getuid(),gid=os.getgid());await docker_command(docker,config,*args)
        info=json.loads(await docker_command(docker,config,'inspect',name))[0];verify_container(info,host,report,dist,name,lock,os.getuid(),os.getgid())
        atomic(report/'container-policy.json',{'verified':True,'network':'none','nonroot':True,'fixture_only':False})
        p=await asyncio.create_subprocess_exec(docker,'-H','unix:///var/run/docker.sock','--config',str(config),'start','--attach',name,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        out,err=await asyncio.wait_for(p.communicate(),300);atomic(report/'execution.json',{'exit_code':p.returncode,'stdout':out.decode(),'stderr':err.decode()})
        value=json.loads((report/'result.json').read_bytes())
        if p.returncode or len(value['cases'])!=10 or any(c['status']!='passed' for c in value['cases']):
            failed=[c['id']+': '+str(c.get('error') or c['status']) for c in value['cases'] if c['status']!='passed']
            raise RuntimeError('Real gameplay gate failed: '+('; '.join(failed) or 'browser execution/count invalid'))
        return value
    finally:
        await remove_container(docker,config,name);atomic(report/'cleanup.json',{'browser_removed':True})


def _build(reg):
    # bind_approved performs approval, provenance, real-file, dimensions and schema gates first.
    assembled=bind_approved(reg)
    build_dir=reg.root/'runtime'/('build-'+uuid4().hex);build_dir.mkdir()
    shutil.copytree(assembled,build_dir/'assembled')
    # Presentation branding only, on the new candidate; core JS/config remain unchanged.
    html=build_dir/'assembled/public/index.html';text=html.read_text(encoding='utf8').replace('Side-Scroller Shooter Template','Frontier Run').replace('SIDE-SCROLLER SHOOTER','Frontier Run');html.write_text(text,encoding='utf8')
    from game_bgm import attach_bgm
    attach_bgm(build_dir/'assembled')
    shutil.copytree(assembled/'src',build_dir/'src')
    sources={p.relative_to(assembled).as_posix():{'sha256':sha(p),'bytes':p.stat().st_size} for p in (assembled/'src').rglob('*.js')}
    if digest(sources)!=reg.read()['template_source_sha256']:raise ValueError('Game source changed')
    atomic(build_dir/'harness-source.json',{'files':sources,'tree_sha256':digest(sources),'version':'frontier-run-prototype'})
    log=build_dir/'compile.log'
    with log.open('x') as f:
        p=subprocess.run(['node',str(reg.root/'runtime/template/build/compile.mjs'),str(ROOT),str(build_dir/'assembled')],cwd=build_dir,stdout=f,stderr=subprocess.STDOUT,timeout=75)
    if p.returncode:raise RuntimeError('Game compilation failed; see '+str(log))
    dist=build_dir/'dist';shutil.copytree(assembled/'assets',dist/'assets')
    report=reg.root/'reports'/('gameplay-'+uuid4().hex);report.mkdir()
    value=asyncio.run(validate(reg,dist,report))
    inventory={p.relative_to(dist).as_posix():{'sha256':sha(p),'bytes':p.stat().st_size} for p in dist.rglob('*') if p.is_file()}
    binding=json.loads((assembled/'PROTOTYPE_BINDING.json').read_bytes())
    def activate(m):
        for item in binding['bindings']:
            current=m['assets'][item['slot']][-1]
            if current['asset_id']!=item['asset_id'] or current['review_status']!='APPROVED':raise ValueError('Asset versions changed during build/test')
        m['active_runtime']={'dist':dist.relative_to(reg.root).as_posix(),'files':inventory,'gameplay_report':report.relative_to(reg.root).as_posix()}
        m['project_status']='GAME_PLAYABLE_REVIEWED_ASSETS';reg.event(m,'prototype.gameplay_passed',cases=10,dist=m['active_runtime']['dist'])
    reg.change(activate)
    return {'prototype_only':True,'play_url':'/play/','gameplay_passed':len(value['cases']),'runtime':str(dist)}


def build(reg):
    # A double click cannot spawn parallel builders or replace an existing result.
    lock=reg.root/'runtime/assembly.lock'
    try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:raise ValueError('A prototype assembly is already running; inspect before retry')
    try:
        os.write(fd,str(os.getpid()).encode());os.close(fd)
        return _build(reg)
    finally:lock.unlink()
