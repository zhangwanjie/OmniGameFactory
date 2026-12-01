// Exactly two global work buttons. Reading/refreshing never enqueues work.
const batchPanel=document.createElement('section');batchPanel.className='card';batchPanel.id='batch-panel';
batchPanel.innerHTML='<h2>整套动作与内部试玩</h2><p>固定使用设定图卡的主角、敌人卡参考图和背景卡图片。点击冻结这些版本。依次生成主角 Run、Idle、敌人 Run、滞空、Shoot，H3 连续完成整批后卸载并恢复 Qwen。滞空自动使用本批 Run 的第 12 帧，不代表该帧已目视审核。</p><div class="batch-sources"></div><label style="display:block;margin:12px 0"><input type="checkbox" id="batch-weapon"> 我确认所示主角参考图中已有射击武器，并授权自动使用本批 Run 中间帧</label><div style="margin:16px 0;display:flex;gap:16px;flex-wrap:wrap;align-items:center"><button id="batch-generate" disabled style="background:#38bdf8;color:#0f172a;font-size:15px;padding:12px 22px;font-weight:700;border-radius:8px">① 生成全部动作素材</button><button id="batch-build" disabled style="background:#10b981;color:#ffffff;font-size:15px;padding:12px 24px;font-weight:700;border-radius:8px;box-shadow:0 0 12px rgba(16,185,129,0.35)">🚀 ② 组装内部游戏试玩（点此进游戏）</button></div><pre id="batch-status"></pre><div id="batch-play"></div><div id="batch-results"></div><details><summary>批次历史</summary><pre id="batch-history"></pre></details>';
document.querySelector('#actions-pane').append(batchPanel);
let batchChoice=null,batchRows=[],previewRows=[],chosenBatch=null,batchBusy=false,batchBlocked=true,selectionSignature=null,resultSignature=null,pendingAssembleId=null;
const gen=batchPanel.querySelector('#batch-generate'),assemble=batchPanel.querySelector('#batch-build'),weapon=batchPanel.querySelector('#batch-weapon');
const urlPath=p=>p.split('/').map(encodeURIComponent).join('/');
const labels={player_run:'主角 Run',player_idle:'主角 Idle',enemy_run:'敌人 Run',player_airborne:'主角滞空',player_shoot:'主角 Shoot'};
function updateBatchButtons(){
 gen.disabled=batchBusy||batchBlocked||!batchChoice?.available||!weapon.checked||batchRows.some(b=>['QUEUED','RUNNING','OUTCOME_UNKNOWN'].includes(b.status));
 assemble.disabled=batchBusy||batchBlocked||!chosenBatch||chosenBatch.status!=='COMPLETED'||chosenBatch.services_restored!==true||previewRows.some(p=>p.batch_id===chosenBatch.batch_id&&['QUEUED','RUNNING'].includes(p.status));
}
weapon.onchange=updateBatchButtons;
async function batchPost(url,data){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Image-Lab':'1'},body:JSON.stringify(data)});const value=await r.json();if(!r.ok)throw Error(value.error||r.status);return value;}
gen.onclick=async()=>{if(gen.disabled)return;batchBusy=true;updateBatchButtons();try{const b=await batchPost('/api/batches',{request_id:crypto.randomUUID(),selection_sha256:batchChoice.selection_sha256,weapon_confirmed:weapon.checked});batchRows.push(b);chosenBatch=b;batchPanel.querySelector('#batch-status').textContent='批次已排队：'+b.batch_id;}catch(e){batchPanel.querySelector('#batch-status').textContent='提交失败：'+e.message;}finally{batchBusy=false;updateBatchButtons();}};
assemble.onclick=async()=>{if(assemble.disabled)return;batchBusy=true;updateBatchButtons();try{const p=await batchPost('/api/batches/'+chosenBatch.batch_id+'/assemble',{request_id:crypto.randomUUID(),batch_sha256:chosenBatch.batch_sha256});previewRows.push(p);pendingAssembleId=p.preview_id;batchPanel.querySelector('#batch-status').textContent='⏳ 试玩组装已提交！正在装配 5 套动作并执行 10 项端到端玩法验证，完成后将自动弹出游戏页面（约 10~15 秒），请稍候...';}catch(e){batchPanel.querySelector('#batch-status').textContent='组装提交失败：'+e.message;}finally{batchBusy=false;updateBatchButtons();}};
function renderSources(choice){
 const signature=JSON.stringify(choice);if(signature===selectionSignature)return;selectionSignature=signature;weapon.checked=false;
 const box=batchPanel.querySelector('.batch-sources');box.replaceChildren();
 if(!choice.available){box.textContent=choice.reason;return;}
 for(const role of ['player','enemy','background']){const s=choice.selection[role],part=document.createElement('div');part.style.cssText='display:inline-block;vertical-align:top;width:30%;margin:1%';const title=document.createElement('strong');title.textContent={player:'主角：设定图卡',enemy:'敌人',background:'背景'}[role];const img=document.createElement('img');window.OGFWorkspaceMedia.defer(img,'/reference-media/'+s.trial_id+'/'+s.asset_id+'/'+urlPath(s.file.path));img.alt=title.textContent;img.style.cssText='display:block;width:100%;height:140px;object-fit:contain';const info=document.createElement('pre');info.textContent='版本 '+s.version+'\n'+s.trial_id+'\nSHA '+s.file.sha256;part.append(title,img,info);box.append(part);}
}
function renderBatch(){
 const status=batchPanel.querySelector('#batch-status'),results=batchPanel.querySelector('#batch-results'),play=batchPanel.querySelector('#batch-play');
 if(!chosenBatch){if(!batchBusy)status.textContent='尚未生成整套动作；先检查参考图，再点击生成全部动作素材。';return;}
 const b=chosenBatch;const hasWarn=Object.values(b.children||{}).some(c=>c.quality_warning);
 const nextGuide = (b.status==='COMPLETED' && previewRows.filter(p=>p.batch_id===b.batch_id).length===0) ? '🎉 全套素材已全部生成完毕！请点击上方亮绿色的【🚀 ② 组装内部游戏试玩】按钮打包进入游戏！\n\n' : '';
 status.textContent=nextGuide+b.batch_id+'\n状态：'+b.status+'\n阶段：'+b.stage+(b.error?'\n错误：'+b.error:'')+(hasWarn?'\n⚠️ 提示：部分动作存在质量提示，可直接组装试玩检验效果。':'')+'\n本批素材尚未经过逐项人工质量审核。';
 const signature=JSON.stringify(b);if(signature!==resultSignature){resultSignature=signature;results.replaceChildren();
  for(const key of Object.keys(labels)){const c=b.children[key];if(!c)continue;const section=document.createElement('details');section.open=true;const summary=document.createElement('summary');summary.textContent=labels[key]+' · '+(c.quality_warning?'⚠️ ':'')+c.status;section.append(summary);const info=document.createElement('pre');info.textContent=(c.stage||'')+(c.error?'\n'+c.error:'')+(c.quality_warning?'\n⚠️ 质量提示：'+c.quality_warning+'\n（已生成可用精灵图，可直接组装试玩，或在不满意时重新生成）':'')+(c.video_prompt?'\n视频提示词：\n'+c.video_prompt:'');section.append(info);
   for(const f of c.files||[]){const name=f.path.split('/').pop(),url='/batch-media/'+b.batch_id+'/'+urlPath(f.path);if(name.endsWith('.mp4')){const video=document.createElement('video');window.OGFWorkspaceMedia.defer(video,url);video.controls=true;video.muted=true;video.loop=true;video.style.maxWidth='320px';section.append(video);}if(name==='sheet.png'||name==='pose.png'){const img=document.createElement('img');window.OGFWorkspaceMedia.defer(img,url);img.alt=labels[key]+'透明产物';img.style.cssText='max-width:100%;background:#889';section.append(img);if(name==='sheet.png'&&key!=='player_shoot'){const canvas=document.createElement('canvas');canvas.width=48;canvas.height=key==='enemy_run'?48:60;canvas.style.cssText='width:144px;height:auto;image-rendering:pixelated;background:#889';section.append(canvas);img.onload=()=>{let n=0;const ctx=canvas.getContext('2d');function frame(){if(!canvas.isConnected)return;ctx.clearRect(0,0,48,canvas.height);const cols=c.sprite?.columns||8,count=c.sprite?.frame_count||8;ctx.drawImage(img,(n%cols)*48,Math.floor(n/cols)*canvas.height,48,canvas.height,0,0,48,canvas.height);n=(n+1)%count;setTimeout(frame,1000/12);}frame();};}}const link=document.createElement('a');link.href=url;link.target='_blank';link.textContent=name+' · SHA '+f.sha256.slice(0,12);section.append(link,document.createElement('br'));}results.append(section);}}
 play.replaceChildren();const p=[...previewRows].reverse().find(p=>p.batch_id===b.batch_id);
 if(p){const info=document.createElement('pre');info.textContent='试玩：'+p.status+' · UNREVIEWED_INTERNAL_PREVIEW'+(p.error?'\n'+p.error:'');play.append(info);
  if(p.status==='COMPLETED'&&p.activated){
   if(pendingAssembleId===p.preview_id){pendingAssembleId=null;try{window.open(p.play_url,'_blank');}catch(e){}}
   const linkBox=document.createElement('div');linkBox.style.cssText='margin:16px 0;padding:16px;background:rgba(99,102,241,0.12);border:2px solid #6366f1;border-radius:12px;display:flex;gap:16px;align-items:center;flex-wrap:wrap';
   const link=document.createElement('a');link.href=p.play_url;link.target='_blank';link.style.cssText='display:inline-block;padding:14px 28px;background:#6366f1;color:#fff;font-size:16px;font-weight:700;border-radius:8px;text-decoration:none;box-shadow:0 0 16px rgba(99,102,241,0.55)';link.textContent='🎮 打开内部未审核试玩（新标签页运行）';
   const tip=document.createElement('span');tip.style.cssText='color:#cbd5e1;font-size:14px';tip.textContent='👉 点击进入游戏画面；操作：A/D奔跑，松开待机，空格跳跃，J/K/X射击';
   const zip=document.createElement('a');zip.href='/lab-build/'+p.batch_id+'/'+p.preview_id;zip.style.cssText='color:#94a3b8;font-size:14px;text-decoration:underline;margin-left:auto';zip.textContent='下载构建包(.zip)';
   linkBox.append(link,tip,zip);play.append(linkBox);
  }else if(p.status==='FAILED'){if(pendingAssembleId===p.preview_id)pendingAssembleId=null;}
 }
}
async function pollBatches(){try{
 const [choice,data,queue]=await Promise.all([fetch('/api/batch-selection').then(r=>r.json()),fetch('/api/batches').then(r=>r.json()),fetch('/api/trials').then(r=>r.json())]);
 window.dispatchEvent(new CustomEvent('ogf:batches',{detail:data}));batchChoice=choice;batchRows=data.batches;previewRows=data.previews;batchBlocked=queue.halted||queue.paused;chosenBatch=batchRows.at(-1)||null;
 renderSources(choice);renderBatch();updateBatchButtons();batchPanel.querySelector('#batch-history').textContent=batchRows.map(b=>b.batch_id+' · '+b.status).join('\n');
}catch(e){gen.disabled=true;assemble.disabled=true;batchPanel.querySelector('#batch-status').textContent='批次连接失败：'+e.message;}setTimeout(pollBatches,2500);}
pollBatches();
