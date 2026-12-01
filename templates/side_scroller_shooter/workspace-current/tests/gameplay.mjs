// Host-owned ten-case pack. Only keyboard input and reads of real game objects.
import fs from 'node:fs/promises';
import crypto from 'node:crypto';
import { chromium } from 'playwright';
const hash=x=>crypto.createHash('sha256').update(x).digest('hex');
const contract=JSON.parse(await fs.readFile('/output/input-contract.json','utf8'));
const output='/output', origin='http://127.0.0.1:18943';
const ids=['SSS-BOOT-001','SSS-INPUT-002','SSS-JUMP-003','SSS-SHOOT-004','SSS-COMBAT-005','SSS-DAMAGE-006','SSS-EXIT-007','SSS-LOSS-008','SSS-RESTART-009','P334-SPRINT-010'];
const result={schema_version:'phase3-browser-1',source_sha256:contract.source_sha256,browser_run_id:contract.browser_run_id,
  browser_started:false,browser_played:false,deliverable:false,cases:[],runtime_errors:[],console_errors:[],network_errors:[],screenshots:[]};
let browser,context,page;
const check=(ok,message)=>{if(!ok)throw new Error(message);};
const assets=new Map();
for(const [name,info] of Object.entries(contract.files)){
  check(!name.includes('..')&&!name.startsWith('/'),'Invalid asset path');
  const bytes=await fs.readFile('/input/'+name);check(hash(bytes)===info.sha256,'Browser asset hash');assets.set(name,bytes);
}
const readAssetEvidence=()=>page.evaluate(()=>{
  const s=window.__OGF_PHASER_GAME__?.scene?.keys?.GameScene;
  const player=s?.playerController?.sprite;
  return {texture_keys:Object.keys(s?.textures?.list??{}),player_texture:player?.texture?.key,
    player_animation:{key:player?.anims?.currentAnim?.key??null,isPlaying:player?.anims?.isPlaying??false,frame:player?.frame?.name},
    run_animation_exists:s?.anims?.exists('ogf-player-run')??false,
    images:s?.children?.list.filter(x=>x.texture).map(x=>({type:x.type,texture:x.texture.key}))};
});
async function strictSlotEvidence(item){
  const actual=await readAssetEvidence();
  const slots=['playerRun','enemyBasic','background','ground','projectile'];
  const entries=contract.asset_manifest.assets;
  item.observations.asset_contract=contract.asset_manifest;
  item.observations.asset_runtime=actual;
  item.observations.asset_requests=assetRequests;
  const missing=[];
  for(const slot of slots){
    const e=entries[slot];const key=e?.key||'asset-'+slot;
    const assetPath=e?.path?.replace(/^\.\//,'').replace(/^\//,'');
    if(!e?.path||!assets.has(assetPath)||!actual.texture_keys.includes(key)||!assetRequests.includes(assetPath))missing.push(slot);
  }
  check(missing.length===0,'Five REAL file-backed slots required; missing/unloaded: '+missing.join(', ')+'; fallback is not accepted');
}
const assetRequests=[];
const read=()=>page.evaluate(()=>{
  const s=window.__OGF_PHASER_GAME__?.scene?.keys?.GameScene;
  const snap=window.__OGF_GAME__?.getSnapshot();
  return {snapshot:snap,events:window.__OGF_GAME__?.getEvents(),
    native:{player:s?.playerController?.sprite?{x:s.playerController.sprite.x,y:s.playerController.sprite.y,vx:s.playerController.sprite.body?.velocity.x,vy:s.playerController.sprite.body?.velocity.y}:null,
      projectiles:s?.projectiles?.getChildren().filter(x=>x.active).map(x=>({x:x.x,y:x.y,vx:x.body?.velocity.x,gravity:x.body?.allowGravity,damage:x.getData("damage")})),
      enemies:s?.getActiveEnemies().map(x=>({x:x.x,y:x.y})),
      hud:s?.children?.list.filter(x=>x.type==='Text').map(x=>x.text).join(' | ')}};
});
const wait=async(test,timeout=8000)=>{
  const end=Date.now()+timeout;
  while(Date.now()<end){const value=await read();if(test(value))return value;await page.waitForTimeout(50);}
  throw new Error('Timed out waiting for required real game state');
};
async function fresh(){
  if(page)await page.close();page=await context.newPage();
  await page.goto(origin+'/?ogf_test=1',{waitUntil:'load'});
  await wait(x=>x.snapshot?.gameStatus==='playing',10000);
  await wait(x=>x.snapshot.player.grounded);
  return read();
}
async function approach(untilLost=false){
  const initial=(await read()).snapshot.player.health;
  const end=Date.now()+12000;
  while(Date.now()<end){
    const v=await read();
    if(untilLost?v.snapshot.gameStatus==='lost':v.snapshot.player.health<initial){
      await page.keyboard.up('d');await page.keyboard.up('a');return v;
    }
    const enemy=v.native.enemies[0];check(enemy,'Live enemy required for contact');
    const dx=enemy.x-v.native.player.x;
    for(const [key,pressed] of [['d',dx>8],['a',dx< -8]]) await page.keyboard[pressed?'down':'up'](key);
    await page.waitForTimeout(80);
  }
  throw new Error('Contact damage/loss did not occur within 12 seconds');
}

async function jumpMeasure(sprinting){
  const initial=await fresh();
  if(sprinting){await page.keyboard.down('Shift');await page.keyboard.down('d');}
  await page.keyboard.down('Space');await page.waitForTimeout(120);await page.keyboard.up('Space');
  const samples=[];let minimum=initial.native.player.y;
  const end=Date.now()+1500;
  while(Date.now()<end){
    const v=await read();samples.push(v.native.player);minimum=Math.min(minimum,v.native.player.y);
    if(v.native.player.vy>=0&&samples.length>2)break;
    await page.waitForTimeout(15);
  }
  await page.keyboard.up('d');await page.keyboard.up('Shift');
  check(samples.length>2&&minimum<initial.native.player.y-100,'Actual jump apex required');
  return {start_y:initial.native.player.y,min_y:minimum,height:initial.native.player.y-minimum,samples};
}
async function cadenceMeasure(sprinting){
  await fresh();
  if(sprinting){await page.keyboard.down('Shift');await page.keyboard.down('d');}
  await page.keyboard.down('j');await page.waitForTimeout(1100);
  await page.keyboard.up('j');await page.keyboard.up('d');await page.keyboard.up('Shift');
  const v=await read(),shots=v.events.filter(e=>e.type==='player_shot');
  const gaps=shots.slice(1).map((e,i)=>e.atMs-shots[i].atMs);
  check(shots.length>=4&&gaps.every(n=>n>=240&&n<=340),'Configured fire cadence preserved');
  check(v.native.projectiles.length>0&&v.native.projectiles.every(p=>Math.abs(Math.abs(p.vx)-720)<1&&p.gravity===false&&p.damage===1),'Projectile physics and damage preserved');
  if(sprinting)check(v.events.some(e=>e.type==='enemy_hit'&&e.details.damage===1),'Real collision during sprint shooting');
  return {shots,gaps,mean:gaps.reduce((a,b)=>a+b,0)/gaps.length,native:v.native,events:v.events};
}
async function sprintChecks(item){
  item.inputs=['A/D normal','Shift+D','release Shift','Shift+A','Shift only','release direction while Shift','rapid Shift toggles','opposing A+D+Shift','normal/sprint jumps','normal/sprint fire'];
  const observations=[];item.observations.samples=observations;
  async function velocity(label,expected){
    const v=await read();observations.push({label,expected,native:v.native.player});
    check(Math.abs(v.native.player.vx-expected)<1,label+' velocity expected '+expected);
    return v;
  }
  await page.keyboard.down('d');await page.waitForTimeout(100);await velocity('D normal',280);
  await page.keyboard.up('d');await page.waitForTimeout(80);await velocity('D release',0);
  await page.keyboard.down('a');await page.waitForTimeout(100);await velocity('A normal',-280);
  await page.keyboard.up('a');await page.waitForTimeout(80);
  await page.keyboard.down('Shift');await page.waitForTimeout(100);await velocity('Shift only',0);
  await page.keyboard.down('d');await page.waitForTimeout(120);await velocity('Shift+D',420);
  await page.keyboard.up('Shift');await page.waitForTimeout(100);await velocity('release Shift while D',280);
  await page.keyboard.up('d');await page.waitForTimeout(80);await velocity('release D',0);
  await fresh();
  await page.keyboard.down('Shift');await page.keyboard.down('a');await page.waitForTimeout(120);await velocity('Shift+A',-420);
  await page.keyboard.up('Shift');await page.waitForTimeout(80);await velocity('release Shift while A',-280);
  await page.keyboard.up('a');await page.waitForTimeout(70);await velocity('release A',0);
  await fresh();await page.keyboard.down('d');
  for(let i=0;i<6;i++){
    await page.keyboard.down('Shift');await page.waitForTimeout(50);await velocity('repeat sprint '+i,420);
    await page.keyboard.up('Shift');await page.waitForTimeout(50);await velocity('repeat normal '+i,280);
  }
  await page.keyboard.down('Shift');await page.waitForTimeout(70);
  await page.keyboard.up('d');await page.waitForTimeout(80);await velocity('direction release while Shift',0);
  await page.keyboard.down('a');await page.keyboard.down('d');await page.waitForTimeout(100);await velocity('A+D+Shift opposing',0);
  await page.keyboard.up('a');await page.keyboard.up('d');await page.keyboard.up('Shift');
  const normalJump=await jumpMeasure(false),sprintJump=await jumpMeasure(true);
  item.observations.jumps={normal:normalJump,sprint:sprintJump};
  check(Math.abs(normalJump.height-sprintJump.height)<=8,'Sprint must preserve jump height within 8 pixels');
  const normalFire=await cadenceMeasure(false),sprintFire=await cadenceMeasure(true);
  item.observations.fire={normal:normalFire,sprint:sprintFire};
  check(Math.abs(normalFire.mean-sprintFire.mean)<=60,'Sprint must preserve firing cadence');
}


async function sandbox(){
  const own=await fs.readFile('/proc/self/status','utf8');
  const field=(key,pattern='(\\d+)')=>own.match(new RegExp('^'+key+':\\s+'+pattern,'m'))?.[1];
  result.outer_process={uid:field('Uid'),no_new_privs:field('NoNewPrivs'),seccomp_filters:field('Seccomp_filters'),
    cap_eff:field('CapEff','([a-f0-9]+)'),cap_prm:field('CapPrm','([a-f0-9]+)'),cap_bnd:field('CapBnd','([a-f0-9]+)')};
  check(Number(result.outer_process.uid)>0&&result.outer_process.no_new_privs==='1'
    &&['cap_eff','cap_prm','cap_bnd'].every(k=>/^0+$/.test(result.outer_process[k]??'')),'Outer privilege boundary');
  const session=await browser.newBrowserCDPSession();
  try{
    const {arguments:args}=await session.send('Browser.getBrowserCommandLine');
    check(!args.some(x=>['--no-sandbox','--disable-seccomp-filter-sandbox','--disable-namespace-sandbox'].includes(x)),'Sandbox flag forbidden');
    const {processInfo}=await session.send('SystemInfo.getProcessInfo');result.renderer_sandbox=[];
    for(const process of processInfo.filter(x=>x.type==='renderer')){
      const text=await fs.readFile('/proc/'+process.id+'/status','utf8');
      const f=k=>text.match(new RegExp('^'+k+':\\s+(\\d+)','m'))?.[1];
      const info={uid:f('Uid'),seccomp:f('Seccomp'),filters:f('Seccomp_filters'),no_new_privs:f('NoNewPrivs')};
      check(Number(info.uid)>0&&info.seccomp==='2'&&info.no_new_privs==='1'&&Number(info.filters)>Number(result.outer_process.seccomp_filters),'Renderer sandbox boundary');
      result.renderer_sandbox.push(info);
    }
    check(result.renderer_sandbox.length>0,'Missing renderer sandbox evidence');
  }finally{await session.detach();}
}
try{
  browser=await chromium.launch({headless:true,chromiumSandbox:true,args:['--enable-automation'],timeout:20000});
  result.browser_started=true;result.playwright_version=JSON.parse(await fs.readFile('/tool/node_modules/playwright/package.json')).version;
  check(result.playwright_version==='1.64.1','Playwright version');
  context=await browser.newContext({viewport:{width:1100,height:800},serviceWorkers:'block',acceptDownloads:false});
  // Explicit PNGs remain; keep action/DOM traces within the existing 32 MiB cap.
  await context.tracing.start({screenshots:false,snapshots:true,sources:false});
  await context.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),name=url.pathname==='/'?'index.html':url.pathname.slice(1);
    if(url.origin===origin&&name==='favicon.ico')return route.fulfill({status:204,body:''});
    if(url.origin!==origin||req.method()!=='GET'||(url.search&&!(name==='index.html'&&url.search==='?ogf_test=1'))||!assets.has(name)){
      result.network_errors.push({url:req.url(),reason:'out-of-scope'});return route.abort();
    }
    if(/\.(png|jpg|jpeg|webp)$/i.test(name))assetRequests.push(name);
    const type=name.endsWith('.html')?'text/html':name.endsWith('.js')?'text/javascript':'application/octet-stream';
    return route.fulfill({status:200,body:assets.get(name),contentType:type,headers:{
      'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; worker-src 'none'; object-src 'none'"}});
  });
  await context.routeWebSocket('**/*',socket=>{result.network_errors.push({reason:'websocket'});socket.close();});
  context.on('page',p=>{
    p.on('console',m=>{if(m.type()==='error')result.console_errors.push(m.text());});
    p.on('pageerror',e=>result.runtime_errors.push(String(e.stack??e)));
    p.on('requestfailed',r=>result.network_errors.push({url:r.url(),reason:r.failure()?.errorText}));
  });
  for(const id of ids){
    const item={id,status:'failed',inputs:[],observations:{},started_at:new Date().toISOString()};
    const errors=[result.runtime_errors.length,result.console_errors.length,result.network_errors.length];
    try{
      const before=await fresh();item.observations.before=before.snapshot;
      if(id===ids[0]){
        await sandbox();check(before.snapshot.player.active&&before.snapshot.enemiesAlive===4,'Initial entities');
        await page.screenshot({path:output+'/startup.png'});result.screenshots.push('startup.png');
        await strictSlotEvidence(item);
      }else if(id===ids[1]){
        item.inputs=['D 500ms','release','A 300ms','A+D'];await page.keyboard.down('d');await page.waitForTimeout(500);await page.keyboard.up('d');
        let v=await read();check(v.snapshot.player.x>=before.snapshot.player.x+20,'Right movement >=20');
        await page.waitForTimeout(120);check(Math.abs((await read()).native.player.vx)<1,'Release must stop');
        const x=v.snapshot.player.x;await page.keyboard.down('a');await page.waitForTimeout(300);
        check((await read()).snapshot.player.x<x-20,'Left movement');await page.keyboard.down('d');await page.waitForTimeout(100);
        check(Math.abs((await read()).native.player.vx)<1,'Opposing keys must stop');
      }else if(id===ids[2]){
        item.inputs=['Space down for 120ms'];await page.keyboard.down('Space');await page.waitForTimeout(120);await page.keyboard.up('Space');
        check((await read()).snapshot.player.y<before.snapshot.player.y,'Jump upward');
        item.observations.jump_actual=(await read()).snapshot;
        await wait(x=>x.snapshot.player.grounded);
        await page.keyboard.down('d');await page.waitForTimeout(180);
        const moving=await readAssetEvidence();await page.keyboard.up('d');await page.waitForTimeout(100);
        const stopped=await readAssetEvidence();item.observations.external_animation={moving,stopped};
        check(moving.run_animation_exists&&moving.player_texture===(contract.asset_manifest.assets.playerRun?.key||'asset-playerRun')&&moving.player_animation.isPlaying&&moving.player_animation.key==='ogf-player-run','Actual external playerRun animation required, not fallback');
        check(!stopped.player_animation.isPlaying,'Run animation stops after key release');

      }else if(id===ids[3]){
        item.inputs=['J down','read first projectile at 80ms','read same first projectile after another 120ms','continue J until 700ms','release J'];
        await page.keyboard.down('j');await page.waitForTimeout(80);const early=await read();
        await page.waitForTimeout(120);const later=await read();
        item.observations.motion={early:early.native.projectiles,later:later.native.projectiles,expected_vx:720};
        await page.waitForTimeout(500);await page.keyboard.up('j');
        const v=await read();item.observations.projectiles=v.native.projectiles;
        check(v.events.some(x=>x.type==='player_shot'),'Shot event');
        check(v.native.projectiles.some(x=>x.x>before.snapshot.player.x+60&&x.vx>0&&x.gravity===false),'Actual projectile must travel horizontally without gravity');
        const a=early.native.projectiles[0],b=later.native.projectiles[0];
        check(a&&b,'Real projectile present at both samples');
        check(Math.abs(a.vx-720)<1&&Math.abs(b.vx-720)<1,'Velocity equals frozen configuration 720');
        check(a.gravity===false&&b.gravity===false,'Gravity disabled at both samples');
        check(b.x>a.x+30&&Math.abs(b.y-a.y)<1,'Same first projectile advances horizontally with stable y');
        await fresh();
        await page.keyboard.down('d');await page.waitForTimeout(900);await page.keyboard.up('d');
        await page.keyboard.down('a');await page.waitForTimeout(60);await page.keyboard.up('a');await page.waitForTimeout(70);
        const leftBefore=await read();
        check(leftBefore.snapshot.player.facing===-1,'Real left-facing input');
        await page.keyboard.down('j');await page.waitForTimeout(80);const leftEarly=await read();
        await page.waitForTimeout(120);const leftLater=await read();await page.keyboard.up('j');
        item.observations.left_shooting={before:leftBefore.snapshot,early:leftEarly.native.projectiles,later:leftLater.native.projectiles,events:leftLater.events};
        const la=leftEarly.native.projectiles[0],lb=leftLater.native.projectiles[0];
        check(la&&lb&&Math.abs(la.vx+720)<1&&Math.abs(lb.vx+720)<1&&la.gravity===false&&lb.gravity===false,'Left projectile -720 without gravity');
        check(lb.x<la.x-30&&Math.abs(lb.y-la.y)<1&&la.damage===1&&lb.damage===1,'Left projectile real motion and damage');

      }else if(id===ids[4]){
        item.inputs=['J until defeat <=8s'];await page.keyboard.down('j');
        const v=await wait(x=>x.events.some(e=>e.type==='enemy_defeated'),8000);await page.keyboard.up('j');
        check(v.events.some(x=>x.type==='enemy_hit')&&v.snapshot.score>=100,'Hit/defeat/score');
      }else if(id===ids[5]){
        item.inputs=['A/D keyboard approach live enemy'];const v=await approach();
        check(v.events.some(x=>x.type==='player_damaged')&&v.snapshot.player.health<before.snapshot.player.health,'Contact damage');
      }else if(id===ids[6]){
        item.inputs=['D+J to exit <=18s'];await page.keyboard.down('d');await page.keyboard.down('j');
        const v=await wait(x=>x.snapshot.gameStatus==='won',18000);
        check(v.events.some(x=>x.type==='game_won'),'Win event');
        await page.screenshot({path:output+'/won.png'});result.screenshots.push('won.png');
      }else if(id===ids[7]){
        item.inputs=['keyboard maintain contact <=12s'];const v=await approach(true);
        check(v.snapshot.player.health===0&&v.events.some(x=>x.type==='game_lost'),'Health zero and loss event');
        await page.screenshot({path:output+'/loss.png'});result.screenshots.push('loss.png');
      }else if(id===ids[8]){
        item.inputs=['keyboard reach loss','R down/up across frame'];await approach(true);await page.keyboard.press('r',{delay:80});
        const v=await wait(x=>x.snapshot.gameStatus==='playing');
        check(v.snapshot.player.health===v.snapshot.player.maxHealth&&v.snapshot.score===0&&Math.abs(v.snapshot.player.x-120)<3,'Restart initial state');
      }else if(id===ids[9]){
        await sprintChecks(item);
      }
      const after=await read();item.observations.after=after.snapshot;item.observations.events=after.events;item.observations.native=after.native;
      check(after.snapshot.bootErrors.length===0&&after.snapshot.runtimeErrors.length===0,'Boot/runtime errors');
      check(after.events.length<=120,'Bounded event log');
      check(errors.every((n,i)=>n===[result.runtime_errors.length,result.console_errors.length,result.network_errors.length][i]),'Browser console/page/network errors');
      item.status='passed';
    }catch(error){item.error=String(error.message);try{item.observations.failure=(await read()).snapshot;}catch{}}
    finally{item.finished_at=new Date().toISOString();result.cases.push(item);}
  }
  if(page){await page.screenshot({path:output+'/final.png'});result.screenshots.push('final.png');}
  result.browser_played=true;
}catch(error){result.error=String(error.stack??error);}
finally{
  if(context){try{await context.tracing.stop({path:output+'/trace.zip'});}catch{}await context.close().catch(()=>{});}
  if(browser)await browser.close().catch(()=>{});
  result.tests_passed=result.cases.length===10&&result.cases.every(x=>x.status==='passed')&&!result.error&&!result.runtime_errors.length&&!result.console_errors.length&&!result.network_errors.length;
  result.finished_at=new Date().toISOString();result.artifacts=[];
  for(const name of [...new Set([...result.screenshots,'trace.zip'])])try{const bytes=await fs.readFile(output+'/'+name);result.artifacts.push({path:name,bytes:bytes.length,sha256:hash(bytes)});}catch{}
  await fs.writeFile(output+'/result.json',JSON.stringify(result,null,2),{flag:'wx'});
  console.log(JSON.stringify({passed:result.cases.filter(x=>x.status==='passed').length,total:result.cases.length,error:result.error}));
  if(result.error)process.exitCode=1;
}
