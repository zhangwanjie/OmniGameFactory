// Presentation only. All commands continue through the existing lab scripts/API.
(() => {
  // One shared atlas request, deterministic role tiles; never enters the sprite/fallback map.
  const workstationRoles=['planner','artist','architect','tester'];
  const workstationAtlas=new Image();workstationAtlas.decoding='async';
  workstationAtlas.onload=()=>{
    const tileWidth=workstationAtlas.naturalWidth/2,tileHeight=workstationAtlas.naturalHeight/2;
    if(tileWidth!==tileHeight||!Number.isInteger(tileWidth))return;
    for(const [index,role] of workstationRoles.entries()){
      const host=document.querySelector('[data-agent="'+role+'"]');
      if(!host||host.querySelector('.agent-environment'))continue;
      const tile=document.createElement('canvas');tile.width=tile.height=320;
      tile.className='agent-environment';tile.setAttribute('aria-hidden','true');
      tile.dataset.workstation=role;tile.dataset.atlasTile=String(index);
      const ctx=tile.getContext('2d');
      ctx.drawImage(workstationAtlas,(index%2)*tileWidth,Math.floor(index/2)*tileHeight,tileWidth,tileHeight,0,0,320,320);
      // Soft outer edges merge the tiled environments into the shared architecture.
      ctx.globalCompositeOperation='destination-in';
      for(const vertical of [false,true]){
        const fade=ctx.createLinearGradient(0,0,vertical?0:320,vertical?320:0);
        fade.addColorStop(0,'transparent');fade.addColorStop(.07,'white');
        fade.addColorStop(.93,'white');fade.addColorStop(1,'transparent');
        ctx.fillStyle=fade;ctx.fillRect(0,0,320,320);
      }
      host.prepend(tile);
    }
  };
  workstationAtlas.src='/assets/office_workstations.png';
  const pendingMedia=new Set();
  const mediaObserver=new IntersectionObserver(entries=>{
    for(const entry of entries){
      const item=entry.target;
      if(!entry.isIntersecting||item.closest('[data-pane]')?.hidden)continue;
      if(item.dataset.mediaSrc){item.src=item.dataset.mediaSrc;delete item.dataset.mediaSrc;}
      mediaObserver.unobserve(item);pendingMedia.delete(item);
    }
  },{rootMargin:'120px'});
  window.OGFWorkspaceMedia={defer(item,src){
    if(item.tagName==='VIDEO')item.preload='none';
    else{item.loading='lazy';item.decoding='async';}
    item.dataset.mediaSrc=src;pendingMedia.add(item);mediaObserver.observe(item);
    return item;
  }};
  new MutationObserver(()=>{
    for(const item of pendingMedia)if(!item.isConnected){mediaObserver.unobserve(item);pendingMedia.delete(item);}
  }).observe(document.body,{childList:true,subtree:true});
  const $ = s => document.querySelector(s);
  let trials = [], batches = [], previews = [], connected = false, agentAnimations = [];
  function view(name) {
    document.querySelectorAll('[data-pane]').forEach(p => p.hidden = p.dataset.pane !== name);
    document.querySelectorAll('[data-view]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.view === name)));
    window.dispatchEvent(new CustomEvent('ogf:viewchange',{detail:{name}}));
  }
  document.querySelectorAll('[data-view]').forEach(b => b.onclick = () => view(b.dataset.view));
  document.querySelectorAll('.agent').forEach(b => {
    b.onclick = () => view('output');
    b.onkeydown = e => {if (e.key === 'Enter' || e.key === ' ') {e.preventDefault();b.click();}};
  });
  function state(role, active, label) {
    const agent = document.querySelector('[data-agent="'+role+'"]');
    active = Boolean(active);
    agent.classList.toggle('working', active);
    window.OGFAgentSprites?.setWorking(role, active);
    const idle=!active&&label==='等待任务';
    const lower=agent.querySelector('.agent-state');lower.textContent='等待任务';lower.hidden=!idle;
    let task=agent.querySelector('.agent-task-speech');
    if(!task){task=document.createElement('aside');task.className='agent-speech agent-task-speech';task.setAttribute('aria-live','polite');agent.append(task);}
    const text=active?(label||'任务进行中'):(label||'等待任务');
    if(task.dataset.label!==text||task.dataset.active!==String(active)){
      task.dataset.label=text;task.dataset.active=String(active);task.replaceChildren(document.createTextNode(text));
      if(active){const dots=document.createElement('span');dots.dataset.liveDots='1';dots.setAttribute('aria-hidden','true');task.append(dots);}
    }
    task.hidden=idle;
  }
  // Speech is a presentation of persisted turns, never a task or a model request.
  const bubbles=new Map();
  for(const role of workstationRoles){
    const node=document.createElement('aside');node.className='agent-speech';node.hidden=true;
    node.setAttribute('aria-live','polite');node.setAttribute('aria-atomic','true');
    const title=document.createElement('b'),text=document.createElement('p');node.append(title,text);
    document.querySelector('[data-agent="'+role+'"]').append(node);
    bubbles.set(role,{node,title,text,timer:null,key:null,full:''});
  }
  function stopTyping(v){if(v.timer){clearInterval(v.timer);v.timer=null;}if(!v.node.classList.contains('thinking'))v.text.textContent=v.full;}
  function clearSpeech(){for(const [role,v] of bubbles){stopTyping(v);window.OGFAgentSprites?.setSpeaking(role,false);v.node.hidden=true;v.key=null;document.querySelector('[data-agent="'+role+'"]').classList.remove('has-dialogue');}}
  function speech(role,kind,text,key){
    const v=bubbles.get(role);if(!v)return;
    v.node.hidden=false;v.node.classList.toggle('thinking',kind==='thinking');
    document.querySelector('[data-agent="'+role+'"]').classList.add('has-dialogue');
    if(v.key===key)return;stopTyping(v);v.key=key;v.full=text;window.OGFAgentSprites?.setSpeaking(role,kind==='reply',Math.min(12000,Math.max(1500,Array.from(text).length*17.5)));
    const roleNames={planner:'游戏策划 Agent',artist:'美术 Agent',architect:'技术架构师 Agent',tester:'测试工程师 Agent'};v.title.textContent=roleNames[role]+(kind==='thinking'?' · 正在构思':' · 发言');v.text.textContent='';
    if(kind==='thinking'){
      v.text.setAttribute('aria-label','正在整理意见');
      for(let i=0;i<3;i++){const dot=document.createElement('i');dot.setAttribute('aria-hidden','true');v.text.append(dot);}
    }else{
      v.text.removeAttribute('aria-label');
      const chars=Array.from(text);
      if(document.hidden||matchMedia('(prefers-reduced-motion: reduce)').matches){v.text.textContent=text;return;}
      let i=0;v.timer=setInterval(()=>{i=Math.min(chars.length,i+2);v.text.textContent=chars.slice(0,i).join('');if(i===chars.length){clearInterval(v.timer);v.timer=null;}},35);
    }
  }
  window.addEventListener('ogf:dialogue',e=>{
    const d=e.detail;if(!d){clearSpeech();return;}
    const turns=d.turns||[],latest=new Map(),visible=new Set();
    for(const [index,turn] of turns.entries())if(bubbles.has(turn.role))latest.set(turn.role,{...turn,index});
    for(const [role,turn] of latest){
      speech(role,'reply',turn.text,d.flowId+':'+turn.index+':'+role+':'+turn.text);visible.add(role);
    }
    if(d.activeRole&&!latest.has(d.activeRole)&&bubbles.has(d.activeRole)){
      speech(d.activeRole,'thinking','',d.flowId+':thinking:'+turns.length+':'+d.activeRole);visible.add(d.activeRole);
    }
    for(const [role,v] of bubbles)if(!visible.has(role)){stopTyping(v);window.OGFAgentSprites?.setSpeaking(role,false);v.node.hidden=true;v.key=null;document.querySelector('[data-agent="'+role+'"]').classList.remove('has-dialogue');}
  });
  function pauseSpeech(){for(const [role,v] of bubbles){stopTyping(v);window.OGFAgentSprites?.setSpeaking(role,false);}}
  window.addEventListener('ogf:connection-error',pauseSpeech);
  window.addEventListener('offline',pauseSpeech);
  document.addEventListener('visibilitychange',()=>{if(document.hidden){for(const v of bubbles.values())stopTyping(v);}});
  let activityFreshUntil=0,activityPolling=false,discussionRole=null,lastActivity=null,imageTask=null,imageTaskFreshUntil=0;
  function showActivity(){
    if(!lastActivity)return;
    // A RUNNING image task still owns preparation/finalization work between
    // inference observations. Keep one responsible role visible, with an honest
    // task label; observed inference/checking roles always take precedence.
    const responsible=window.OGFWorkspaceFlowOnline&&performance.now()<imageTaskFreshUntil&&imageTask&&!workstationRoles.some(r=>lastActivity[r].working);
    for(const role of workstationRoles){
      const v=lastActivity[role],demo=window.OGFWorkspaceFlowOnline&&role===discussionRole;
      const owned=responsible&&imageTask.role===role;
      state(role,v.working||demo||owned,v.working?v.label:owned?imageTask.label:demo?'讨论方案中':v.label);
    }
  }
  window.addEventListener('ogf:flow-presentation',e=>{
    if((window.OGFWorkspaceConnectionPolicy?.().mode||'input')==='input'){clearActivity('等待任务');return;}
    imageTask=e.detail?.connected?e.detail.imageTask:null;imageTaskFreshUntil=imageTask?performance.now()+5000:0;showActivity();
    if(e.detail?.connected&&!lastActivity)void refreshActivity();
  });
  window.addEventListener('ogf:discussion',e=>{discussionRole=e.detail.role;showActivity();});
  const clearActivity=label=>{activityFreshUntil=0;lastActivity=null;discussionRole=null;imageTask=null;imageTaskFreshUntil=0;for(const role of workstationRoles)state(role,false,label);};
  const connectionPolicy=()=>window.OGFWorkspaceConnectionPolicy?.()||{mode:'input',timeoutMs:30000};
  const connectionLabel=()=>connectionPolicy().mode==='input'?'等待任务':'连接中断';
  window.addEventListener('ogf:connection-error',()=>clearActivity(connectionLabel()));
  async function refreshActivity(){
    if(connectionPolicy().mode==='input'){clearActivity('等待任务');return;}
    if(activityPolling)return;activityPolling=true;
    try{
      if(window.OGFWorkspaceFlowOnline===false)throw Error('Flow status disconnected');
      const response=await fetch('/api/workspace-activity',{cache:'no-store',priority:'high',signal:AbortSignal.timeout(connectionPolicy().timeoutMs)});
      if(!response.ok)throw Error('Activity unavailable');const value=await response.json();
      if(connectionPolicy().mode==='input'){clearActivity('等待任务');return;}
      if(value.schema!=='ogf-workspace-activity-1')throw Error('Activity contract mismatch');
      activityFreshUntil=performance.now()+16000;
      for(const role of workstationRoles){const v=value.roles[role];if(!v||typeof v.working!=='boolean')throw Error('Invalid activity');}lastActivity=value.roles;showActivity();
    }catch{clearActivity(connectionLabel());}finally{activityPolling=false;}
  }
  window.addEventListener('offline',()=>clearActivity(connectionLabel()));
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){clearActivity(connectionPolicy().mode==='input'?'等待任务':'状态核对中');void refreshActivity();}});
  setInterval(()=>{if(activityFreshUntil&&performance.now()>activityFreshUntil)clearActivity('状态已过期');else if(imageTask&&performance.now()>imageTaskFreshUntil){imageTask=null;showActivity();}},500);
  void refreshActivity();setInterval(refreshActivity,4000);
})();
