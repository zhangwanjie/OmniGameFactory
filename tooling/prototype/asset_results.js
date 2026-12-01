const el=(tag,text,parent)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(parent)parent.append(n);return n};
export function renderResults(manifest,refresh){
 const main=document.querySelector('#assets');
 const root=el('section',undefined,main);root.id='production-results';
 el('h2','生成结果与自主重新生成',root);
 el('p','模型成功不等于素材合格。未通过质量检查的素材不能绑定；已批准版本保持保留。重新生成消耗模型资源，每次确认只创建一个新任务。',root);
 const all=Object.values(manifest.asset_results||{}),latest=new Map();
 for(const r of all){const key=JSON.stringify(r.target),old=latest.get(key);if(!old||Date.parse(manifest.jobs[r.job_id].created_at)>Date.parse(manifest.jobs[old.job_id].created_at))latest.set(key,r)}
 const currentPackage=manifest.pending_player_package_id||manifest.active_player_package_id;
 const archive=el('details',undefined,root);el('summary','完整生成历史与失败记录（只读保留）',archive);el('pre',JSON.stringify(all,null,2),archive);
 for(const r of [...latest.values()].filter(r=>!r.target.package_id||r.target.package_id===currentPackage)){
  const box=el('section',undefined,root);box.dataset.resultJob=r.job_id;box.style.cssText='border:1px solid #476078;padding:16px;margin:12px 0';
  el('h3',[r.target.slot,r.target.action_id,r.job_id].filter(Boolean).join(' / '),box);
  el('p',`模型执行：${r.execution_status} · 资产质量：${r.quality_status} · 用户决策：${r.decision_status}`,box);
  if(r.asset_id)el('p','生成版本 '+r.asset_id+'（新版本仍须独立审核）',box);
  el('p','生产尝试版本 '+(manifest.jobs[r.job_id].production_version||'历史版本，见 Job ID')+' · 提示词和参考图 SHA 见下方快照',box);
  if(r.error)el('p','真实失败原因：'+r.error,box);
  if(r.reconciliation_required)el('p','OUTCOME_UNKNOWN_RECONCILIATION_REQUIRED：必须先核对原请求与产物，禁止直接重发。',box);
  const failures=r.checks.filter(c=>c.passed===false);for(const c of failures)el('p',`问题${c.frame!==undefined?'帧 '+c.frame:''}：${c.check} · ${c.reason||JSON.stringify(c.observed)}${c.bounds?' · 边界 '+c.bounds.join(','):''}`,box);
  for(const f of r.files.filter(f=>/\.(png|mp4)$/i.test(f.path))){const video=f.path.endsWith('.mp4'),v=el(video?'video':'img',undefined,box);v.src='/media/'+f.path;if(video){v.controls=true;v.preload='metadata'}else{v.alt='生成结果关键帧 '+f.path;v.loading='lazy';const match=/raw-(\d+)\.png$/.exec(f.path);if(match){const index=Number(match[1]),problem=r.checks.some(c=>c.frame===index&&c.passed===false);v.dataset.sampleIndex=index;if(problem){v.dataset.problemFrame='true';v.style.border='3px solid #ff776e'}el('span',` 采样索引 ${index}（从0开始）${problem?' · 问题帧':''} `,box)}}}
  const details=el('details',undefined,box);el('summary','质量检查、模型快照与输入／产物 SHA',details);el('pre',JSON.stringify(r,null,2),details);
  const feedback=el('textarea',undefined,box);feedback.placeholder='仅调整构图、留白、动作表现；保留设计身份、服装、配色和既定生产合同。模型与数值参数锁定。';
  const reference=el('select',undefined,box);el('option','沿用当前参考图',reference).value='';
  for(const a of (manifest.assets[r.target.slot]||[]).filter(a=>a.review_status==='APPROVED'&&!a.metadata.binding_ready&&a.files.some(f=>/character_sheet\.png$|portrait\.png$/.test(f.path)))){el('option',a.asset_id+' / v'+a.version,reference).value=a.asset_id}
  const enabled=['WAITING_USER_DECISION','DEFERRED','REJECTED','APPROVED'].includes(r.decision_status);
  const buttons=[];if(r.checks.some(c=>c.passed===false&&['foreground_boundary','video_decode','frame_decode'].includes(c.check)))el('p','原始媒体存在裁切、空白或解码问题，后处理不能补回缺失内容；已阻止无效后处理重跑。',box);
  for(const [label,action] of [['按当前方案重新生成','same'],['调整方案后重新生成','adjust'],['暂时跳过','defer'],['放弃当前资产','abandon'],['仅重新执行后处理（不调用模型）','postprocess']]){
   const b=el('button',label,box);b.dataset.resultDecision=action;buttons.push(b);
   const required=r.target.package_id?manifest.player_action_packages[r.target.package_id]?.contract.actions.find(a=>a.action_id===r.target.action_id)?.required!==false:true;
   b.disabled=!enabled||(r.reconciliation_required&&action!=='defer')||(action==='abandon'&&required)||(['same','adjust','postprocess'].includes(action)&&!r.resource_ready)||(action==='same'&&!Object.keys(r.stages).length)||(action==='postprocess'&&(!r.files.some(f=>f.path.endsWith('.mp4'))||r.checks.some(c=>c.passed===false&&['foreground_boundary','normalized_foreground_center_drift','foreground_scale','video_decode','frame_decode'].includes(c.check))));
   // Preserve the same request ID after transport failure. Rerender only after
   // successful response; stale SHA/active-target guards protect repeated tabs.
   let requestId;
   b.onclick=async()=>{if(action==='adjust'&&!feedback.value.trim()){document.querySelector('#notice').textContent='请填写允许范围内的修改意见';return}
    requestId??=crypto.randomUUID();buttons.forEach(x=>x.disabled=true);
    try{const response=await fetch(`/api/asset-results/${r.job_id}/decision`,{method:'POST',headers:{'Content-Type':'application/json','X-Prototype-Review':'1'},body:JSON.stringify({expected_sha:r.result_sha256,action,request_id:requestId,changes:action==='adjust'?{feedback:feedback.value,...(reference.value?{reference_asset_id:reference.value}:{})}:{}})});const data=await response.json();if(!response.ok)throw Error(data.detail||response.status);await refresh();document.querySelector('#notice').textContent=data.new_job_id?'已创建一个新 Job：'+data.new_job_id:'用户决定已保存；未触发模型调用'}catch(e){document.querySelector('#notice').textContent=e.message;b.disabled=false}
   };
  }
 }
 const pid=manifest.pending_player_package_id;
 if(pid){const p=manifest.player_action_packages[pid];const missing=p.contract.actions.filter(a=>a.production!=='existing_asset'&&!p.actions[a.action_id]?.length&&!Object.values(manifest.jobs).some(j=>j.package_id===pid&&j.action_id===a.action_id));
  if(missing.length){const b=el('button','继续尚未生产的独立动作（一次一个任务）',root);b.dataset.continueIndependent='1';b.disabled=Object.values(manifest.jobs).some(j=>j.slot==='playerRun'&&['QUEUED','RUNNING','OUTCOME_UNKNOWN'].includes(j.status));let id;
   b.onclick=async()=>{id??=crypto.randomUUID();b.disabled=true;try{const response=await fetch(`/api/player-packages/${pid}/continue`,{method:'POST',headers:{'Content-Type':'application/json','X-Prototype-Review':'1'},body:JSON.stringify({request_id:id})});const data=await response.json();if(!response.ok)throw Error(data.detail||response.status);await refresh()}catch(e){document.querySelector('#notice').textContent=e.message;b.disabled=false}};
  }
 }
}
