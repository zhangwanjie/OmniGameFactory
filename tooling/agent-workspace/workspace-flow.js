// Backend flow/revision is authoritative. GET/refresh never creates a flow or Job.

(() => {

  const host=document.querySelector('#flow-content'),nav=document.querySelector('#flow-steps');

  const reset=document.querySelector('#flow-reset'),connection=document.querySelector('#connection');

  const labels={requirements:'游戏需求',design:'讨论与确认',images:'图片生产',image_review:'图片审核',actions:'动作生产',action_review:'动作审核',assembly:'游戏组装',validation:'玩法验收',delivery:'试玩交付'};

  const states={DISCUSSING:'Agent正在讨论',AWAITING_INPUT:'等待填写',AWAITING_CONFIRMATION:'等待设计确认',QUEUED:'排队等待',RUNNING:'进行中',AWAITING_REVIEW:'等待人工审核',FAILED:'失败，未自动重试',REJECTED:'审核未通过',OUTCOME_UNKNOWN:'结果待核对',RESOURCE_RECOVERY_FAILED:'资源恢复失败',BLOCKED_QUEUE:'队列暂停',RESET_PENDING:'安全停止并重置中',RESET_BLOCKED:'重置被阻断',COMPLETED:'已完成'};

  let flow=null,signature='',pending=false,polling=false,online=false,briefSubmitting=false,steps=Object.keys(labels);

  window.OGFWorkspaceFlowOnline=false;

  function el(tag,text){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e;}

  function button(text,fn){const b=el('button',text);b.type='button';b.onclick=fn;return b;}

  function connectionPolicy(){

    const discussing=briefSubmitting||(flow?.step==='design'&&flow.status==='DISCUSSING');

    const idle=!discussing&&(!flow||flow.step==='requirements');

    return {mode:discussing?'discussion':idle?'input':'normal',timeoutMs:discussing?3000:30000};

  }

  window.OGFWorkspaceConnectionPolicy=connectionPolicy;

  function presentation(){

    const design=flow?.step==='design'&&!flow.reset_requested;

    const meeting=briefSubmitting||(design&&flow.status==='DISCUSSING');

    window.dispatchEvent(new CustomEvent('ogf:flow-presentation',{detail:{connected:online,flowId:flow?.flow_id,step:flow?.step,phase:meeting?'meeting':design?'confirmation':'normal',imageTask:imageTaskPresentation()}}));

    window.dispatchEvent(new CustomEvent('ogf:dialogue',{detail:design&&flow.discussion?{flowId:flow.flow_id,turns:flow.discussion.turns,activeRole:null}:null}));

  }

  function error(e){

    const text=String(e.message||e);document.querySelector('#flow-message').textContent=text;

    const local=document.querySelector('#flow-action-feedback');

    if(local){local.textContent=text;local.scrollIntoView({block:'center',behavior:'auto'});local.focus({preventScroll:true});}

  }

  async function post(url,data){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Image-Lab':'1'},body:JSON.stringify(data)});const v=await r.json();if(!r.ok)throw Error(v.error||'操作失败');return v;}

  async function change(action,payload={}){

    if(pending||!online){error(pending?'正在提交，请稍候；不会重复创建任务':'连接未恢复，尚未提交，请先重新连接');return;}

    pending=true;reset.disabled=true;let failure=null;

    const submit=document.querySelector('#flow-review-submit');

    if(submit){submit.disabled=true;submit.textContent='正在提交确认…';}

    try{const result=await post('/api/workspace/flows/'+flow.flow_id,{expected_revision:flow.revision,request_id:crypto.randomUUID(),action,payload});flow=result.flow;signature='';document.querySelector('#flow-message').textContent='';}

    catch(e){failure=e;await poll();}

    finally{

      pending=false;reset.disabled=!flow||!online||flow.reset_requested;render();

      if(submit?.isConnected){submit.disabled=false;submit.textContent='确认';}

      if(failure)error(failure);

    }

  }

  const mediaPath=p=>p.split('/').map(encodeURIComponent).join('/');

  function media(box,url,video=false){const e=el(video?'video':'img');e.className='flow-media';if(video){e.controls=true;e.loop=true;e.muted=true;}else e.alt='当前流程登记素材';window.OGFWorkspaceMedia.defer(e,url);box.append(e);return e;}

  function link(box,text,url,className=''){const a=el('a',text);a.className=className;a.href=url;a.target='_blank';a.rel='noopener';box.append(a);}

  const briefExample='我想做一个横版射击游戏。主角是穿蓝白色洛丽塔的女仆，她长了一条蓝色尾巴和一对猫耳朵，拿一把小型激光枪，在宇宙空间站里对抗橙色巡逻机器人，整体采用简洁的2D卡通风格。';

  let discussionTimer=null;

  function demoRole(role){window.dispatchEvent(new CustomEvent('ogf:discussion',{detail:{role}}));}

  function question(){

    host.append(el('h3','你想做一个什么游戏？'));

    const input=el('textarea');input.id='flow-brief';input.rows=7;input.maxLength=1200;

    input.placeholder=briefExample;input.setAttribute('aria-label','游戏需求：人物、场景、打什么');input.value=flow?.brief_text||'';

    const submit=async()=>{

      if(pending||briefSubmitting||!online)return;

      const text=input.value.trim()?input.value:briefExample.replace(/^例如[：:]\s*/, '');input.value=text;

      briefSubmitting=true;presentation();void poll(true);

      try{

        if(!flow){pending=true;try{const v=await post('/api/workspace/flows',{request_id:crypto.randomUUID()});flow=v.flow;}finally{pending=false;}}

        await change('submit_brief',{text});

      }catch(e){error(e);}finally{briefSubmitting=false;presentation();}

    };

    host.append(input,button('确认需求',submit));

  }

  function conversation(){

    const d=flow.discussion,real=d.kind==='local_qwen_discussion';

    const title=el('h3',real?(flow.status==='DISCUSSING'?'Agent 正在讨论':'讨论已停止'):'历史讨论演示');host.append(title);

    discussionHistory();

    const names={planner:'游戏策划 Agent',artist:'美术 Agent',architect:'技术架构师 Agent',tester:'测试工程师 Agent'};

    if(real){

      host.append(el('p',flow.status!=='DISCUSSING'?'已保留完成的发言，不会自动重试。':d.active_role?names[d.active_role]+'正在整理意见…':d.status==='QUEUED'?'等待讨论队列…':'正在核对讨论结果与服务状态…'));

      demoRole(null); // Real role animation comes from /api/workspace-activity.

    }

  }

  function discussionHistory(){
    const key=flow.flow_id+':discussion';
    const history=disclosure(key,'完整讨论记录');history.className='discussion-history';
    if(!disclosureState.has(key))history.open=true;
    const box=el('div');box.className='discussion-thread';history.append(box);host.append(history);
    const names={planner:'游戏策划 Agent',artist:'美术 Agent',architect:'技术架构师 Agent',tester:'测试工程师 Agent'};
    for(const turn of flow.discussion.turns||[]){const row=el('div');row.className='discussion-line';row.append(el('b',names[turn.role]||'Agent'),el('p',turn.text));box.append(row);}
  }

  function design(){

    if(flow.discussion&&flow.status!=='AWAITING_CONFIRMATION'){conversation();return;}

    if(flow.brief_protocol!=='single_brief_1'){legacyDesign();return;}

    host.append(el('h3','请确认游戏方案'));

    const input=el('textarea');input.id='flow-proposal';input.rows=15;input.maxLength=1800;

    input.setAttribute('aria-label','讨论整理的游戏方案，可修改');input.placeholder=briefExample;input.value=flow.proposed_text;

    const normalizations=[...(flow.normalization_history||[]),...(flow.discussion?.turns||[]).map(t=>t.normalization).filter(Boolean)];

    if(normalizations.some(r=>r.changes?.length)){const info=el('details');info.className='prompt-adjustments';info.append(el('summary','已按当前模板整理要求'));for(const record of normalizations)for(const change of record.changes||[])info.append(el('p',change.reason+'：'+change.before+' → '+change.after));host.append(info);}

    host.append(input,button('确认方案并开始制作',()=>change('confirm_proposal',{text:input.value,proposal_sha256:flow.proposal_sha256})),button('重新描述需求',()=>change('edit_brief')));

    if(flow.discussion)discussionHistory();

  }

  function legacyDesign(){

    const d=flow.designs.at(-1);

    const overlay=el('aside',d.execution.rules+' 主角使用Run、Idle、滞空、Shoot，固定1.5倍Sprint。地面与子弹使用固定模板；问卷中的子弹描述暂不改变它们。');overlay.className='flow-notice';host.append(overlay);

    const config=d.execution_config;host.append(el('p','实际组装配置：'+config.title+' · 生命 '+config.player.maxHealth+' · 射击间隔 '+config.player.fireCooldownMs+'ms'));

    const text=el('pre',d.markdown);text.className='flow-design';host.append(text,el('p','确认包SHA256：'+flow.design_sha256));

    host.append(button('确认该版本并开始图片生产',()=>change('confirm_design',{design_sha256:flow.design_sha256})),button('返回修改需求',()=>change('navigate',{question_id:flow.questionnaire.definition.entry_question_id})));

  }

  function legacyReview(kind){

    const keys=kind==='images'?['character_sheet','enemy','background']:['player_run','player_idle','enemy_run','player_airborne','player_shoot'];

    const names={character_sheet:'主角设定图',enemy:'敌人参考图',background:'背景',player_run:'主角Run',player_idle:'主角Idle',enemy_run:'敌人Run',player_airborne:'主角滞空',player_shoot:'主角Shoot'};

    const checks=[],warningKeys=[];

    for(const key of keys){

      const section=el('section');section.className='flow-review';section.append(el('h3',names[key]));

      if(kind==='images'){

        const t=flow.tasks[flow.images[key]];

        for(const f of t.images||[])if(key!=='character_sheet'||f.path.endsWith('/character_sheet.png'))media(section,'/media/'+t.trial_id+'/'+mediaPath(f.path));

      }else{

        const child=flow.tasks[flow.batch_id].children[key];

        for(const f of child.files||[])if(/\.mp4$|\/(sheet|pose)\.png$/.test(f.path))media(section,'/batch-media/'+flow.batch_id+'/'+mediaPath(f.path),f.path.endsWith('.mp4'));

        if(child.quality_passed===false){

          warningKeys.push(key);section.append(el('strong','程序检测到质量问题，请查看实际视频和图片后决定：'));

          for(const issue of child.quality_checks||[])if(issue.passed===false){

            section.append(el('p',issue.check==='foreground_scale'?'人物尺寸变化比 '+issue.observed+'，检查上限 '+issue.limit+'。':(issue.reason||issue.check)));

          }

        }

      }

      const label=el('label'),c=el('input');c.type='checkbox';label.append(c,document.createTextNode(warningKeys.includes(key)?'我已查看问题，仍接受此素材并继续':'我已检查并接受此素材'));section.append(label);checks.push([key,c]);host.append(section);

    }

    let weapon;

    if(kind==='images'){const label=el('label');weapon=el('input');weapon.type='checkbox';label.append(weapon,document.createTextNode('确认主角设定图已有射击武器；授权滞空使用本批Run固定中间帧'));host.append(label);}

    const feedback=el('textarea');feedback.placeholder='审核意见（可选）';feedback.rows=3;host.append(feedback);

    const submit=decision=>{if(decision==='approved'&&(checks.some(([,c])=>!c.checked)||(weapon&&!weapon.checked))){error('请逐项勾选确认，并确认已有武器');return;}void change(kind==='images'?'review_images':'review_actions',{sha256:flow.review_sha256,decision,confirmed_items:checks.filter(([,c])=>c.checked).map(([k])=>k),weapon_confirmed:Boolean(weapon?.checked),accepted_quality_items:checks.filter(([key,c])=>c.checked&&warningKeys.includes(key)).map(([key])=>key),feedback:feedback.value});};

    const notice=el('p');notice.id='flow-action-feedback';notice.setAttribute('role','alert');notice.tabIndex=-1;

    notice.style.cssText='color:#9d3f26;font-weight:600;white-space:pre-wrap';

    const accept=button('接受所选素材并继续',()=>submit('approved'));accept.id='flow-review-submit';

    host.append(notice,accept,button('不接受，停止本轮',()=>submit('rejected')));

  }

  const assetNames={character_sheet:'主角角色设定图片素材',player_idle:'主角站立图片素材',enemy:'敌人参考图片素材',background:'背景图片素材',player_run:'主角跑动视频与精灵图',enemy_run:'敌人跑动视频与精灵图',player_airborne:'主角滞空视频与精灵图',player_shoot:'主角射击视频与姿势图'};

  function imageTaskPresentation(){

    if(flow?.step!=='images'||flow.status!=='RUNNING'||flow.reset_requested)return null;

    const entry=Object.entries(flow.tasks||{}).find(([,t])=>t.status==='RUNNING'&&['character_sheet','enemy','background','player_idle'].includes(t.kind));

    if(!entry)return null;

    const [taskId,t]=entry;

    return {taskId,role:'artist',label:assetNames[t.kind]+(t.pipeline_stage==='review'?'收尾中':'处理中')};

  }

  function taskDisplayName(t){

    if(t.discussion_id||t.kind==='local_qwen_discussion')return '游戏方案讨论';

    if(t.preview_id)return '游戏组装与试玩验收';

    if(t.batch_id)return '角色动作素材';

    return assetNames[t.kind]||'素材生产任务';

  }

  function liveText(node,label,active){node.replaceChildren(document.createTextNode(label));if(active){const dots=el('span');dots.className='live-dots';dots.dataset.liveDots='1';dots.setAttribute('aria-hidden','true');node.append(dots);}}

  function spritePreview(parent,url,meta,key){

    if(!meta||key==='player_shoot')return;

    const image=new Image();image.src=url;const canvas=el('canvas');

    const w=meta.frame_width||48,h=meta.frame_height||(key==='enemy_run'?48:60),cols=meta.columns||meta.frame_count||8,count=meta.frame_count||8;

    canvas.width=w;canvas.height=h;canvas.className='flow-sprite-preview';parent.append(canvas);

    image.onload=()=>{let frame=0;const ctx=canvas.getContext('2d');function draw(){if(!canvas.isConnected)return;if(!document.hidden){ctx.clearRect(0,0,w,h);ctx.drawImage(image,(frame%cols)*w,Math.floor(frame/cols)*h,w,h,0,0,w,h);frame=(frame+1)%count;}setTimeout(draw,1000/(meta.fps||12));}draw();};

  }

  const reviewDrafts=new Map();

  function standingImageReview(card,t,hash){
    const original=(t.images||[]).find(file=>file.path.endsWith('/portrait.png'));
    card.append(el('h4','主角站立原始图'));
    if(original){
      const url='/media/'+t.trial_id+'/'+mediaPath(original.path);
      const image=media(card,url);image.classList.add('idle-review-image');image.alt='主角站立原始生成图，直接读取完整分辨率PNG';
      const resolution=el('p','正在读取原图尺寸…');resolution.className='idle-review-resolution';
      image.addEventListener('load',()=>{resolution.textContent='原始分辨率 '+image.naturalWidth+' × '+image.naturalHeight+'，审核页未缩减文件分辨率。';});
      image.addEventListener('error',()=>{resolution.textContent='原始图加载失败；未用游戏小图替代。';});
      card.append(resolution);link(card,'打开完整分辨率原图',url,'idle-original-link');
    }else card.append(el('p','原始生成图记录不可用；未用低分辨率游戏图替代审核。'));
    const pose=(t.images||[]).find(file=>file.path.endsWith('/pose.png'));
    if(pose){
      const detail=disclosure(flow.flow_id+':idle-game-pose:'+hash,'游戏用透明站立图');detail.className='idle-game-pose-details';
      const image=media(detail,'/media/'+t.trial_id+'/'+mediaPath(pose.path));image.classList.add('idle-game-pose');image.alt='游戏用透明站立图';
      image.addEventListener('load',()=>{detail.querySelector('summary').textContent='游戏用透明站立图（'+image.naturalWidth+'×'+image.naturalHeight+'）';});
      detail.append(el('p','此小图仅用于游戏运行，不作为上方原图审核的替代。'));card.append(detail);
    }
  }

  function review(kind){

    if(flow.asset_contract_version!==2){legacyReview(kind);return;}

    const allKeys=Object.keys(flow.asset_review_sha256||{}),receipts=flow.asset_reviews?.[kind]||{};

    const keys=allKeys.filter(k=>receipts[k]?.decision!=='approved'||receipts[k]?.asset_sha256!==flow.asset_review_sha256[k]).slice(0,1);

    if(keys.length)host.append(el('p','第 '+(allKeys.indexOf(keys[0])+1)+' 项／共 '+allKeys.length+' 项'));

    else host.append(el('p','全部素材已确认，正在核对下一阶段…'));

    for(const key of keys){

      const hash=flow.asset_review_sha256[key],receipt=receipts[key],approved=receipt?.decision==='approved'&&receipt.asset_sha256===hash;

      const card=el('section');card.className='flow-review asset-review-card';

      const head=el('div');head.className='asset-review-head';head.append(el('h3',assetNames[key]||'游戏素材'));

      const accept=button(approved?'已确认':'确认',()=>{

        const warnings=kind==='actions'&&(flow.tasks?.[flow.batch_id]?.children?.[key]?.quality_passed===false);

        if(key==='character_sheet'&&!confirm('确认已检查此主角设定图，图中已有本游戏使用的射击武器？'))return;

        if(warnings&&!confirm('此素材有下方展示的质量问题。确认已经查看，并仍接受此素材继续？'))return;

        void change('review_asset',{asset_key:key,asset_sha256:hash,decision:'approved',weapon_confirmed:key==='character_sheet',accept_quality_warning:Boolean(warnings)});

      });accept.disabled=approved;head.append(accept);card.append(head);

      if(kind==='images'){

        const t=flow.tasks[flow.images[key]];

        if(key==='player_idle')standingImageReview(card,t,hash);

        else for(const file of t.images||[]){

          if(key==='character_sheet'&&!file.path.endsWith('/character_sheet.png'))continue;

          media(card,'/media/'+t.trial_id+'/'+mediaPath(file.path));

        }

        if(key==='character_sheet')card.append(el('p','通过此图同时确认角色已有射击武器。'));

      }else{

        const child=flow.tasks[flow.batch_id].children[key];

        for(const file of child.files||[])if(/\.mp4$|\/(sheet|pose)\.png$/.test(file.path)){

          if(key==='player_shoot'&&file.path.endsWith('/sheet.png'))continue;

          const url='/batch-media/'+flow.batch_id+'/'+mediaPath(file.path);media(card,url,file.path.endsWith('.mp4'));

          if(file.path.endsWith('/sheet.png'))spritePreview(card,url,child.sprite,key);

        }

        if(child.quality_passed===false){card.append(el('strong','程序质量提示：请结合视频与图片决定是否通过。'));

          for(const c of child.quality_checks||[])if(c.passed===false)card.append(el('p',c.reason||('检查项：'+c.check+'；观测值：'+c.observed)));

        }

      }

      const controls=el('div');controls.className='asset-adjust-controls';const feedback=el('textarea');feedback.rows=3;feedback.placeholder='填写这份素材需要修改的地方';feedback.maxLength=2000;const draftKey=flow.flow_id+':'+key+':'+hash;feedback.value=reviewDrafts.get(draftKey)||'';feedback.oninput=()=>reviewDrafts.set(draftKey,feedback.value);

      const adjust=button('修改调整',()=>{if(!feedback.value.trim()){error('请先填写修改意见');feedback.focus();return;}void change('adjust_asset',{asset_key:key,asset_sha256:hash,feedback:feedback.value});});

      controls.append(feedback,adjust);card.append(controls);host.append(card);

    }

    const notice=el('p');notice.id='flow-action-feedback';notice.setAttribute('role','alert');notice.tabIndex=-1;host.append(notice);

  }

  function actionQualityIssues(){

    const batch=flow?.tasks?.[flow.batch_id];

    return flow?.step==='actions'&&flow.status==='FAILED'&&batch?.status==='COMPLETED'

      &&batch.services_restored===true

      ?Object.entries(batch.children||{}).filter(([,c])=>c.quality_passed===false):[];

  }

  function displayFlowStatus(){

    return actionQualityIssues().length?'素材已生成，质量检查未通过':(flow?(states[flow.status]||'状态待核对'):'就绪');

  }

  const disclosureState=new Map();

  function disclosure(key,label){

    const box=el('details');box.dataset.disclosure=key;box.open=disclosureState.get(key)||false;

    box.append(el('summary',label));box.addEventListener('toggle',()=>disclosureState.set(key,box.open));return box;

  }

  function promptDetails(id,t){

    const box=disclosure(id+':prompts','提示词');box.className='task-prompts';

    if(t.trial_id){

      const v=t.prompt_preview;

      if(v?.template_preview){
        const current=v.template_preview;
        box.append(el('h4','当前站立提示词方案（未发送）'));
        if(current.error)box.append(el('p',current.error));
        else{
          box.append(el('p',current.note));
          for(const image of current.images||[])box.append(el('b','正向提示词'),el('pre',image.positive_prompt),el('b','负向提示词'),el('pre',image.negative_prompt));
        }
        box.append(el('h4','历史图片对应提示词'));
      }

      if(v?.error)box.append(el('p','提示词证据不可用：'+v.error));

      else if(v?.images?.length)for(const image of v.images){

        box.append(el('h4',assetNames[t.kind]||'图片素材'),el('b','正向提示词'),el('pre',image.positive_prompt),

          el('b','负向提示词'+(image.negative_prompt_effective?'（实际生效）':'')),el('pre',image.negative_prompt));

      }else box.append(el('p',t.status==='COMPLETED'?'提示词证据缺失':'提示词尚未生成'));

    }else for(const [key,child] of Object.entries(t.children||{})){

      box.append(el('h4',assetNames[key]||key),el('pre',typeof child.video_prompt==='string'&&child.video_prompt.length?child.video_prompt:child.status==='COMPLETED'?'提示词证据缺失':'提示词尚未生成'));

    }

    return box;

  }

  function gameplayTests(){
    if(!flow?.preview_id||!['assembly','validation','delivery'].includes(flow.step))return;
    const task=flow.tasks?.[flow.preview_id],progress=task?.gameplay_progress;
    const key=flow.flow_id+':'+flow.preview_id+':tests';
    const box=disclosure(key,'测试项目');box.className='gameplay-tests';
    if(!disclosureState.has(key))box.open=true;
    if(!progress){
      box.append(el('p',['QUEUED','RUNNING'].includes(task?.status)?'尚未取得逐项测试进度。':'此历史任务未保存逐项进度证据；不推测测试结果。'));
    }else if(progress.error&&!(progress.cases||[]).length){
      box.append(el('p',progress.error));
    }else{
      const cases=progress.cases||[];
      box.append(el('p','已完成 '+cases.filter(c=>c.status==='COMPLETED').length+'／'+cases.length+' 项'));
      const list=el('ol');list.className='gameplay-test-list';
      const names={PENDING:'排队中',RUNNING:'进行中',COMPLETED:'已完成',FAILED:'失败',NOT_RUN:'未执行',INTERRUPTED:'执行中断'};
      for(const item of cases){
        const row=el('li');row.className='gameplay-test-item';row.dataset.status=item.status;
        const title=el('div');title.className='gameplay-test-title';
        liveText(title,item.name+' · '+(names[item.status]||'状态待核对'),online&&item.status==='RUNNING');row.append(title);
        if(item.error){const reason=el('p',item.error);reason.className='gameplay-test-error';row.append(reason);}
        list.append(row);
      }
      box.append(list);
      if(progress.error)box.append(el('p',progress.error));
    }
    host.append(box);
  }

  function tasks(){

    if(['assembly','validation'].includes(flow.step)&&flow.status==='FAILED'&&flow.preview_id){

      host.append(button('重新组装并验收（复用已接受素材）',()=>{

        if(confirm('保留本次失败报告，使用相同素材创建新试玩候选并重新编译、验收？不会调用模型。'))void change('retry_preview',{confirm:true});

      }));

    }

    const issues=actionQualityIssues();

    const names={player_run:'主角 Run',player_idle:'主角 Idle',player_airborne:'主角滞空',player_shoot:'主角 Shoot',enemy_run:'敌人 Run'};

    if(issues.length){

      host.append(el('p','动作视频已生成并保存；'+issues.map(([key])=>names[key]||key).join('、')+'未通过程序质量检查，当前不能进入组装。未自动重试。'));

      for(const [key,child] of issues){

        const box=el('section');box.className='card';box.append(el('h3',(names[key]||key)+' · 需要检查'));

        for(const check of child.quality_checks||[]){

          if(check.passed!==false)continue;

          box.append(el('p',check.check==='foreground_scale'

            ?'人物尺寸变化比为 '+check.observed+'，超过上限 '+check.limit+'。'

            :(check.reason||check.check)));

        }

        for(const file of child.files||[]){

          if(/\.mp4$|\/(sheet|pose)\.png$/.test(file.path)){

            const url='/batch-media/'+flow.batch_id+'/'+mediaPath(file.path);

            media(box,url,file.path.endsWith('.mp4'));link(box,'打开原始产物',url);

          }

        }

        host.append(box);

      }

    }

    for(const [id,t] of Object.entries(flow.tasks||{})){

      const warnings=Object.values(t.children||{}).filter(c=>c.quality_passed===false).length;

      const label=t.status==='COMPLETED'&&warnings?'生成完成 · '+warnings+' 项质量检查未通过':t.status;

      const row=disclosure(id,undefined);row.firstChild.remove();row.classList.toggle('image-production-task',flow.step==='images');row.dataset.status=t.status;if(!disclosureState.has(id))row.open=t.status==='RUNNING'||Boolean(t.error);const summary=el('summary');const taskName=taskDisplayName(t);liveText(summary,taskName+' · '+(states[t.status]||'状态待核对'),t.status==='RUNNING');row.append(summary);

      const diagnosis=disclosure(id+':diagnostics','技术诊断信息');diagnosis.className='task-diagnostics';diagnosis.append(el('pre',JSON.stringify({task_id:id,stage:t.pipeline_stage||t.stage,status:t.status,error:t.error,children:t.children},null,2)));row.append(diagnosis);if(t.trial_id||t.children)row.append(promptDetails(id,t));host.append(row);

    }

  }

  function render(){

    presentation();

    updateArchiveLink();

    reset.disabled=!flow||!online||pending||flow.reset_requested;

    if(pending)return;

    // Polling must not destroy an unsaved answer, review checkbox or feedback.

    const progress=Object.entries(flow?.tasks||{}).map(([id,t])=>[id,t.status,t.pipeline_stage,t.stage,t.error,t.prompt_preview,t.gameplay_progress,Object.entries(t.children||{}).map(([k,c])=>[k,c.status,c.stage,c.error,c.video_prompt])]);

    const key=JSON.stringify([flow?.asset_reviews,flow?.asset_review_sha256,flow?.flow_id,flow?.step,flow?.status,flow?.answers?.revision,flow?.review_sha256,flow?.error,flow?.preview_id,flow?.play_url,flow?.discussion?.turns?.length,flow?.discussion?.active_role,flow?.discussion?.status,progress]);

    document.querySelector('#flow-current').textContent=flow?labels[flow.step]+' · '+displayFlowStatus():'开始一款新游戏';

    document.querySelector('#flow-identity').textContent=flow?'本轮游戏创作':'';

    const stepIndex=Math.max(0,flow?steps.indexOf(flow.step):0),allDone=flow?.status==='COMPLETED';

    const list=el('ol');list.className='flow-stepper';list.setAttribute('aria-label','游戏制作进度');

    for(const [index,step] of steps.entries()){

      const complete=allDone||index<stepIndex,current=!allDone&&index===stepIndex;

      const item=el('li');item.className='flow-step'+(complete?' complete':current?' current':'');

      if(current)item.setAttribute('aria-current','step');

      item.setAttribute('aria-label',labels[step]+'，'+(complete?'已完成':current?'当前步骤':'未开始'));

      const mark=el('i',complete?'✓':String(index+1));mark.className='flow-step-mark';mark.setAttribute('aria-hidden','true');

      const label=el('div',labels[step]);label.className='flow-step-label';item.append(mark,label);list.append(item);

    }

    nav.replaceChildren(list);

    const ix=flow?steps.indexOf(flow.step):0;document.querySelector('#workspace-progress-fill').style.width=(flow?.status==='COMPLETED'?100:100*ix/(steps.length-1))+'%';document.querySelector('#workspace-progress').setAttribute('aria-valuenow',String(Math.round(100*ix/(steps.length-1))));liveText(document.querySelector('#progress-value'),actionQualityIssues().length?'质量待审核':(flow?(states[flow.status]||'状态待核对'):'就绪'),online&&['RUNNING','DISCUSSING','QUEUED'].includes(flow?.status));

    if(signature===key)return;signature=key;for(const d of host.querySelectorAll('[data-disclosure]'))disclosureState.set(d.dataset.disclosure,d.open);if(discussionTimer){clearInterval(discussionTimer);discussionTimer=null;}demoRole(null);host.replaceChildren();

    if(!flow){question();return;}

    if(flow.error)host.append(el('pre',flow.error));

    if(flow.reset_requested){host.append(el('p','已停止本轮后续任务。等待安全结束与清理后删除；不会强杀模型。'));return;}

    if(flow.step==='requirements')question();

    else if(flow.step==='design')design();

    else if(flow.status==='AWAITING_REVIEW')review(flow.step==='image_review'?'images':'actions');

    else if(flow.step==='delivery'){

      host.append(el('p','真实玩法门禁通过。以下为当前独立内部试玩，不代表正式发布。'));const actions=el('div');actions.className='delivery-actions';link(actions,'打开本轮试玩',flow.play_url,'delivery-play');link(actions,'下载游戏构建包',flow.download_url,'delivery-download');host.append(actions);

    }else{tasks();}

    gameplayTests();

  }

  // Portable evidence only; downloading does not execute or replay a task.

  const archivePanel=el('details');archivePanel.className='flow-archives';

  archivePanel.append(el('summary','流程记录'));

  const archiveCurrent=el('a','导出本轮完整流程记录');archiveCurrent.target='_blank';archiveCurrent.rel='noopener';

  const archiveNote=el('p','记录包含讨论、提示词、素材和执行结果；重置后仍保留。');

  const archiveHistory=el('div'),archiveStatus=el('p');

  archivePanel.append(archiveCurrent,archiveNote,archiveStatus,archiveHistory);document.querySelector('#flow-identity').after(archivePanel);

  let archiveFreshAt=0,archiveLoading=false;

  function updateArchiveLink(){

    archiveCurrent.hidden=!flow;

    if(flow)archiveCurrent.href='/api/workspace/flows/'+encodeURIComponent(flow.flow_id)+'/archive';

    if(archivePanel.open&&Date.now()-archiveFreshAt>15000)void loadArchives();

  }

  async function loadArchives(){

    if(archiveLoading)return;archiveLoading=true;

    try{

      const response=await fetch('/api/workspace/flows/archives',{cache:'no-store',signal:AbortSignal.timeout(30000)});

      if(!response.ok)throw Error('记录列表读取失败');const value=await response.json();archiveFreshAt=Date.now();archiveHistory.replaceChildren();

      archiveStatus.textContent=value.recording_error?'流程记录保存异常，请展开技术记录核对：'+value.recording_error.error:'';

      for(const item of value.archives||[]){

        const row=el('p'),date=new Date(item.first_observed_at*1000).toLocaleString('zh-CN');

        const a=el('a',(item.flow_id===flow?.flow_id?'本轮':'历史流程')+' · '+date+' · '+(labels[item.flow?.step]||'流程记录')+' · '+(states[item.flow?.status]||'记录中'));

        a.href='/api/workspace/flows/'+encodeURIComponent(item.flow_id)+'/archive';a.target='_blank';a.rel='noopener';row.append(a);

        if(!item.coverage_from_start)row.append(el('small','（接入前已开始，早期时间线可能不完整）'));

        archiveHistory.append(row);

      }

    }catch(e){archiveStatus.textContent='流程记录暂不可读取：'+e.message;}

    finally{archiveLoading=false;}

  }

  archivePanel.addEventListener('toggle',()=>{if(archivePanel.open)void loadArchives();});

  let resetTargetFlow=null;

  const resetDialog=el('dialog');resetDialog.className='reset-dialog';

  const resetTitle=el('h2','确认清空所有资产素材重新开始？');resetTitle.id='reset-dialog-title';

  resetDialog.setAttribute('aria-labelledby',resetTitle.id);

  const resetActions=el('div');resetActions.className='reset-dialog-actions';

  resetActions.append(button('取消',()=>resetDialog.close()),button('确认重置',()=>{resetDialog.close();if(flow?.flow_id!==resetTargetFlow){error('流程已变化，请重新确认重置');return;}if(flow&&online&&!pending)void change('reset',{confirmed:true});}));

  resetDialog.append(resetTitle,resetActions);document.body.append(resetDialog);

  reset.onclick=()=>{if(flow&&!reset.disabled){resetTargetFlow=flow.flow_id;resetDialog.showModal();resetActions.querySelector('button').focus();}};

  const reconnect=button('重新连接',()=>void poll());reconnect.hidden=true;reconnect.style.cssText='margin:0 14px 12px;align-self:flex-start;padding:7px 15px';connection.after(reconnect);

  let pollController=null,pollSequence=0;

  async function poll(force=false){

    if(polling&&!force)return;

    if(force)pollController?.abort();

    const sequence=++pollSequence,policy=connectionPolicy();

    polling=true;reconnect.disabled=true;let received=false;

    const controller=new AbortController();pollController=controller;

    const timer=setTimeout(()=>controller.abort(new DOMException('Connection timed out','TimeoutError')),policy.timeoutMs);

    try{const r=await fetch('/api/workspace/flows/current',{cache:'no-store',priority:'high',signal:controller.signal});const v=await r.json();received=true;if(sequence!==pollSequence)return;if(!r.ok)throw Error(v.error||'状态读取失败');if(!pending)flow=v.flow;steps=v.steps;online=true;window.OGFWorkspaceFlowOnline=true;connection.textContent='已连接';reconnect.hidden=true;render();}

    catch(e){

      if(sequence!==pollSequence)return;

      online=false;window.OGFWorkspaceFlowOnline=false;demoRole(null);reconnect.hidden=false;

      const current=connectionPolicy();

      connection.textContent=current.mode==='input'?'后台暂不可用':current.mode==='discussion'&&controller.signal.aborted?'后台连接超时，正在重连':received?'服务可连接，但页面或状态读取异常：'+String(e.message||e):'连接暂时中断，正在自动重连；已保留当前内容。';

      reset.disabled=true;window.dispatchEvent(new Event('ogf:connection-error'));

    }finally{clearTimeout(timer);if(sequence===pollSequence){polling=false;reconnect.disabled=false;}}

  }

  window.addEventListener('offline',()=>{online=false;reset.disabled=true;});

  window.addEventListener('online',()=>void poll());

  document.addEventListener('visibilitychange',()=>{if(!document.hidden)void poll();});

  let dotFrame=0;setInterval(()=>{if(document.hidden)return;if(!online){document.querySelectorAll('[data-live-dots]').forEach(n=>n.textContent='');return;}dotFrame=(dotFrame+1)%4;document.querySelectorAll('[data-live-dots]').forEach(n=>n.textContent='.'.repeat(dotFrame));},450);

  void poll();setInterval(()=>void poll(),2000);

})();

