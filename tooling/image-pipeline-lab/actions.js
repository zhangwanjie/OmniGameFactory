// Display and submit only. All model work remains in the existing server queue.
const actionNames={idle:'Idle · 待机',run:'Run · 跑步',jump:'滞空 · 保持 Run 中间帧姿势',shoot:'Shoot · 单帧射击姿势'};
const actionViews={};
const pathURL=p=>p.split('/').map(encodeURIComponent).join('/');
for(const [kind] of kinds){
  if(kind==='background')continue;
  const host=tracked[kind].card,box=document.createElement('section');
  box.className='action-box';
  box.innerHTML='<h3>H3 视频 → 透明精灵图</h3><label>动作 <select></select></label><div class="action-reference">完成本卡片的新设计图片后可用</div><label class="weapon-confirm" hidden><input type="checkbox">我确认参考图中已有射击武器</label><p class="action-warning">点击将确认所显示的参考图片／帧，并排队执行所选动作。H3 开始前会释放 Qwen/Z-Image，完成后恢复 Qwen；不自动重试或绑定游戏。</p><button disabled>确认参考图并生成视频／精灵图</button><pre class="action-status"></pre><div class="action-output"></div><details><summary>本次视频提示词</summary><pre class="action-prompt">尚未生成</pre></details>';
  const select=box.querySelector('select');
  for(const action of kind==='enemy'?['run']:['idle','run','jump','shoot']){
    const option=document.createElement('option');option.value=action;option.textContent=actionNames[action];select.append(option);
  }
  host.insertBefore(box,host.querySelector('.prompts'));
  actionViews[kind]={box,select,options:[],signature:null,rendered:null,submitting:false};
  select.onchange=()=>{actionViews[kind].signature=null;renderActionControls(kind);renderActionResult(kind);};
  box.querySelector('input').onchange=()=>renderActionControls(kind);
  box.querySelector('button').onclick=()=>submitAction(kind);
}
let currentActions=[],actionQueueBlocked=false;
function renderActionControls(kind){
  const v=actionViews[kind],tid=tracked[kind].tid,action=v.select.value;
  const option=v.options.find(o=>o.action===action),holder=v.box.querySelector('.action-reference');
  const sig=JSON.stringify([tid,option]);
  if(sig!==v.signature){
    v.signature=sig;holder.replaceChildren();v.box.querySelector('input').checked=false;
    if(option?.available){
      const image=document.createElement('img');image.alt='本次实际送入 H3 的参考图片';
      image.src='/reference-media/'+tid+'/'+option.asset_id+'/'+pathURL(option.file.path);holder.append(image);
      const caption=document.createElement('pre');caption.textContent='参考版本：'+option.asset_version+'\nSHA256：'+option.file.sha256+(option.source_run?'\nRun：'+option.source_run.job_id+'\n原始视频第 '+(option.source_run.frame_index+1)+' 帧（零基 '+option.source_run.frame_index+'）':'');holder.append(caption);
    }else holder.textContent=option?.reason||'先完成本卡片的新设计图片';
  }
  v.box.querySelector('.weapon-confirm').hidden=action!=='shoot';
  const button=v.box.querySelector('button');
  button.textContent=action==='jump'?'确认 Run 中间帧并生成滞空':'确认参考图并生成视频／精灵图';
  const active=currentActions.some(t=>t.source_trial_id===tid&&t.action===action&&['QUEUED','RUNNING','OUTCOME_UNKNOWN'].includes(t.status));
  button.disabled=v.submitting||actionQueueBlocked||!option?.available||active||(action==='shoot'&&!v.box.querySelector('input').checked);
}
async function submitAction(kind){
  const v=actionViews[kind],tid=tracked[kind].tid,option=v.options.find(o=>o.action===v.select.value);
  if(!option?.available||v.submitting)return;
  v.submitting=true;renderActionControls(kind);
  try{
    const payload={action:v.select.value,reference_asset_id:option.asset_id,reference_sha256:option.file.sha256,
      design_sha256:option.design_sha256,source_run:option.source_run,weapon_confirmed:v.box.querySelector('input').checked,request_id:crypto.randomUUID()};
    const response=await fetch('/api/trials/'+tid+'/actions',{method:'POST',headers:{'Content-Type':'application/json','X-Image-Lab':'1'},body:JSON.stringify(payload)});
    const t=await response.json();if(!response.ok)throw Error(t.error||response.status);
    currentActions.push(t);v.rendered=null;renderActionResult(kind);
  }catch(e){v.box.querySelector('.action-status').textContent='提交失败：'+e.message;}
  finally{v.submitting=false;renderActionControls(kind);}
}
function animateSheet(canvas,img,count,width,height,fps){
  let i=0;const ctx=canvas.getContext('2d');canvas.width=width;canvas.height=height;
  function draw(){if(!canvas.isConnected)return;ctx.clearRect(0,0,width,height);ctx.drawImage(img,i*width,0,width,height,0,0,width,height);i=(i+1)%count;setTimeout(draw,1000/fps);}
  draw();
}
function renderActionResult(kind){
  const v=actionViews[kind],tid=tracked[kind].tid;
  const t=[...currentActions].reverse().find(t=>t.source_trial_id===tid&&t.action===v.select.value);
  if(!t){v.box.querySelector('.action-status').textContent='本动作尚未生产';v.box.querySelector('.action-output').replaceChildren();v.box.querySelector('.action-prompt').textContent='尚未生成';v.rendered=null;return;}
  v.box.querySelector('.action-status').textContent=t.action_trial_id+'\n状态：'+t.status+(t.pipeline_stage?'\n阶段：'+t.pipeline_stage:'')+(t.started_at&&t.status==='RUNNING'?'\n已等待 '+Math.floor(Date.now()/1000-t.started_at)+' 秒':'')+(t.error?'\n错误：'+t.error:'')+'\n程序检查不代表人物一致性、姿势或动作质量已通过人工审核。';
  v.box.querySelector('.action-prompt').textContent=t.video_prompt||'等待 Qwen 视频提示词完成';
  const signature=JSON.stringify([t.action_trial_id,t.files]);if(v.rendered===signature)return;v.rendered=signature;
  const out=v.box.querySelector('.action-output');out.replaceChildren();
  for(const file of t.files||[]){
    const url='/action-media/'+t.action_trial_id+'/'+pathURL(file.path),name=file.path.split('/').pop();
    if(name.endsWith('.mp4')){const video=document.createElement('video');video.src=url;video.controls=true;video.loop=true;video.muted=true;video.style.maxWidth='100%';out.append(video);}
    if(name==='sheet.png'||name==='pose.png'){
      const image=document.createElement('img');image.src=url;image.alt='真实透明精灵图／姿势图';image.className='sprite-result';out.append(image);
      if(name==='sheet.png'&&t.action!=='shoot'){
        const canvas=document.createElement('canvas');canvas.className='sprite-animation';canvas.setAttribute('aria-label','精灵图循环预览');out.append(canvas);
        image.onload=()=>animateSheet(canvas,image,8,48,kind==='enemy'?48:60,12);
      }
    }
    const link=document.createElement('a');link.textContent=name+' · SHA '+file.sha256.slice(0,12);link.href=url;link.target='_blank';out.append(link,document.createElement('br'));
  }
}
async function pollActions(){
  try{
    const [a,global]=await Promise.all([fetch('/api/actions').then(r=>r.json()),fetch('/api/trials').then(r=>r.json())]);
    currentActions=a.actions||[];actionQueueBlocked=global.halted||global.paused;
    for(const kind of Object.keys(actionViews)){
      const v=actionViews[kind],tid=tracked[kind].tid;
      if(tid){const r=await fetch('/api/trials/'+tid+'/action-options');v.options=r.ok?(await r.json()).options:[];}else v.options=[];
      renderActionControls(kind);renderActionResult(kind);
    }
  }catch(e){for(const v of Object.values(actionViews)){v.box.querySelector('button').disabled=true;v.box.querySelector('.action-status').textContent='动作状态连接失败：'+e.message;}}
  setTimeout(pollActions,2500);
}
pollActions();
