"""Internal unreviewed candidate builder. Never calls approved production binding."""
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import zipfile
from uuid import uuid4

from app.prototype.workspace_activity import observe
from app.prototype.registry import PrototypeRegistry,atomic,digest,sha
from app.prototype.image_lab_batches import ORDER,verify_snapshot,batch_order
from app.prototype.image_lab_actions import safe_file
from app.prototype.media import inspect_png,template_png


def visual_source(original,addon):
    anchor='    this.facing = 1;'
    if original.count(anchor)!=1:raise ValueError('Controller initialization anchor changed')
    # Init after input setup, once the existing sprite/body configuration is complete.
    end='      sprint: Phaser.Input.Keyboard.KeyCodes.SHIFT\n    });'
    if original.count(end)!=1:raise ValueError('Controller input anchor changed')
    code=original.replace(end,end+'\n    this.labVisuals = new LabPlayerVisuals(this);')
    run='    if (this.runAnimationKey && this.scene.anims.exists(this.runAnimationKey)) {'
    if code.count(run)!=1:raise ValueError('Controller Run anchor changed')
    code=code.replace(run,'    if (this.labVisuals) {\n      this.labVisuals.update(time);\n    } else '+run.strip())
    return code+'\n'+addon


def browser_script(original,*,static_idle=False):
    """New test profile: preserve old gameplay checks, require the new idle behavior."""
    stopped="check(!stopped.player_animation.isPlaying,'Run animation stops after key release');"
    if original.count(stopped)!=1:raise ValueError('Gameplay profile anchor changed')
    script=original.replace(stopped,"check(stopped.player_animation.isPlaying && stopped.player_animation.key==='lab-idle','Idle must play after Run stops');")
    helper="""
async function labVisual(expected){
 let v;
 for(let i=0;i<25;i++){
  v=await page.evaluate(()=>{const p=window.__OGF_PHASER_GAME__?.scene?.keys?.GameScene?.playerController,s=p?.sprite,b=s?.body;const px=x=>Math.round(x*1e6)/1e6;return {state:p?.labVisuals?.state,texture:s?.texture?.key,frame:s?.frame?.name,playing:s?.anims?.isPlaying,body:b?[px(b.sourceWidth*Math.abs(s.scaleX)),px(b.sourceHeight*Math.abs(s.scaleY)),px(b.offset.x*Math.abs(s.scaleX)),px(b.offset.y*Math.abs(s.scaleY))]:null};});
  if(v&&v.state===expected)break;
  await page.waitForTimeout(20);
 }
 check(v&&v.state===expected,'Actual lab action '+expected+' required');
 check(v.texture==='lab-player-'+expected,'Exact lab action texture required');
 if(expected!=='shoot'){check(v.playing,'Action animation must play');await page.waitForTimeout(120);const next=await page.evaluate(()=>window.__OGF_PHASER_GAME__.scene.keys.GameScene.playerController.sprite.frame.name);check(next!==v.frame,'Action frames must actually advance');}
 return v;
}
"""
    script=script.replace('async function fresh(){',helper+'\nasync function fresh(){')
    script=script.replace('  return read();\n}',"  await page.waitForTimeout(80);await labVisual('idle');return read();\n}",1)
    script=script.replace('  const samples=[];let minimum=',"  await labVisual('airborne');const samples=[];let minimum=",1)
    fire="  await page.keyboard.down('j');await page.waitForTimeout(1100);"
    if script.count(fire)!=1:raise ValueError('Shooting profile anchor changed')
    script=script.replace(fire,"  await page.keyboard.down('j');await labVisual('shoot');await page.waitForTimeout(1050);")
    approach_end='  const end=Date.now()+12000;'
    if script.count(approach_end)!=1:raise ValueError('Approach timeout anchor changed')
    script=script.replace(approach_end,'  const end=Date.now()+28000;')
    exit_case="""      }else if(id===ids[6]){
        item.inputs=['D+J to exit <=18s'];await page.keyboard.down('d');await page.keyboard.down('j');
        const v=await wait(x=>x.snapshot.gameStatus==='won',18000);
        check(v.events.some(x=>x.type==='game_won'),'Win event');
        await page.screenshot({path:output+'/won.png'});result.screenshots.push('won.png');"""
    if script.count(exit_case)!=1:raise ValueError('Exit case anchor changed')
    script=script.replace(exit_case,"""      }else if(id===ids[6]){
        item.inputs=['No EXIT gate & endless enemy spawning'];
        await page.keyboard.down('j');await wait(x=>x.events.some(e=>e.type==='enemy_defeated'),8000);await page.keyboard.up('j');
        const spawned=await wait(x=>x.events.filter(e=>e.type==='enemy_spawned').length>=5,6000);
        check(spawned.snapshot.gameStatus==='playing','No EXIT win gate; endless mode continues');
        check(await page.evaluate(()=>!window.__OGF_PHASER_GAME__.scene.keys.GameScene.children.list.some(c=>c.type==='Text'&&c.text==='EXIT')),'EXIT marker removed');
        await page.screenshot({path:output+'/won.png'});result.screenshots.push('won.png');""")
    loss_check="        check(v.snapshot.player.health===0&&v.events.some(x=>x.type==='game_lost'),'Health zero and loss event');"
    if script.count(loss_check)!=1:raise ValueError('Loss check anchor changed')
    script=script.replace(loss_check,loss_check+"\n        const lb=await page.evaluate(()=>window.__OGF_LAB_LEADERBOARD__);check(lb&&Array.isArray(lb.entries)&&lb.entries.length>=1&&lb.current?.rank>=1,'Endless score leaderboard rank required');")
    repeat_start = "  await fresh();await page.keyboard.down('d');\n  for(let i=0;i<6;i++){"
    if script.count(repeat_start)!=1:raise ValueError('Sprint repetition anchor changed')
    script=script.replace(repeat_start,"  const repeatInitial=await fresh();await page.keyboard.down('j');await page.keyboard.down('d');\n  for(let i=0;i<6;i++){")
    repeat_end="  await page.keyboard.down('Shift');await page.waitForTimeout(70);"
    if script.count(repeat_end)!=1:raise ValueError('Sprint repetition end anchor changed')
    script=script.replace(repeat_end,"  await page.keyboard.up('j');const repeatFinal=await read();item.observations.repeat_precondition={initialHealth:repeatInitial.snapshot.player.health,finalHealth:repeatFinal.snapshot.player.health,damageEvents:repeatFinal.events.filter(e=>e.type==='player_damaged')};check(repeatFinal.snapshot.player.health===repeatInitial.snapshot.player.health&&!repeatFinal.events.some(e=>e.type==='player_damaged'),'Continuous speed measurement requires no contact damage');\n"+repeat_end)
    if static_idle:
        script=script.replace("stopped.player_animation.isPlaying && stopped.player_animation.key==='lab-idle'","!stopped.player_animation.isPlaying").replace('Idle must play after Run stops','Static Idle must stop after Run')
        script=script.replace("if(expected!=='shoot')","if(expected!=='shoot'&&expected!=='idle')")
    return script


