// Versioned idle artwork and execution-driven UI animation. No generation here.
(() => {
  const sprites=new Map(),working=new Map(),speaking=new Map(),workConfigured=new Set(['planner','artist']);
  const url=(id,path)=>id==='distribution'?'/'+path:'/agent-animation-media/'+id+'/'+path.split('/').map(encodeURIComponent).join('/');
  let data=null,signature='',online=false,refreshing=false,panelDirty=true;
  window.OGFAgentSprites={setSpeaking(role,value,duration=3000){speaking.set(role,{active:Boolean(value),since:performance.now(),until:performance.now()+Math.min(20000,Math.max(0,duration))});},setWorking(role,value){
    const old=working.get(role);working.set(role,{active:Boolean(value),since:old?.active&&value?old.since:performance.now(),until:performance.now()+8000});
  }};
  function loading(role,phase='loading'){
    const a=document.querySelector('[data-agent="'+role+'"]'),e=a?.querySelector('.agent-loader');if(!e)return;
    e.hidden=phase==='ready';e.classList.toggle('is-unavailable',phase==='unavailable');
    e.querySelector('.agent-loader-label').textContent=phase==='unavailable'?'形象暂未载入':'形象加载中';a.setAttribute('aria-busy',String(phase==='loading'));
  }
  function ensure(role){
    if(sprites.has(role))return sprites.get(role);
    const original=document.querySelector('[data-agent="'+role+'"] img'),canvas=document.createElement('canvas');
    canvas.width=canvas.height=320;canvas.className='agent-sprite';canvas.setAttribute('aria-label',original.alt);
    original.after(canvas);original.hidden=true;const v={canvas,original,frame:null};sprites.set(role,v);return v;
  }
  function draw(time){
    if(!document.hidden&&!window.OGFMeetingPresentation?.isActive())for(const [role,s] of sprites){
      const w=working.get(role),speech=speaking.get(role);
      const liveSpeech=online&&speech?.active&&time<speech.until;
      const liveWork=online&&w?.active&&time<w.until;
      let mode='waiting',image=s.idle,frame=0,index=0;
      if(liveSpeech){if(s.image){mode='speaking';image=s.image;frame=Math.floor((time-speech.since)/62.5)%16;}}
      else if(liveWork&&s.work?.length){mode='working';index=Math.floor((time-w.since)/3000)%s.work.length;image=s.work[index];frame=Math.floor((time-w.since)/62.5)%16;}
      else if(liveWork&&!workConfigured.has(role)&&s.image){mode='working';image=s.image;frame=Math.floor((time-w.since)/62.5)%16;}
      if(!image)image=s.image;
      if(!image)continue;
      const stamp=mode+':'+index+':'+frame+':'+(mode==='waiting'?s.canvas.dataset.idleVersion||'':'');
      if(s.frame===stamp)continue;
      const ctx=s.canvas.getContext('2d');ctx.clearRect(0,0,320,320);
      if(image===s.idle)ctx.drawImage(image,0,0,320,320);
      else ctx.drawImage(image,(frame%4)*320,Math.floor(frame/4)*320,320,320,0,0,320,320);
      s.frame=stamp;s.canvas.dataset.presentation=mode;

    }
    requestAnimationFrame(draw);
  }
  requestAnimationFrame(draw);
  function matchesReference(role,animation){const sha=document.querySelector('[data-agent="'+role+'"] img')?.dataset.referenceSha256;return !sha||animation?.source?.original?.sha256===sha;}
  async function fallback(role){const s=ensure(role);loading(role,s.idle||s.image?'ready':'unavailable');}
  async function loadIdle(){
    try{
      const r=await fetch('/assets/agent_idle_manifest.json');if(!r.ok)throw Error('Waiting manifest unavailable');const m=await r.json();
      await Promise.allSettled(Object.entries(m.roles).map(async([role,entry])=>{
        try{
          const current=document.querySelector('[data-agent="'+role+'"] img')?.dataset.referenceSha256;
          if(entry.character_reference_sha256!==current)throw Error('Waiting character reference mismatch');
          const res=await fetch('/'+entry.path);if(!res.ok)throw Error('Waiting image unavailable');const bytes=await res.arrayBuffer();
          const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(x=>x.toString(16).padStart(2,'0')).join('');if(hash!==entry.sha256)throw Error('Waiting image SHA mismatch');
          const blob=URL.createObjectURL(new Blob([bytes],{type:'image/png'})),im=new Image();
          try{im.src=blob;await im.decode();}finally{URL.revokeObjectURL(blob);}
          if(im.naturalWidth!==320||im.naturalHeight!==320)throw Error('Waiting canvas mismatch');
          const s=ensure(role);s.idle=im;s.frame=null;s.canvas.dataset.idleVersion=String(entry.version);loading(role,'ready');
        }catch(e){console.warn(role,e.message);void fallback(role);}
      }));
    }catch(e){console.warn(e.message);}
  }
  const idleReady=loadIdle();
  async function loadWork(){
    await idleReady;
    try{
      const response=await fetch('/assets/agent_work_motion_manifest.json',{cache:'no-store'});
      if(response.status===404)return;if(!response.ok)throw Error('Work motion manifest unavailable');
      const manifest=await response.json();if(manifest.schema!=='ogf-workspace-work-motion-1')throw Error('Work motion contract invalid');
      for(const [role,entries] of Object.entries(manifest.roles)){
        if(!['planner','artist'].includes(role))continue;workConfigured.add(role);const loaded=[];
        for(const entry of entries){
          if(!matchesReference(role,entry.animation)||entry.animation.purpose!=='silent_work_motion'||entry.animation.columns!==4||entry.animation.rows!==4||entry.animation.frame_count!==16||entry.animation.fps!==16)throw Error('Work motion reference/layout mismatch');
          const res=await fetch('/'+entry.sheet.path);if(!res.ok)throw Error('Work motion sheet unavailable');const bytes=await res.arrayBuffer();
          const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(x=>x.toString(16).padStart(2,'0')).join('');if(hash!==entry.sheet.sha256)throw Error('Work motion sheet SHA mismatch');
          const blob=URL.createObjectURL(new Blob([bytes],{type:'image/png'})),im=new Image();
          try{im.src=blob;await im.decode();}finally{URL.revokeObjectURL(blob);}
          if(im.naturalWidth!==1280||im.naturalHeight!==1280)throw Error('Work motion canvas mismatch');loaded.push(im);
        }
        const sprite=ensure(role);sprite.work=loaded;sprite.frame=null;sprite.canvas.dataset.workCandidates=entries.map(e=>e.candidate_key).join(',');
      }
    }catch(e){console.warn('Work animation unavailable; waiting image retained',e.message);}
  }
  void loadWork();
  async function activate(approved){
    // Waiting art has priority; a large sheet must never block the initial avatar.
    await idleReady;
    await Promise.allSettled(Array.from(document.querySelectorAll('.agent[data-agent]'),async agent=>{
      const role=agent.dataset.agent,a=approved[role],s=ensure(role);
      if(!a||!matchesReference(role,a.animation)){s.image=null;s.sha=null;s.frame=null;await fallback(role);return;}
      if(s.sha===a.asset_sha256)return;
      const image=new Image();image.decoding='async';image.fetchPriority='low';image.src=url(a.batch_id,a.sheet.path);
      try{await image.decode();if(image.naturalWidth!==1280||image.naturalHeight!==1280||a.animation.fps!==16||a.animation.columns!==4||a.animation.rows!==4)throw Error('Invalid sprite layout');s.image=image;s.sha=a.asset_sha256;s.canvas.dataset.speakingSha=a.asset_sha256;s.frame=null;loading(role,'ready');}
      catch(e){await fallback(role);console.warn('Agent animation fallback',role,e.message);}
    }));
  }
  async function post(path,value){
    const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Image-Lab':'1'},body:JSON.stringify(value)});
    const v=await r.json();if(!r.ok)throw Error(v.error||'提交失败');return v;
  }
  const el=(tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e;};
  async function submit(phase) {
    const b=document.querySelector(phase==='pilot'?'#agent-pilot':'#agent-remaining');b.disabled=true;
    try {await post('/api/agent-animations',{request_id:crypto.randomUUID(),phase});await refresh();}
    catch(e){document.querySelector('#agent-animation-status').textContent=e.message;b.disabled=false;}
  }
  document.querySelector('#agent-pilot').onclick=()=>submit('pilot');
  document.querySelector('#agent-remaining').onclick=()=>submit('remaining');
  function panel() {
    const host=document.querySelector('#agent-animation-results');host.replaceChildren();
    for(const t of data.batches)for(const [role,c] of Object.entries(t.children)) {
      const card=el('article');card.className='card';card.append(el('h3',c.name+' · v'+c.version),el('p',c.status+' · '+c.stage+' · '+c.review.decision));
      if(data.display?.[role]?.batch_id===t.agent_animation_id && data.display[role].display_mode==='USER_REQUESTED_PREVIEW')card.append(el('p','已按本轮指令更新到工作台预览；尚未人工审核动作质量。'));
      if(!matchesReference(role,c.animation))card.append(el('p','原图已更新，此历史动画不再用于当前角色。'));
      card.append(el('p','Qwen '+c.qwen_calls+' 次 / H3 '+c.h3_calls+' 次；'+(t.services_restored?'服务已恢复':'等待服务恢复')));
      if(t.error||c.error)card.append(el('pre',c.error||t.error));
      const files=c.files||[],row=el('div');row.className='agent-animation-media';
      const source=el('img');window.OGFWorkspaceMedia.defer(source,url(t.agent_animation_id,c.source.path));source.alt='原始 Agent 参考图';row.append(source);
      for(const name of ['talk.mp4','sheet.png','preview.webp','mask-00.png']) {
        const f=files.find(x=>x.path.endsWith('/'+name));if(!f)continue;
        const item=el(name.endsWith('.mp4')?'video':'img');window.OGFWorkspaceMedia.defer(item,url(t.agent_animation_id,f.path));
        if(item.tagName==='VIDEO'){item.controls=true;item.loop=true;item.muted=true;item.playsInline=true;}
        else item.alt=name==='sheet.png'?'1280×1280 方形透明精灵图':name==='mask-00.png'?'逐像素透明度蒙版：白色保留，黑色移除，灰色半透明':'16 FPS 循环预览';row.append(item);
      }
      card.append(row);
      const links=el('p');
      for(const f of files.filter(f=>/\/(raw.mp4|talk.mp4|sheet.png|animation.json|quality.json|preview.webp|mask-\d{2}.png)$/.test(f.path))) {
        const a=el('a',f.path.split('/').at(-1)+' ');a.href=url(t.agent_animation_id,f.path);a.target='_blank';a.rel='noopener';links.append(a);
      }card.append(links);
      if(c.prompt){const d=el('details');d.append(el('summary','固定提示词与来源 SHA'),el('pre',c.prompt+'\n\n'+c.source.sha256+'\n'+(c.asset_sha256||'')));card.append(d);}
      if(c.status==='COMPLETED'&&t.services_restored&&c.review.decision==='PENDING_REVIEW') {
        card.append(el('p','请检查：人物一致性、嘴部运动、绿色服装、发丝和道具边缘、构图、循环接缝。通过后在办公室启用本套动画。'));
        for(const [decision,label] of [['APPROVED','确认并启用'],['REJECTED','不通过']]) {
          const b=el('button',label);b.onclick=async()=>{b.disabled=true;try{await post('/api/agent-animations/'+t.agent_animation_id+'/'+role+'/review',{request_id:crypto.randomUUID(),decision,asset_sha256:c.asset_sha256});signature='';await refresh();}catch(e){alert(e.message);b.disabled=false;}};card.append(b);
        }
      }
      host.append(card);
    }
  }
  function visiblePanel(){
    if(data&&panelDirty&&!document.querySelector('#agent-animations-pane').hidden){panel();panelDirty=false;}
  }
  window.addEventListener('ogf:viewchange',visiblePanel);
  async function refresh(){
    if(refreshing)return;
    refreshing=true;
    try{
      const r=await fetch('/api/agent-animations',{cache:'no-store',priority:'high',signal:AbortSignal.timeout(30000)});const v=await r.json();if(!r.ok)throw Error(v.error||'状态读取失败');
      data=v;online=true;const mediaActivation=activate(v.display||v.approved);
      const next=JSON.stringify(v);if(next!==signature){signature=next;panelDirty=true;}visiblePanel();
      document.querySelector('#agent-pilot').disabled=!v.can_generate_pilot||v.paused||v.halted;
      document.querySelector('#agent-remaining').disabled=!v.can_generate_remaining||v.paused||v.halted;
      document.querySelector('#agent-animation-status').textContent=v.halted?'队列已阻断，请保留现场':v.paused?'队列已暂停':v.batches.some(t=>['QUEUED','RUNNING'].includes(t.status))?'复用现有串行队列，正在制作':Object.values(v.display||{}).some(a=>a.display_mode==='USER_REQUESTED_PREVIEW')?'本轮动画预览已更新，尚待人工质量复核；任务状态独立显示':'等待时显示休息图；实际执行对应阶段时播放动画';
      window.dispatchEvent(new CustomEvent('ogf:agentanimations',{detail:v}));
      await mediaActivation;
    }catch(e){online=false;working.clear();speaking.clear();for(const agent of document.querySelectorAll('.agent[data-agent]'))void fallback(agent.dataset.agent);document.querySelector('#agent-animation-status').textContent=e.message;}
    finally{refreshing=false;}
  }
  window.addEventListener('offline',()=>{online=false;working.clear();speaking.clear();});
  window.addEventListener('ogf:connection-error',()=>{online=false;working.clear();speaking.clear();});
  refresh();setInterval(refresh,4000);
})();
