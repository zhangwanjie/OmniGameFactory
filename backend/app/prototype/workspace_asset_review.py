"""Version-two per-asset review over the existing durable flow and queue.

No model transport here. A user click persists an intent; existing workers execute it.
"""
import copy
import time
from .registry import digest,atomic
from .workspace_design import briefs
from .image_lab_batches import selection,batch_order

IMAGE_KEYS=('character_sheet','player_idle','enemy','background')
IMAGE_ROLES={'character_sheet':'player','player_idle':'idle','enemy':'enemy','background':'background'}


def image_briefs(design,flow):
    result=briefs(design)
    if flow.get('asset_contract_version')==2:
        result['player_idle']=result['character_sheet'].split('\n画面要求：')[0].replace('主角角色设定图','主角站立图片')+'\n画面要求：仅一个完整主角，朝右侧身，双脚站立，闭嘴休息，保留原有武器与装备，纯绿色背景，四周留边。不绘制多视图、文字或其他角色。'
    for key,feedback in flow.get('image_feedback',{}).items():
        if key in result:result[key]+='\n用户本次修改意见（仅改变本素材表现，保留未要求修改的身份与装备）：'+feedback
    if any(len(v)>4000 for v in result.values()):raise ValueError('素材要求与修改意见合计超过4000字，请精简；不会截断')
    return result


def snapshots(w,f):
    mode='images' if f['step']=='image_review' else 'actions'
    if mode=='images':
        s=w.review_snapshot(f,'review_images')
        return {key:s[role] for key,role in IMAGE_ROLES.items()}
    t=w.lab.batches.read(f['batch_id'])
    if t['status']!='COMPLETED' or t.get('services_restored') is not True:raise ValueError('批次尚未完成或模型恢复未确认')
    w.review_snapshot(f,'review_actions');w.action_quality_warnings(t)
    # Reuse provenance may differ between batches; reviewed media identities cannot.
    return {key:{k:v for k,v in child.items() if k!='reused_from'} for key,child in t['children'].items()}


def mutate_item(w,f,action,p,rid):
    if f.get('asset_contract_version')!=2 or f['step'] not in ('image_review','action_review') or f['status']!='AWAITING_REVIEW':
        raise ValueError('当前不在新版素材审核阶段')
    items=snapshots(w,f);key=p.get('asset_key')
    if key not in items or p.get('asset_sha256')!=digest(items[key]):raise ValueError('素材版本已变化，请刷新后审核')
    mode='images' if f['step']=='image_review' else 'actions'
    reviews=f.setdefault('asset_reviews',{}).setdefault(mode,{})
    if action=='review_asset':
        if p.get('decision')!='approved':raise ValueError('Invalid per-asset decision')
        if key=='character_sheet' and p.get('weapon_confirmed') is not True:raise ValueError('请确认图中已有射击武器')
        warnings=w.action_quality_warnings(w.lab.batches.read(f['batch_id'])) if mode=='actions' else {}
        if warnings.get(key) and p.get('accept_quality_warning') is not True:raise ValueError('请确认接受此素材展示的质量问题')
        reviews[key]={'decision':'approved','asset_sha256':digest(items[key]),'at':time.time(),
            'scope':'INTERNAL_WORKSPACE_REVIEW','quality_warnings':warnings.get(key,[]),
            'program_quality_overridden_by_user':bool(warnings.get(key)),
            'weapon_confirmed':p.get('weapon_confirmed') is True}
        if all(reviews.get(k,{}).get('asset_sha256')==digest(v) and reviews[k]['decision']=='approved' for k,v in items.items()):
            name='review_images' if mode=='images' else 'review_actions'
            f['reviews'][name]={'sha256':digest(w.review_snapshot(f,name)),'decision':'approved','at':time.time(),
                'scope':'INTERNAL_WORKSPACE_REVIEW','confirmed_items':list(items),'individual_receipts':copy.deepcopy(reviews)}
            f.update(step='actions' if mode=='images' else 'assembly',status='QUEUED',error=None)
        return
    feedback=p.get('feedback')
    if not isinstance(feedback,str) or not feedback.strip() or len(feedback)>2000:raise ValueError('请填写1–2000字修改意见')
    from .prompt_normalization import normalize_visual
    adapted=normalize_visual(feedback,key)
    f.setdefault('normalization_history',[]).append(adapted)
    feedback=adapted['normalized']
    # Persist before submitting: crash recovery reuses the same deterministic request.
    intent={'kind':mode,'asset_key':key,'feedback':feedback,'source_sha256':digest(items[key]),'source_batch_id':f.get('batch_id'),'request_id':f['flow_id']+'-adjust-'+rid}
    f.setdefault('adjustment_history',[]).append({**intent,'at':time.time()})
    f['pending_adjustment']=intent
    reviews.pop(key,None)
    if key=='player_run':reviews.pop('player_airborne',None)
    w.save(f)
    finish_adjustment(w,f)


def finish_adjustment(w,f):
    intent=f.get('pending_adjustment')
    if not intent:return
    key=intent['asset_key']
    if intent['kind']=='images':
        previous=f.setdefault('image_feedback',{}).get(key,'')
        combined=(previous+'\n'+intent['feedback']).strip()
        # The persisted intent is retried verbatim after a crash, never appended twice.
        if f.get('image_feedback_request',{}).get(key)!=intent['request_id']:
            f['image_feedback'][key]=combined
            f.setdefault('image_feedback_request',{})[key]=intent['request_id']
        text=image_briefs(f['designs'][-1],f)[key]
        t=w.lab.submit({'kind':key,'requirements':text,'request_id':intent['request_id']},workspace_flow=f['flow_id'])
        f['images'][key]=t['trial_id']
        if t['trial_id'] not in f['owned_roots']:f['owned_roots'].append(t['trial_id'])
        f.update(step='images',status='QUEUED',error=None)
    else:
        t=w.lab.batches.revise(intent['source_batch_id'],key,intent['feedback'],request_id=intent['request_id'],
            image_ids=set(f['images'].values()),execution_design=f['designs'][-1],workspace_flow=f['flow_id'])
        f.setdefault('previous_batch_ids',[]).append(f['batch_id']);f['batch_id']=t['batch_id']
        if t['batch_id'] not in f['owned_roots']:f['owned_roots'].append(t['batch_id'])
        f.update(step='actions',status='QUEUED',error=None)
    f.pop('pending_adjustment',None)
