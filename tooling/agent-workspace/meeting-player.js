// Display only: persisted flow state owns the transition, never starts a Job.
(() => {
  const office=document.querySelector('.office'),grid=office.querySelector('.agent-grid');
  const layer=document.createElement('div');layer.className='meeting-layer';layer.hidden=true;
  const canvas=document.createElement('canvas');canvas.width=512;canvas.height=288;
  canvas.setAttribute('aria-label','四位 Agent 正在讨论游戏方案');
  const message=document.createElement('p');message.className='meeting-loading';message.setAttribute('role','status');
  layer.append(canvas,message);office.append(layer);
  let preloadStarted=false;
  let active=false,loaded=false,failed=false,image=null,meta=null,frame=-1,elapsed=0,lastTime=null;
  window.OGFMeetingPresentation={isActive:()=>active,getFrame:()=>frame,isLoaded:()=>loaded};
  function notice(){
    canvas.hidden=!loaded;
    message.hidden=loaded;
    message.textContent=failed?'开会动画暂未加载，后台讨论状态仍会正常更新':'正在载入开会动画…';
  }
  function toggle(value){
    if(active!==value){elapsed=0;lastTime=null;frame=-1;}
    active=value;office.classList.toggle('meeting-mode',active);layer.hidden=!active;
    grid.inert=active;grid.setAttribute('aria-hidden',String(active));notice();
  }
  window.addEventListener('ogf:flow-presentation',e=>{toggle(Boolean(e.detail?.connected&&e.detail?.phase==='meeting'));if(e.detail?.connected&&!preloadStarted&&(e.detail?.phase==='meeting'||e.detail?.phase==='confirmation'||e.detail?.step==='requirements')){preloadStarted=true;void preload();}});
  for(const name of ['offline','ogf:connection-error'])window.addEventListener(name,()=>toggle(false));
  document.addEventListener('visibilitychange',()=>{lastTime=null;});
  function draw(time){
    if(active&&loaded&&!document.hidden){
      if(lastTime!==null)elapsed+=time-lastTime;lastTime=time;
      const n=Math.floor(elapsed*meta.fps/1000)%meta.frame_count;
      if(n!==frame){const r=meta.content_rect,ctx=canvas.getContext('2d');ctx.clearRect(0,0,canvas.width,canvas.height);
        ctx.drawImage(image,(n%meta.columns)*meta.frame_width+r.x,Math.floor(n/meta.columns)*meta.frame_height+r.y,r.width,r.height,0,0,canvas.width,canvas.height);
        frame=n;canvas.dataset.frame=String(n);
      }
    }else lastTime=null;
    requestAnimationFrame(draw);
  }
  async function load(name){const im=new Image();im.decoding='async';im.fetchPriority='low';im.src='/assets/meeting/v4/'+name;await im.decode();return im;}
  async function preload(){
    try{
      const r=await fetch('/assets/meeting/v4/animation.json',{priority:'low'});if(!r.ok)throw Error('Meeting manifest missing');meta=await r.json();
      if(meta.schema!=='ogf-workspace-meeting-sprite-1'||meta.frame_count!==50||meta.fps!==10||meta.columns!==8||meta.rows!==8||meta.frame_width!==512||meta.frame_height!==512||meta.content_rect?.width!==288||meta.content_rect?.height!==512)throw Error('Meeting manifest mismatch');
      try{image=await load(meta.image);}catch{image=await load(meta.fallback_image);}
      if(image.naturalWidth!==4096||image.naturalHeight!==4096)throw Error('Meeting atlas dimensions');
      canvas.width=meta.content_rect.width;canvas.height=meta.content_rect.height;loaded=true;notice();
    }catch(e){failed=true;notice();console.warn('Meeting animation unavailable:',e.message);}
  }
  notice();requestAnimationFrame(draw);
})();