def prepare_candidate(reg,batch,out,addon,*,preview_id=None):
    verify_snapshot(reg,batch)
    if batch['status']!='COMPLETED' or batch.get('services_restored') is not True:raise ValueError('Batch not ready')
    if set(batch['children'])!=set(batch_order(batch)):raise ValueError('Wrong action inventory')
    for child in batch['children'].values():
        if child['status']!='COMPLETED':raise ValueError('Incomplete action')
        if not child.get('binding') or not child.get('sprite'):raise ValueError('Missing action binding/sprite')
        for f in child['files']:safe_file(reg.root,f)
    shutil.copytree(reg.root/'runtime/template/game',out)
    if batch.get('workspace_flow_id'):
        design=batch['execution_design']
        if digest(design)!=batch['execution_design_sha256'] or digest(design['execution_config'])!=design['execution_config_sha256']:
            raise ValueError('Workspace execution design changed')
        # Compare the frozen source inventory against the copied real template.
        template=reg.root/'runtime/template'
        if any(sha(template/n)!=h for n,h in design['execution']['files'].items()):
            raise ValueError('Workspace template changed before assembly')
        old=json.loads((out/'config/game-config.json').read_bytes())
        config=design['execution_config']
        allowed=__import__('copy').deepcopy(old)
        allowed['title']=config['title']
        allowed['player']['maxHealth']=config['player']['maxHealth']
        allowed['player']['fireCooldownMs']=config['player']['fireCooldownMs']
        if allowed!=config:raise ValueError('Workspace configuration outside allowed bindings')
        from jsonschema import Draft202012Validator
        Draft202012Validator(json.loads((out/'schemas/game-config.schema.json').read_bytes())).validate(config)
        atomic(out/'config/game-config.json',config)
    preview_id=preview_id or 'preview_'+uuid4().hex
    import re
    if not re.fullmatch('preview_[0-9a-f]{32}',preview_id):raise ValueError('Invalid preview identity')
    relative=Path('assets/generated/lab')/batch['batch_id']/preview_id
    art_dir=out/relative
    entries={};bindings=[]
    def bind(slot,record,key,animated=False,enemy=False,sprite=None):
        p=safe_file(reg.root,record);target=art_dir/(slot+'.png');target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target)
        size=inspect_png(target,transparent=animated or slot in ('playerShoot','projectile'))
        e={'type':'spritesheet' if animated else 'image','key':key,'path':'/'+relative.as_posix()+'/'+slot+'.png'}
        if animated:
            sprite=sprite or {}
            w=sprite.get('frame_width',48);h=sprite.get('frame_height',48 if enemy else 60)
            if (w,h) not in (((48,48),(96,96),(120,120)) if enemy else ((48,60),(96,120),(120,120))):raise ValueError('Unsupported sprite pixel profile')
            grid=batch.get('asset_contract_version')==2
            count=9 if grid else 8
            if sprite.get('frame_count',count)!=count:raise ValueError('Sprite frame count mismatch')
            if (size['width'],size['height'])!=((w*3,h*3) if grid else (w*8,h)):raise ValueError('Animated slot dimensions')
            e.update(frameWidth=w,frameHeight=h,frameCount=count,animations={'run':{'start':0,'end':count-1,'frameRate':12,'repeat':-1}})
            if enemy:e['sha256']=sha(target)
        elif slot in ('playerShoot','playerIdle') and (size['width'],size['height']) not in ((48,60),(96,120),(120,120)):raise ValueError('Static pose pixel profile')
        entries[slot]=e;bindings.append({'slot':slot,'source':record,'copied_sha256':sha(target)})
    for slot,child,key,animated in [('playerRun','player_run','lab-player-run',True),('playerIdle','player_idle','lab-player-idle',True),('playerAirborne','player_airborne','lab-player-airborne',True),('playerShoot','player_shoot','lab-player-shoot',False),('enemyBasic','enemy_run','lab-enemy-run',True)]:
        if child=='player_idle' and batch.get('asset_contract_version')==2:
            bind(slot,batch['selection']['idle']['file'],key,False)
        else:bind(slot,batch['children'][child]['binding'],key,animated,slot=='enemyBasic',batch['children'][child].get('sprite'))
    bind('background',batch['selection']['background']['file'],'lab-background')
    if inspect_png(art_dir/'background.png')['width']!=3600 or inspect_png(art_dir/'background.png')['height']!=540:raise ValueError('Background dimensions')
    for slot,size in [('ground',(64,64)),('projectile',(18,10))]:
        target=art_dir/(slot+'.png');target.write_bytes(template_png(slot));inspect_png(target,size,slot=='projectile')
        entries[slot]={'type':'image','key':'lab-'+slot,'path':'/'+relative.as_posix()+'/'+slot+'.png'}
        bindings.append({'slot':slot,'generator':'prototype-template-png-1','copied_sha256':sha(target)})
    # Validate the original five-slot subset against the unchanged template schema.
    from jsonschema import Draft202012Validator
    manifest={'schemaVersion':'1.1.0','assets':entries}
    base={**manifest,'assets':{k:v for k,v in entries.items() if k in ('playerRun','enemyBasic','background','ground','projectile')}}
    Draft202012Validator(json.loads((out/'schemas/asset-manifest.schema.json').read_bytes())).validate(base)
    atomic(out/'config/asset-manifest.json',manifest)
    player=out/'src/entities/PlayerController.js';player.write_text(visual_source(player.read_text(),addon.replace('/*LAB_STATIC_IDLE*/false','true' if batch.get('asset_contract_version')==2 else 'false')),encoding='utf8')
    html=out/'public/index.html';text=html.read_text().replace('Side-Scroller Shooter Template','Internal Unreviewed Preview')
    if text.count('<body>')!=1:raise ValueError('Preview label insertion anchor changed')
    text=text.replace('<body>','<body><div style="position:fixed;z-index:9999;top:0;right:0;background:#662;color:white">UNREVIEWED INTERNAL PREVIEW</div>')
    html.write_text(text,encoding='utf8')
    from game_bgm import attach_bgm
    attach_bgm(out)
    atomic(out/'PREVIEW_BINDING.json',{'label':'UNREVIEWED_INTERNAL_PREVIEW','batch_id':batch['batch_id'],
        'selection_sha256':batch['selection_sha256'],'bindings':bindings,'assets_approved':False,'production_eligible':False})
    return manifest


