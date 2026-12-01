let intervals=[];
const el=(tag,text,parent)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(parent)parent.append(e);return e};
export async function renderActions(manifest,refresh){
 intervals.forEach(clearInterval);intervals=[];
 const id=manifest.pending_player_package_id||manifest.active_player_package_id;
 if(!id)return;
 const pkg=manifest.player_action_packages[id],parent=document.querySelector('[data-slot="playerRun"]');
 const section=el('section',undefined,parent);section.dataset.playerPackage=id;
 el('h3','Player Action Package · '+(pkg.production_status||pkg.status),section);el('p',id+' / '+pkg.template_version,section);
 el('p','动作包未完成审核和真实验证前，试玩链接保持已验证旧版本。Run保留原资产与收据，可单独确认本包中的复用。',section);
 for(const requirement of pkg.contract.actions){
  const aid=requirement.action_id,box=el('div',undefined,section);box.dataset.action=aid;box.style.cssText='border:1px solid #476078;padding:16px;margin:12px 0';
  el('h4',aid.toUpperCase()+' · '+requirement.production+' → '+requirement.output,box);
  const a=pkg.actions[aid]?.at(-1);
  if(!a){el('p','尚未生产；等待统一调度。',box);continue}
  el('p',`${a.asset_id} / v${a.asset_version} / ${a.review_status} / ${a.created_at}`,box);
  for(const file of a.files.filter(f=>f.path.endsWith('.mp4'))){const v=el('video',undefined,box);v.src='/media/'+file.path;v.controls=true;v.preload='metadata'}
  const image=el('img',undefined,box);image.src='/media/'+a.artifact_path;image.alt=aid+' 原始透明精灵图';
  if(a.frame_count>1){
   const n=a.frame_count,w=a.dimensions[0]/n,h=a.dimensions[1],preview=el('div',undefined,box);preview.className='animation';preview.dataset.actionAnimation=aid;
   Object.assign(preview.style,{width:w*3+'px',height:h*3+'px',backgroundSize:a.dimensions[0]*3+'px '+h*3+'px',backgroundImage:'url(/media/'+a.artifact_path+')'});
   let frame=0,playing=true;const counter=el('span','1 / '+n,box);const show=()=>{preview.style.backgroundPosition=-frame*w*3+'px 0';counter.textContent=(frame+1)+' / '+n;preview.dataset.frame=frame};show();
   const pause=el('button','暂停',box);pause.dataset.actionPause=aid;pause.onclick=()=>{playing=!playing;pause.textContent=playing?'暂停':'播放'};
   for(const [label,delta] of [['上一帧',-1],['下一帧',1]]){const step=el('button',label,box);step.dataset.actionStep=delta;step.onclick=()=>{playing=false;pause.textContent='播放';frame=(frame+delta+n)%n;show()}}
   intervals.push(setInterval(()=>{if(playing){frame=(frame+1)%n;show()}},1000/a.fps));
  }
  const details=el('details',undefined,box);el('summary','SHA、提示词、模型、锚点、原收据与历史版本',details);el('pre',JSON.stringify({record:a,history:pkg.actions[aid].map(v=>({asset_id:v.asset_id,version:v.asset_version,status:v.review_status}))},null,2),details);
  const feedback=el('textarea',undefined,box);feedback.placeholder='拒绝或修改意见；本轮会保存记录，不自动重新生成';
  const reusable=a.legacy_source_asset_id&&!a.review_receipt?.request?.package_id;
  for(const [label,decision] of [['通过','APPROVED'],['不通过','REJECTED'],['提出修改意见','REVISION_REQUESTED']]){
   const button=el('button',label,box);button.dataset.actionDecision=decision;button.disabled=a.review_status!=='PENDING_REVIEW'&&!reusable;
   button.onclick=async()=>{try{const response=await fetch(`/api/player-packages/${id}/actions/${aid}/review`,{method:'POST',headers:{'Content-Type':'application/json','X-Prototype-Review':'1'},body:JSON.stringify({asset_id:a.asset_id,expected_sha:a.review_sha256,decision,request_id:crypto.randomUUID(),feedback:feedback.value})});const result=await response.json();if(!response.ok)throw Error(result.detail||response.status);await refresh()}catch(error){document.querySelector('#notice').textContent=error.message}};
  }
 }
 // Legacy five-slot assembly must never skip the action package gate.
 document.querySelector('#bind').disabled=true;
}
