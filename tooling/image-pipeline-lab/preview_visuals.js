// Host-owned presentation adapter, appended only to an independent lab candidate.
class LabPlayerVisuals {
  constructor(owner) {
    this.owner=owner;this.state=null;
    // Body source coordinates scale with texture pixels. Preserve its legacy
    // world-space rectangle when 96x120 frames replace the old 48x60 frames.
    const body=owner.sprite.body;
    this.logicalBody={width:body.sourceWidth,height:body.sourceHeight,x:body.offset.x,y:body.offset.y};
    this.applyDisplaySize();this.applyPhysicsFrame();
    this.invulnerableUntil=-Infinity;this.damageStartAt=-Infinity;
    this.knockbackUntil=-Infinity;this.knockbackVx=0;
    this.enemyHitReactions=new Map();
    this.kills=0;this.wave=1;this.nextSpawnAt=1200;this.spawnSeq=4;this.lossShown=false;
    this.keys={idle:'lab-player-idle',run:'lab-player-run',airborne:'lab-player-airborne',shoot:'lab-player-shoot'};
    for(const key of Object.values(this.keys))if(!owner.scene.textures.exists(key))throw Error('Missing required lab action '+key);
    this.staticIdle=/*LAB_STATIC_IDLE*/false;
    this.animations={idle:'lab-idle',run:owner.runAnimationKey,airborne:'lab-airborne'};
    for(const state of (this.staticIdle?['airborne']:['idle','airborne']))if(!owner.scene.anims.exists(this.animations[state])){
      owner.scene.anims.create({key:this.animations[state],frames:owner.scene.anims.generateFrameNumbers(this.keys[state],{start:0,end:owner.scene.textures.get(this.keys[state]).frameTotal-2}),frameRate:12,repeat:-1});
    }
    if(!this.animations.run||!owner.scene.anims.exists(this.animations.run))throw Error('Lab Run animation missing');

    const scene=owner.scene;
    this.isTestMode=typeof window!=='undefined'&&new URLSearchParams(window.location?.search||'').get('ogf_test')==='1';
    this.setupBackgroundScale(scene);
    this.setupDisplayPose(scene);
    this.setupSceneHooks(scene);
    this.setupDomOverlay(scene);

    const cam=scene.cameras?.main;
    if(cam){
      this.zoomLevel=1.8;cam.setZoom(this.zoomLevel);
      scene.input?.keyboard?.on('keydown',e=>{
        if(e.key==='='||e.key==='+'){this.zoomLevel=Math.min(3.0,+(this.zoomLevel+0.2).toFixed(1));cam.setZoom(this.zoomLevel);this.refreshOverlayHud();}
        else if(e.key==='-'||e.key==='_'){this.zoomLevel=Math.max(1.0,+(this.zoomLevel-0.2).toFixed(1));cam.setZoom(this.zoomLevel);this.refreshOverlayHud();}
        else if(e.key==='0'){this.zoomLevel=1.8;cam.setZoom(this.zoomLevel);this.refreshOverlayHud();}
      });
    }
  }
  applyDisplaySize(){
    const s=this.owner.sprite,f=s.frame;
    const square=(f.realWidth||f.width)===120&&(f.realHeight||f.height)===120;
    s.setDisplaySize(square?this.owner.config.displayHeight:this.owner.config.displayWidth,this.owner.config.displayHeight);
  }
  applyPhysicsFrame(){
    const s=this.owner.sprite,b=s.body,frame=s.frame;
    const rx=(frame.realWidth||frame.width)/48,ry=(frame.realHeight||frame.height)/60;
    const square=(frame.realWidth||frame.width)===120&&(frame.realHeight||frame.height)===120;
    if(!square&&(![1,2].includes(rx)||![1,2].includes(ry)||rx!==ry))throw Error('Unsupported player sprite resolution');
    const x=this.owner.config.displayWidth/48/Math.abs(s.scaleX),y=this.owner.config.displayHeight/60/Math.abs(s.scaleY);
    b.setSize(this.logicalBody.width*x,this.logicalBody.height*y,false);
    b.setOffset(this.logicalBody.x*x,this.logicalBody.y*y);
  }
  worldBodyGeometry(){
    const s=this.owner.sprite,b=s.body,px=x=>Math.round(x*1e6)/1e6;
    return [px(b.sourceWidth*Math.abs(s.scaleX)),px(b.sourceHeight*Math.abs(s.scaleY)),px(b.offset.x*Math.abs(s.scaleX)),px(b.offset.y*Math.abs(s.scaleY))];
  }
  setupBackgroundScale(scene){
    // Fill the same world rectangle; shrink scenery details rather than the camera.
    // This is a candidate-only presentation layer, never a change to frozen templates.
    const key=scene.resolveTexture?.('background','ogf-background');
    const original=scene.children?.list?.find(c=>c.type==='Image'&&c.texture?.key===key&&c.depth===0);
    if(!original)return;
    const texture=scene.textures.get(key).getSourceImage();
    const backdrop=scene.add.tileSprite(original.x,original.y,original.displayWidth,original.displayHeight,key);
    backdrop.setOrigin(original.originX,original.originY).setDepth(original.depth);
    // Halve the previous 0.8/3 tile scale; retain full-world coverage.
    const backgroundScale=0.8/6;
    backdrop.setTileScale(original.displayWidth/texture.width*backgroundScale,original.displayHeight/texture.height*backgroundScale);
    backdrop.setName('lab-scaled-background');
    original.destroy();this.backgroundVisual=backdrop;
  }
  setupDisplayPose(scene){
    // Idle / Shoot size is visual only. Keep the Arcade sprite and its body at
    // their original dimensions so pose changes cannot alter collisions or feet.
    this.poseVisual=scene.add.image(0,0,this.keys.idle).setDepth(this.owner.sprite.depth).setVisible(false);
    this.poseVisual.setName('lab-player-display-pose');
    // Arcade synchronizes sprite positions in POST_UPDATE, after scene.update.
    const sync=()=>{if(this.state)this.updateDisplayPose(this.state);};
    scene.events.on('postupdate',sync);
    scene.events.once('shutdown',()=>scene.events.off('postupdate',sync));
  }
  updateDisplayPose(state){
    const s=this.owner.sprite,v=this.poseVisual;
    const factor=state==='idle'?(0.9*1.1):state==='shoot'?1.1:1;
    const displayPose=state==='shoot'||(state==='idle'&&this.staticIdle);
    s.setVisible(!displayPose);v.setVisible(displayPose);
    if(!displayPose)return;
    const source=this.owner.scene.textures.get(this.keys[state]).get(0);
    const square=(source.realWidth||source.width)===120&&(source.realHeight||source.height)===120;
    const h=this.owner.config.displayHeight,w=square?h:this.owner.config.displayWidth;
    v.setTexture(this.keys[state],0).setDisplaySize(w*factor,h*factor);
    // Anchor both scaled poses at the original sprite's foot position.
    v.setPosition(s.x,s.y+h*(1-factor)/2).setFlipX(s.flipX).setAlpha(s.alpha).setDepth(s.depth);
    if(s.isTinted)v.setTint(s.tintTopLeft,s.tintTopRight,s.tintBottomLeft,s.tintBottomRight);
    else v.clearTint();
  }
  setupSceneHooks(scene){
    if(!scene)return;
    // 无尽模式下移除 EXIT 终点柱与胜利退出机制
    if(typeof scene.createExitMarker==='function'){
      scene.createExitMarker=()=>{};
    }
    if(!scene._labHooksApplied){
      scene._labHooksApplied=true;
      if(typeof scene.handlePlayerEnemyContact==='function'){
        scene._labOrigContact=scene.handlePlayerEnemyContact.bind(scene);
        scene.handlePlayerEnemyContact=(playerSprite,enemy)=>{
          const lv=scene.playerController?.labVisuals;
          return lv?lv.onEnemyContact(playerSprite,enemy,scene._labOrigContact):scene._labOrigContact(playerSprite,enemy);
        };
      }
      if(typeof scene.updateEnemyMovement==='function'){
        const originalMovement=scene.updateEnemyMovement.bind(scene);
        scene.updateEnemyMovement=()=>{
          originalMovement();
          // Run after AI and far-distance pursuit, so neither cancels hit recoil.
          scene.playerController?.labVisuals?.updateEnemyHitReactions();
        };
      }
      if(typeof scene.handleProjectileEnemy==='function'){
        scene._labOrigHitEnemy=scene.handleProjectileEnemy.bind(scene);
        scene.handleProjectileEnemy=(projectile,enemy)=>{
          const lv=scene.playerController?.labVisuals;
          if(!lv)return scene._labOrigHitEnemy(projectile,enemy);
          const wasActive=enemy?.active,previousHealth=enemy?.getData('health');
          const hitDirection=Math.sign(projectile?.body?.velocity?.x)||Math.sign((enemy?.x||0)-lv.owner.sprite.x)||lv.owner.facing;
          scene._labOrigHitEnemy(projectile,enemy);
          if(wasActive&&enemy.active&&enemy.getData('health')<previousHealth){
            lv.startEnemyHitReaction(enemy,hitDirection);
          }
          if(wasActive&&!enemy.active){
            lv.kills+=1;
            lv.wave=1+Math.floor(lv.kills/4);
          }
        };
      }
      if(typeof scene.finishGame==='function'){
        scene._labOrigFinish=scene.finishGame.bind(scene);
        scene.finishGame=(status,reason)=>{
          const lv=scene.playerController?.labVisuals;
          if(status==='won')return;
          scene._labOrigFinish(status,reason);
          if(status==='lost'&&lv)lv.onPlayerLost();
        };
      }
    }
  }
  setupDomOverlay(scene){
    if(typeof document==='undefined'||!document.body)return;
    document.getElementById('ogf-lab-hud')?.remove();
    document.getElementById('ogf-lab-rank-modal')?.remove();
    const hud=document.createElement('div');
    hud.id='ogf-lab-hud';
    hud.style.cssText='position:fixed;top:10px;left:12px;z-index:9000;background:rgba(15,23,42,0.82);color:#f8fafc;padding:8px 14px;border-radius:10px;border:1px solid rgba(148,163,184,0.3);font:600 13px/1.4 system-ui,sans-serif;pointer-events:none;backdrop-filter:blur(4px);box-shadow:0 4px 12px rgba(0,0,0,0.4)';
    document.body.appendChild(hud);
    this.hudEl=hud;
    this.refreshOverlayHud();
  }
  refreshOverlayHud(){
    if(!this.hudEl)return;
    const s=this.owner.scene;
    const hp=s?.playerHealth??0,maxHp=this.owner.config?.maxHealth??5,score=s?.score??0;
    const alive=typeof s?.getActiveEnemies==='function'?s.getActiveEnemies().length:0;
    const zoom=this.zoomLevel?this.zoomLevel.toFixed(1)+'x':'1.8x';
    this.hudEl.textContent=`❤️ 生命 ${hp}/${maxHp}   |   🌊 第 ${this.wave} 波   |   ⚔️ 击败 ${this.kills}   |   🏆 得分 ${score}   |   👾 场上敌人 ${alive}   |   🔍 视角 ${zoom} (+/-)`;
  }
  startEnemyHitReaction(enemy,direction){
    const scene=this.owner.scene;
    if(!enemy?.active||!enemy.body||scene.gameStatus!=='playing')return;
    const now=scene.time.now,vx=(Math.sign(direction)||1)*150;
    // Fixed impulse, never add to prior velocity; repeated hits cannot stack speed.
    enemy.setVelocity(vx,-170);enemy.setTint(0xffd7a3);
    this.enemyHitReactions.set(enemy,{until:now+180,vx});
    scene.recordEvent?.('enemy_hit_recoil',{enemyId:enemy.getData('enemyId'),vx,vy:-170,durationMs:180});
  }
  updateEnemyHitReactions(){
    const now=this.owner.scene.time.now;
    for(const [enemy,reaction] of this.enemyHitReactions){
      if(!enemy.active||!enemy.body){this.enemyHitReactions.delete(enemy);continue;}
      if(now<reaction.until){enemy.setVelocityX(reaction.vx);}
      else{enemy.clearTint();this.enemyHitReactions.delete(enemy);}
    }
  }
  onEnemyContact(playerSprite,enemy,origContact){
    const scene=this.owner.scene;
    if(!enemy?.active||scene.gameStatus!=='playing')return;
    const now=scene.time.now;
    if(now<this.invulnerableUntil)return;
    const prevHealth=scene.playerHealth;
    origContact(playerSprite,enemy);
    if(scene.playerHealth<prevHealth){
      this.damageStartAt=now;
      this.invulnerableUntil=now+3000;
      if(scene.playerHealth>0&&scene.gameStatus==='playing'){
        const dir=Math.abs(playerSprite.x-enemy.x)>1?(playerSprite.x>enemy.x?1:-1):(-this.owner.facing||-1);
        this.knockbackVx=dir*210;
        this.knockbackUntil=now+240;
        playerSprite.setVelocity(this.knockbackVx,-260);
      }
    }
  }
  maybeSpawnEnemy(now){
    const s=this.owner.scene;
    if(!s||s.gameStatus!=='playing'||!s.enemies||!s.physics?.add?.sprite)return;
    // 确保全图敌人都能持续追踪逼近玩家，不在屏幕外静止发呆
    const px=this.owner.sprite.x;
    for(const enemy of s.getActiveEnemies()){
      if(Math.abs(px-enemy.x)>=600){
        const dir=Math.sign(px-enemy.x)||1;
        enemy.setVelocityX(dir*(enemy.getData('speed')||80));
        enemy.setFlipX(dir<0);
        if(s.enemyAssetMode==='RUN_SPRITESHEET_MODE')enemy.anims?.play('enemyBasicRun',true);
      }
    }
    if(now<this.nextSpawnAt)return;
    const maxActive=Math.min(8,4+Math.floor((this.wave-1)));
    const activeCount=s.getActiveEnemies().length;
    if(activeCount<maxActive){
      this.spawnEndlessEnemy();
    }
    const interval=Math.max(900,2200-(this.wave-1)*180);
    this.nextSpawnAt=now+interval;
  }
  spawnEndlessEnemy(){
    const s=this.owner.scene;
    const worldW=s.physics?.world?.bounds?.width||3600;
    const px=this.owner.sprite.x;
    const side=Math.random()<0.5?1:-1;
    let spawnX=px+side*(360+Math.random()*160);
    if(spawnX<60)spawnX=Math.min(worldW-60,px+420);
    if(spawnX>worldW-60)spawnX=Math.max(60,px-420);
    const enemyTexture=s.resolveTexture('enemyBasic','ogf-enemy');
    const enemy=s.physics.add.sprite(spawnX,438,enemyTexture);
    enemy.setDisplaySize(46,46).setCollideWorldBounds(true).setDepth(9);
    const eTex=s.textures?.get(enemyTexture)?.get(0);
    const fw=eTex?.width||48,fh=eTex?.height||48;
    const ratioX=s.enemyAssetMode==='RUN_SPRITESHEET_MODE'?fw/48:1;
    const ratioY=s.enemyAssetMode==='RUN_SPRITESHEET_MODE'?fh/48:1;
    enemy.body.setSize(34*ratioX,38*ratioY);
    enemy.body.setOffset(6*ratioX,7*ratioY);
    this.spawnSeq+=1;
    const eid=`wave-${this.wave}-${this.spawnSeq}`;
    const hp=2+Math.floor((this.wave-1)/2);
    const spd=Math.min(165,78+(this.wave-1)*10);
    const pts=100+(this.wave-1)*25;
    enemy.setData('enemyId',eid);
    enemy.setData('archetype','walker');
    enemy.setData('health',hp);
    enemy.setData('speed',spd);
    enemy.setData('contactDamage',1);
    enemy.setData('score',pts);
    s.enemies.add(enemy);
    s.recordEvent?.('enemy_spawned',{enemyId:eid,archetype:'walker',wave:this.wave,x:Math.round(spawnX),y:438});
  }
  onPlayerLost(){
    if(this.lossShown)return;
    this.lossShown=true;
    const s=this.owner.scene;
    // 隐藏原版会被放大裁切的结算弹窗节点
    if(s?.children?.list){
      for(const child of s.children.list){
        if(child.depth>=1100)child.setVisible?.(false);
      }
    }
    const payload={score:s?.score??0,kills:this.kills,wave:this.wave,at:Date.now()};
    let rows=[];
    try{rows=JSON.parse(localStorage.getItem('ogf_lab_leaderboard')||'[]');if(!Array.isArray(rows))rows=[];}catch{rows=[];}
    const id='run_'+Math.random().toString(36).slice(2,10);
    const current={id,player_name:'本局挑战',...payload};
    rows.push(current);
    rows.sort((a,b)=>(b.score-a.score)||(b.kills-a.kills)||(a.at-b.at));
    const rank=rows.findIndex(r=>r.id===id)+1;
    rows=rows.slice(0,20);
    try{localStorage.setItem('ogf_lab_leaderboard',JSON.stringify(rows));}catch{}
    const board={current:{...current,rank},entries:rows};
    if(typeof window!=='undefined')window.__OGF_LAB_LEADERBOARD__=board;
    this.renderLeaderboardModal(board);
    if(!this.isTestMode&&typeof fetch==='function'){
      fetch('/api/lab-leaderboard',{
        method:'POST',
        headers:{'Content-Type':'application/json','X-Image-Lab':'1'},
        body:JSON.stringify({score:payload.score,kills:payload.kills,wave:payload.wave,player_name:'探险者'})
      }).then(r=>r.ok?r.json():null).then(remote=>{
        if(remote&&Array.isArray(remote.entries)){
          if(typeof window!=='undefined')window.__OGF_LAB_LEADERBOARD__=remote;
          this.renderLeaderboardModal(remote);
        }
      }).catch(()=>{});
    }
  }
  renderLeaderboardModal(board){
    if(typeof document==='undefined'||!document.body)return;
    document.getElementById('ogf-lab-rank-modal')?.remove();
    const modal=document.createElement('div');
    modal.id='ogf-lab-rank-modal';
    modal.style.cssText='position:fixed;inset:0;z-index:9999;background:rgba(2,6,23,0.78);display:flex;align-items:center;justify-content:center;font-family:system-ui,sans-serif;backdrop-filter:blur(4px)';
    const card=document.createElement('div');
    card.style.cssText='background:#0f172a;border:2px solid #6366f1;border-radius:16px;padding:24px 28px;width:440px;max-width:92vw;color:#f8fafc;box-shadow:0 20px 50px rgba(0,0,0,0.65)';
    const title=document.createElement('h2');
    title.textContent='💀 战斗结束 · 总成绩排行榜';
    title.style.cssText='margin:0 0 12px;font-size:22px;color:#fca5a5;text-align:center';
    const cur=board.current||{score:0,kills:0,wave:1,rank:1};
    const summary=document.createElement('div');
    summary.style.cssText='background:rgba(99,102,241,0.18);border:1px solid #818cf8;border-radius:10px;padding:12px 16px;margin-bottom:16px;text-align:center';
    summary.innerHTML=`<div style="font-size:18px;font-weight:700;color:#fde047">第 ${cur.rank} 名 · 总成绩 ${cur.score} 分</div><div style="font-size:14px;color:#cbd5e1;margin-top:4px">共击败敌人 ${cur.kills} 只 · 坚守至第 ${cur.wave} 波</div>`;
    const list=document.createElement('div');
    list.style.cssText='max-height:220px;overflow-y:auto;margin-bottom:18px;border:1px solid #1e293b;border-radius:8px;background:#020617;padding:8px';
    (board.entries||[]).slice(0,8).forEach((r,idx)=>{
      const row=document.createElement('div');
      const isMe=r.id===cur.id;
      const medal=idx===0?'🥇':idx===1?'🥈':idx===2?'🥉':`#${idx+1}`;
      row.style.cssText=`display:flex;justify-content:space-between;padding:6px 10px;border-radius:6px;font-size:14px;${isMe?'background:rgba(99,102,241,0.3);color:#fde047;font-weight:700':'color:#cbd5e1'}`;
      const left=document.createElement('span');left.textContent=`${medal} ${r.player_name||'玩家'}${isMe?' (本局)':''}`;
      const right=document.createElement('span');right.textContent=`${r.score}分 / ${r.kills}击杀`;
      row.append(left,right);list.appendChild(row);
    });
    const btn=document.createElement('button');
    btn.textContent='🔄 再战一局 (按 R 键)';
    btn.style.cssText='width:100%;padding:12px;background:#10b981;color:#fff;font-size:15px;font-weight:700;border:none;border-radius:8px;cursor:pointer';
    btn.onclick=()=>this.owner.scene?.scene?.restart();
    card.append(title,summary,list,btn);modal.appendChild(card);document.body.appendChild(modal);
  }
  update(time) {
    const o=this.owner,s=o.sprite,b=s.body,sc=o.scene,now=sc?.time?.now??time;
    if(sc?.hudText?.visible)sc.hudText.setVisible(false);
    if(sc?.helpText?.visible)sc.helpText.setVisible(false);
    this.maybeSpawnEnemy(now);
    this.refreshOverlayHud();
    if(now<this.knockbackUntil&&sc?.gameStatus==='playing'){
      if(s.setVelocityX)s.setVelocityX(this.knockbackVx);else b.velocity.x=this.knockbackVx;
    }
    if(now<this.invulnerableUntil&&sc?.gameStatus==='playing'){
      s.setAlpha?.(Math.floor((now-this.damageStartAt)/80)%2===0?0.25:1);
    }else if(s.alpha!==undefined&&s.alpha!==1){
      s.setAlpha?.(1);
    }
    const state=time-o.lastShotAt<100?'shoot':!o.isGrounded()?'airborne':Math.abs(b.velocity.x)>5?'run':'idle';
    const geometry=this.worldBodyGeometry();
    if(this.state!==state){
      s.anims.stop();s.setTexture(this.keys[state],0);this.applyDisplaySize();this.applyPhysicsFrame();this.state=state;
    }
    if(state!=='shoot'&&!(state==='idle'&&this.staticIdle))s.anims.play(this.animations[state],true);
    this.updateDisplayPose(state);
    if(JSON.stringify(geometry)!==JSON.stringify(this.worldBodyGeometry()))throw Error('Lab action changed collision geometry');
  }
}