def build_preview(store,t,*,record_progress=None):
    from build_game import validate
    root=store.root(t['batch_id']);batch=store.read(t['batch_id']);reg=PrototypeRegistry(root/'data')
    if digest(batch)!=t['request']['batch_sha256']:raise ValueError('Batch changed after assembly request')
    out=root/'previews'/t['preview_id'];assembled=out/'assembled'
    factory=Path(__file__).resolve().parents[2]
    with observe(out, 'architect', '素材绑定、组装与编译中'):
        prepare_candidate(reg,batch,assembled,(factory/'tooling/image-pipeline-lab/preview_visuals.js').read_text(),preview_id=t['preview_id'])
        shutil.copytree(assembled/'src',out/'src')
        sources={p.relative_to(assembled).as_posix():{'sha256':sha(p),'bytes':p.stat().st_size} for p in (assembled/'src').rglob('*.js')}
        source_sha=digest(sources);atomic(out/'harness-source.json',{'files':sources,'tree_sha256':source_sha,'version':'unreviewed-lab-preview-1'})
        with (out/'compile.log').open('x') as log:
            done=subprocess.run(['node',str(reg.root/'runtime/template/build/compile.mjs'),str(ROOT),str(assembled)],cwd=out,stdout=log,stderr=subprocess.STDOUT,timeout=75)
        if done.returncode:raise RuntimeError('Preview compilation failed; see compile.log')
        dist=out/'dist';shutil.copytree(assembled/'assets',dist/'assets')
    report=out/'browser-report';report.mkdir()
    if record_progress is None:
        record_progress=bool(t.get('workspace_flow_id')) and not t.get('execution_mode')
    with observe(out, 'tester', 'Playwright 玩法验收中'):
        value=asyncio.run(validate(reg,dist,report,lab_profile=True,actual_source_sha256=source_sha,
                                 record_progress=record_progress))
        if len(value['cases'])!=10 or any(c['status']!='passed' for c in value['cases']):raise RuntimeError('Preview gameplay gate failed')
    verify_snapshot(reg,batch)
    inventory={p.relative_to(dist).as_posix():{'sha256':sha(p),'bytes':p.stat().st_size} for p in dist.rglob('*') if p.is_file()}
    t.update(source_sha256=source_sha,files=inventory,gameplay_cases=10,play_url='/lab-play/'+t['batch_id']+'/'+t['preview_id']+'/',
             label='UNREVIEWED_INTERNAL_PREVIEW',assets_approved=False)
    with zipfile.ZipFile(out/'game.zip','x',zipfile.ZIP_DEFLATED) as z:
        for name in inventory:z.write(dist/name,name)
    t['download_sha256']=sha(out/'game.zip')
