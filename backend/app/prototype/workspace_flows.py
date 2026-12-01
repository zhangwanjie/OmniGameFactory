"""Durable, single-owner prototype creation flow over the existing lab queue.

The lab already holds its cross-process runner lock. All flow/API transitions use
one RLock; queue mutations additionally use lab.lock in that order. No model IO.
"""
import copy
import json
from pathlib import Path
import re
import shutil
import threading
import time
from uuid import uuid4

from .registry import atomic, digest, sha
from .workspace_design import questionnaire, session, make_design, briefs, execution_identity
from app.planning.engine import transition, view

STEPS = ['requirements', 'design', 'images', 'image_review', 'actions',
         'action_review', 'assembly', 'validation', 'delivery']
BAD = {'FAILED', 'CANCELLED', 'OUTCOME_UNKNOWN', 'RESOURCE_RECOVERY_FAILED'}


def reset_requested(root, flow_id):
    if not flow_id:
        return False
    if not re.fullmatch(r'flow_[0-9a-f]{32}', flow_id):
        raise ValueError('Invalid flow identity')
    path = Path(root)/'workspace-flows'/flow_id/'state.json'
    return not path.exists() or json.loads(path.read_bytes()).get('reset_requested', False)


def may_execute(root, flow_id):
    if not flow_id:return True  # Existing 18073 independent tickets unchanged.
    if reset_requested(root,flow_id):return False
    base=Path(root)/'workspace-flows'
    f=json.loads((base/flow_id/'state.json').read_bytes())
    current=json.loads((base/'current.json').read_bytes())
    return current['flow_id']==flow_id and f['status'] in ('QUEUED','RUNNING','DISCUSSING')


class WorkspaceFlows:
    def __init__(self, lab):
        self.lab, self.root, self.lock = lab, lab.root/'workspace-flows', threading.RLock()
        from .workspace_archive import FlowArchive
        self.archive = FlowArchive(Path(__file__).resolve().parents[3], queue=lab.root)

    def path(self, fid):
        if not isinstance(fid, str) or not re.fullmatch(r'flow_[0-9a-f]{32}', fid):
            raise ValueError('Invalid flow ID')
        return self.root/fid/'state.json'

    def current(self):
        pointer = self.root/'current.json'
        if not pointer.exists():
            return None
        return json.loads(self.path(json.loads(pointer.read_bytes())['flow_id']).read_bytes())

    def save(self, f, before=None):
        if before is not None and digest(before) == digest(f):
            return
        f['revision'] += 1
        f['updated_at'] = time.time()
        atomic(self.path(f['flow_id']), f)
        self.archive.record_revision(f)

    def create(self, request_id, fid=None, *, publish=True):
        fid = fid or 'flow_'+uuid4().hex
        f = {'schema': 'ogf-workspace-flow-1', 'asset_contract_version':getattr(self.lab,'workspace_asset_contract_version',1), 'asset_reviews':{}, 'flow_id': fid, 'revision': 0,
             'created_at': time.time(), 'updated_at': time.time(), 'step': 'requirements',
             'status': 'AWAITING_INPUT', 'genre_id': None, 'questionnaire': None, 'answers': None,
             'designs': [], 'confirmed_design': None, 'images': {}, 'batch_id': None,
             'preview_id': None, 'reviews': {}, 'requests': {}, 'owned_roots': [],
             'reset_requested': False, 'create_request_id': request_id, 'intents': {}}
        atomic(self.path(fid), f)
        self.archive.record_revision(f)
        if publish:atomic(self.root/'current.json', {'flow_id': fid})
        return f

    def payload(self):
        with self.lock:
            f = self.current()
            if f is None:
                return {'flow': None, 'steps': STEPS}
            result = copy.deepcopy(f)
            result.pop('requests', None)
            if f['designs']:result['design_sha256']=digest(f['designs'][-1])
            if f.get('proposed_text'):result['proposal_sha256']=digest(f['proposed_text'])
            if f.get('answers'):
                result['questionnaire_view'] = view(f['answers'], f['questionnaire']['definition'])
            result['tasks'] = self.tasks(f)
            if f.get('asset_contract_version')==2 and f['step'] in ('image_review','action_review') and f['status']=='AWAITING_REVIEW':
                from .workspace_asset_review import snapshots
                result['asset_review_sha256']={k:digest(v) for k,v in snapshots(self,f).items()}
            return {'flow': result, 'steps': STEPS}

    def tasks(self, f):
        result = {}
        for name in f['owned_roots']:
            path = self.lab.root/name/'ticket.json'
            if path.exists():
                t = json.loads(path.read_bytes())
                if t.get('workspace_flow_id') != f['flow_id']:
                    raise ValueError('Task ownership changed')
                if t.get('trial_id') and t.get('job_id'):
                    preview = self.lab.prompt_preview(t) if hasattr(self.lab, 'prompt_preview') else None
                    if preview is not None:t['prompt_preview'] = preview
                    manifest=self.lab.root/name/'data/manifests/prototype.json'
                    if manifest.exists():
                        job=json.loads(manifest.read_bytes()).get('jobs',{}).get(t['job_id'],{})
                        t['pipeline_stage']=job.get('stage')
                result[name] = t
        bid = f.get('batch_id')
        if bid and f.get('preview_id'):
            p = self.lab.root/bid/'previews'/f['preview_id']/'ticket.json'
            if p.exists():
                ticket = json.loads(p.read_bytes())
                from .gameplay_progress import read_progress
                progress = read_progress(p.parent/'browser-report', ticket)
                if progress is not None:ticket['gameplay_progress'] = progress
                result[f['preview_id']] = ticket
        return result

    def mutate(self, fid, data):
        with self.lock:
            f = self.current()
            if f is None or f['flow_id'] != fid:
                raise ValueError('流程已变化，请刷新')
            if not isinstance(data, dict) or set(data) != {'expected_revision', 'request_id', 'action', 'payload'}:
                raise ValueError('Invalid flow request')
            rid = data['request_id']
            if not isinstance(rid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', rid):
                raise ValueError('Invalid request ID')
            signature = digest({k:v for k,v in data.items() if k != 'expected_revision'})
            if rid in f['requests']:
                if f['requests'][rid] != signature:
                    raise ValueError('Idempotency conflict')
                return self.payload()
            if type(data['expected_revision']) is not int or data['expected_revision'] != f['revision']:
                raise ValueError('流程修订已变化，请刷新后重试')
            action, p = data['action'], data['payload']
            if not isinstance(p, dict):
                raise ValueError('Invalid payload')
            if f['reset_requested']:
                raise ValueError('正在重置，禁止提交新操作')
            if action == 'reset':
                if p != {'confirmed': True}:
                    raise ValueError('必须明确确认删除当前整轮数据')
                f.update(reset_requested=True, status='RESET_PENDING', reset_request_id=rid, error=None)
            elif action == 'submit_brief':
                if f['step'] not in ('requirements','design') or f['confirmed_design']:
                    raise ValueError('当前流程已确认，不能修改原需求')
                from .workspace_brief import validate_text
                from .workspace_discussion import create_ticket
                if f.get('discussion_id') and self.tasks(f).get(f['discussion_id'],{}).get('status') in ('QUEUED','RUNNING','OUTCOME_UNKNOWN'):
                    raise ValueError('讨论正在执行或结果未知，不能重复提交')
                from .prompt_normalization import normalize_brief
                normalized=normalize_brief(p.get('text'))
                text=validate_text(normalized['normalized'])
                f.setdefault('normalization_history',[]).append(normalized)
                ticket=create_ticket(self.lab.root,f['flow_id'],text,rid)
                f['owned_roots'].append(ticket['discussion_id'])
                f.update(brief_text=text,brief_protocol='single_brief_1', discussion_id=ticket['discussion_id'],
                    proposed_text='',discussion=ticket,step='design',status='DISCUSSING',error=None)
            elif action == 'edit_brief':
                if f['confirmed_design'] or f['step']!='design' or f['status']=='DISCUSSING':raise ValueError('当前不能修改需求')
                f.update(step='requirements',status='AWAITING_INPUT',error=None)
            elif action == 'confirm_proposal':
                if f['step']!='design' or f['status']!='AWAITING_CONFIRMATION' or f.get('brief_protocol')!='single_brief_1':
                    raise ValueError('讨论尚未结束，或没有待确认的方案')
                if p.get('proposal_sha256')!=digest(f['proposed_text']):raise ValueError('方案版本已变化，请刷新')
                from .workspace_brief import structured
                from .prompt_normalization import normalize_brief
                normalized=normalize_brief(p.get('text'))
                f.setdefault('normalization_history',[]).append(normalized)
                if normalized['normalized']!=p['text']:
                    # User must see and confirm adapted requirements before any Job.
                    f.update(proposed_text=normalized['normalized'],error=None)
                else:
                    envelope,state,provenance=structured(p.get('text'))
                    f.update(genre_id='side_scroller_shooter',questionnaire=envelope,answers=state,
                             approved_brief=p['text'],brief_provenance=provenance)
                    d=make_design(self.lab,f);briefs(d)
                    f['designs'].append(d)
                    f['confirmed_design']={'sha256':digest(d),'document_sha256':d['document_sha256'],
                        'scope':'LOCAL_WORKSPACE_CONFIRMATION','at':time.time(),
                        'approved_text_sha256':digest(p['text'])}
                    f.update(step='images',status='QUEUED',error=None)
            elif action == 'genre':
                if f['step'] != 'requirements' or f['genre_id'] is not None or p != {'genre_id':'side_scroller_shooter'}:
                    raise ValueError('仅支持横版射击；类型已经选择时请重置')
                f['questionnaire'], f['answers'] = session()
                f['genre_id'] = p['genre_id']
            elif action in ('answer', 'navigate'):
                if f['step'] not in ('requirements', 'design') or f['confirmed_design']:
                    raise ValueError('设计已确认；从零开始请重置')
                f['answers'] = transition(f['answers'], f['questionnaire'], action, p['question_id'], p.get('value'))
                f.update(step='requirements', status='AWAITING_INPUT', error=None)
            elif action == 'design':
                if f['step'] != 'requirements' or not f['answers']:
                    raise ValueError('请先完成问卷')
                f['answers'] = transition(f['answers'], f['questionnaire'], 'complete')
                d = make_design(self.lab, f)
                briefs(d)  # Validate combined prompts before confirming/queueing.
                f['designs'].append(d)
                f.update(step='design', status='AWAITING_CONFIRMATION', error=None)
            elif action == 'confirm_design':
                if f['step'] != 'design' or not f['designs']:
                    raise ValueError('没有待确认的设计')
                d = f['designs'][-1]
                if p != {'design_sha256': digest(d)} or execution_identity(self.lab) != d['execution']:
                    raise ValueError('设计或执行模板已变化')
                fresh = make_design(self.lab, {**f, 'designs': f['designs'][:-1]})
                if digest(fresh) != digest(d):
                    raise ValueError('设计与最新问卷/模板不一致')
                f['confirmed_design'] = {'sha256':digest(d), 'document_sha256':d['document_sha256'],
                                         'scope':'LOCAL_WORKSPACE_CONFIRMATION', 'at':time.time()}
                f.update(step='images', status='QUEUED', error=None)
            elif action == 'retry_preview':
                if (f['step'] not in ('assembly','validation') or f['status']!='FAILED'
                        or not f.get('preview_id') or p!={'confirm':True}):
                    raise ValueError('仅已停止的组装验收可以明确重试')
                old=self.lab.batches.read(f['batch_id'])
                from .image_lab_batches import LabBatches
                previous=self.lab.root/f['batch_id']/'previews'/f['preview_id']/'ticket.json'
                prior=json.loads(previous.read_bytes())
                if prior['status']!='FAILED' or not old.get('services_restored'):
                    raise ValueError('原组装未结束或资源未恢复')
                if digest(self.review_snapshot(f,'review_actions'))!=f['reviews']['review_actions']['sha256']:
                    raise ValueError('已审核素材发生变化，不能重用')
                f.setdefault('previous_preview_ids',[]).append(f['preview_id'])
                f['preview_attempt']=f.get('preview_attempt',0)+1
                f.update(preview_id=None,step='assembly',status='QUEUED',error=None)
            elif action in ('review_asset','adjust_asset'):
                from .workspace_asset_review import mutate_item
                mutate_item(self,f,action,p,rid)
            elif action in ('review_images', 'review_actions'):
                if f.get('asset_contract_version')==2:raise ValueError('新版流程请逐项审核素材')
                stage = 'image_review' if action == 'review_images' else 'action_review'
                if f['step'] != stage or f['status'] != 'AWAITING_REVIEW':
                    raise ValueError('当前不是对应审核阶段')
                snapshot = self.review_snapshot(f, action)
                if p.get('sha256') != digest(snapshot) or p.get('decision') not in ('approved', 'rejected'):
                    raise ValueError('审核对象变化或决定非法')
                if action == 'review_images' and p.get('decision') == 'approved' and p.get('weapon_confirmed') is not True:
                    raise ValueError('请确认主角已有射击武器')
                keys = {'character_sheet','enemy','background'} if action == 'review_images' else set(__import__('app.prototype.image_lab_batches',fromlist=['ORDER']).ORDER)
                if p['decision'] == 'approved' and set(p.get('confirmed_items', [])) != keys:
                    raise ValueError('请逐项检查并确认全部素材')
                warnings=self.action_quality_warnings(self.lab.batches.read(f['batch_id'])) if action=='review_actions' else {}
                if p['decision']=='approved' and set(p.get('accepted_quality_items',[]))!=set(warnings):
                    raise ValueError('请明确接受各项程序质量提示后继续')
                feedback=p.get('feedback','')
                if not isinstance(feedback,str) or len(feedback)>4000:raise ValueError('审核意见最多4000字符，不截断')
                f['reviews'][action] = {'sha256':digest(snapshot), 'decision':p['decision'],
                    'feedback':feedback, 'at':time.time(),
                    'scope':'INTERNAL_WORKSPACE_REVIEW', 'confirmed_items':p.get('confirmed_items',[]),
                    'quality_warnings':warnings,'accepted_quality_items':p.get('accepted_quality_items',[]),
                    'program_quality_overridden_by_user':bool(warnings) and p['decision']=='approved'}
                if p['decision'] == 'rejected':
                    f.update(status='REJECTED', error='用户未通过审核；不自动重新生成')
                else:
                    f.update(step='actions' if action == 'review_images' else 'assembly', status='QUEUED', error=None)
            else:
                raise ValueError('Unsupported flow action')
            f['requests'][rid] = signature
            self.save(f)
            return self.payload()

    def start(self, data):
        with self.lock:
            if not isinstance(data, dict) or set(data) != {'request_id'} or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', str(data['request_id'])):
                raise ValueError('Invalid create request')
            if self.current() is not None:
                return self.payload()  # Never create another concurrent flow.
            self.create(data['request_id'])
            return self.payload()

    def action_quality_warnings(self, batch):
        from .asset_results import blocking_quality_checks, visual_quality_warnings
        issues={}
        for key,child in batch['children'].items():
            checks=child.get('quality_checks',[])
            if blocking_quality_checks(checks):
                raise ValueError('动作文件或解码校验失败，不能作为可用素材继续')
            warnings=visual_quality_warnings(checks)
            if child.get('quality_passed') is not True and not warnings:
                raise ValueError('缺少可核验的质量检查记录')
            if warnings:issues[key]=warnings
        return issues

    def review_snapshot(self, f, action):
        from .image_lab_actions import safe_file
        if action == 'review_images':
            from .image_lab_batches import selection
            return selection(self.lab, set(f['images'].values()),contract_version=f.get('asset_contract_version',1))
        t = self.lab.batches.read(f['batch_id'])
        for c in t['children'].values():
            for item in c['files']:
                safe_file(self.lab.root/t['batch_id']/'data', item)
        return {'batch_id':t['batch_id'], 'children':t['children'], 'selection_sha256':t['selection_sha256']}

    def tick(self):
        with self.lock:
            journal = self.root/'reset-journal.json'
            if journal.exists():
                old = json.loads(journal.read_bytes())
                p = self.path(old['flow_id'])
                if p.exists():
                    with self.lab.lock:self._delete(json.loads(p.read_bytes()))
                else:
                    receipt = json.loads((self.root/'resets'/(old['flow_id']+'.json')).read_bytes())
                    atomic(self.root/'current.json', {'flow_id':receipt['new_flow_id']})
                    self._finish_reset_halt(receipt.get('recovery'))
                    journal.unlink()
                return
            f = self.current()
            if f is None:
                return
            before = copy.deepcopy(f)
            try:
                # Adopt deterministic intents committed before an API/worker crash.
                for p in sorted(self.lab.root.glob('trial_*/ticket.json'),key=lambda p:json.loads(p.read_bytes()).get('created_at',0)):
                    t = json.loads(p.read_bytes())
                    if t.get('workspace_flow_id') == f['flow_id']:
                        f['images'][t['kind']] = t['trial_id']
                        if t['trial_id'] not in f['owned_roots']:
                            f['owned_roots'].append(t['trial_id'])
                for p in sorted(self.lab.root.glob('batch_*/ticket.json'),key=lambda p:json.loads(p.read_bytes()).get('created_at',0)):
                    t = json.loads(p.read_bytes())
                    if t.get('workspace_flow_id') == f['flow_id']:
                        f['batch_id'] = t['batch_id']
                        if t['batch_id'] not in f['owned_roots']:
                            f['owned_roots'].append(t['batch_id'])
                if f['reset_requested']:
                    self.save(f, before)
                    self.reset(f)
                    return
                if (f['step']=='actions' and f['status']=='FAILED'
                        and f.get('error')=='ValueError: 动作程序质量检查未全部通过；保留结果，不自动重试'
                        and f.get('batch_id')):
                    batch=self.lab.batches.read(f['batch_id'])
                    if batch['status']=='COMPLETED' and batch.get('services_restored') is True:
                        self.action_quality_warnings(batch)
                        f['quality_review_transition']={'previous_status':'FAILED','previous_error':f['error'],'at':time.time()}
                        f.update(step='action_review',status='AWAITING_REVIEW',error=None)
                        f['review_sha256']=digest(self.review_snapshot(f,'review_actions'))
                        self.save(f,before);return
                if f['status'] in ('FAILED','REJECTED','OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED','COMPLETED'):
                    return
                if f['status']=='DISCUSSING':
                    if f.get('discussion_id'):
                        ticket=json.loads((self.lab.root/f['discussion_id']/'ticket.json').read_bytes())
                        f['discussion']=ticket
                        if ticket['status']=='COMPLETED' and ticket.get('services_restored') is True and not (getattr(self.lab,'active_ticket',None) or {}).get('discussion_id'):
                            f.update(status='AWAITING_CONFIRMATION',proposed_text=ticket['proposed_text'])
                        elif ticket['status'] in BAD:
                            f.update(status=ticket['status'],error=ticket.get('error'))
                    else:
                        # Legacy script records remain historical; never launch a model for them.
                        if time.time()>=f['discussion']['complete_at']:f['status']='AWAITING_CONFIRMATION'
                    self.save(f,before)
                    return
                if f.get('pending_adjustment'):
                    from .workspace_asset_review import finish_adjustment
                    finish_adjustment(self,f)
                self.advance(f)
            except Exception as e:
                f.update(status='FAILED', error=type(e).__name__+': '+str(e))
            self.save(f, before)

    def advance(self, f):
        if f['step'] not in ('images','actions','assembly','validation'):
            return
        if self.lab.halted or (self.lab.root/'PAUSED.json').exists():
            f['status'] = 'BLOCKED_QUEUE'
            return
        d = f['designs'][-1]
        if f['confirmed_design']['sha256'] != digest(d) or execution_identity(self.lab) != d['execution']:
            raise ValueError('Confirmed design/template identity changed')
        if f['step'] == 'images':
            from .workspace_asset_review import image_briefs
            for kind, text in image_briefs(d,f).items():
                if kind not in f['images']:
                    f['intents'][kind] = f['flow_id']+'-'+kind
                    self.save(f)  # Intent persists before creating the queue ticket.
                    t = self.lab.submit({'kind':kind, 'requirements':text, 'request_id':f['intents'][kind]}, workspace_flow=f['flow_id'])
                    f['images'][kind] = t['trial_id']
                    f['owned_roots'].append(t['trial_id'])
            tasks = self.tasks(f)
            rows = [tasks[v] for v in f['images'].values()]
            if self.check_tasks(f, rows):
                f.update(step='image_review', status='AWAITING_REVIEW')
                f['review_sha256'] = digest(self.review_snapshot(f, 'review_images'))
        elif f['step'] == 'actions':
            if not f['batch_id']:
                from .image_lab_batches import selection
                s = selection(self.lab, set(f['images'].values()),contract_version=f.get('asset_contract_version',1))
                if digest(s) != f['reviews']['review_images']['sha256']:
                    raise ValueError('Approved references changed')
                f['intents']['batch'] = f['flow_id']+'-batch'
                self.save(f)
                t = self.lab.batches.submit({'request_id':f['intents']['batch'], 'selection_sha256':digest(s), 'weapon_confirmed':True},
                    workspace_flow=f['flow_id'], image_ids=set(f['images'].values()), execution_design=d,contract_version=f.get('asset_contract_version',1))
                f['batch_id'] = t['batch_id'];f['owned_roots'].append(t['batch_id'])
            t = self.lab.batches.read(f['batch_id'])
            if self.check_tasks(f, [t]):
                self.action_quality_warnings(t)  # Technical failures still block.
                f.update(step='action_review', status='AWAITING_REVIEW', error=None)
                f['review_sha256'] = digest(self.review_snapshot(f, 'review_actions'))
        else:
            bid = f['batch_id']
            t = self.lab.batches.read(bid)
            if digest(self.review_snapshot(f, 'review_actions')) != f['reviews']['review_actions']['sha256']:
                raise ValueError('Reviewed action evidence changed')
            rid = f['flow_id']+'-preview'+('-'+str(f['preview_attempt']) if f.get('preview_attempt') else '')
            f['intents']['preview'] = rid
            self.save(f)
            p = self.lab.batches.request_preview(bid, {'request_id':rid, 'batch_sha256':digest(t)})
            f['preview_id'] = p['preview_id']
            if self.check_tasks(f, [p]):
                if not p.get('activated') or p.get('gameplay_cases') != 10:
                    raise ValueError('Preview was not activated by real gameplay gate')
                f.update(step='delivery', status='COMPLETED', play_url=p['play_url'],
                         download_url='/lab-build/'+bid+'/'+p['preview_id'])
            else:
                # Display-only stage information already emitted by the builder.
                from .workspace_activity import snapshot
                active = snapshot(self.lab.root)['roles']
                f['step'] = 'validation' if active['tester']['working'] else 'assembly'

    def check_tasks(self, f, rows):
        bad = next((t for t in rows if t['status'] in BAD), None)
        if bad:
            f.update(status=bad['status'], error=bad.get('error') or '阶段未通过，不自动重试')
            return False
        if all(t['status'] == 'COMPLETED' for t in rows):
            if getattr(self.lab,'active_ticket',{} ) and self.lab.active_ticket.get('workspace_flow_id')==f['flow_id']:
                f['status']='RUNNING'
                return False
            if any(t.get('services_restored') is False for t in rows):
                raise ValueError('Services not restored')
            return True
        f['status'] = 'RUNNING' if any(t['status']=='RUNNING' for t in rows) else 'QUEUED'
        return False

    def reset(self, f):
        # Queue admission and the deletion boundary share lab.lock with tick().
        with self.lab.lock:
            tasks = self.tasks(f)
            for t in tasks.values():
                if t['status'] == 'QUEUED':
                    if t.get('preview_id'):
                        p = self.lab.root/t['batch_id']/'previews'/t['preview_id']/'ticket.json'
                    else:
                        p = self.lab.root/t.get('discussion_id',t.get('batch_id',t.get('trial_id','')))/'ticket.json'
                    t.update(status='CANCELLED', error='User requested full workspace reset')
                    atomic(p, t)
            active=getattr(self.lab,'active_ticket',None)
            if any(t['status']=='RUNNING' for t in tasks.values()) or (active and active.get('workspace_flow_id')==f['flow_id']):
                f.update(status='RESET_PENDING', error='等待当前调用结束及服务清理；后续阶段已停止')
                self.save(f);return
            uncertain=[(key,t) for key,t in tasks.items() if t['status'] in ('OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED') or t.get('services_restored') is False]
            if self.lab.halted or uncertain:
                # Discarding unknown output is not permission to replay it.
                if (not uncertain or any(t.get('services_restored') is not True or not t.get('finished_at') for _,t in uncertain)
                        or not callable(getattr(self.lab,'reset_resource_guard',None))):
                    f.update(status='RESET_BLOCKED', error='等待资源恢复确认；结果未知不会自动重试，尚未删除文件')
                    self.save(f);return
                halt=self.lab.root/'HALTED.json'
                reason=json.loads(halt.read_bytes()).get('reason') if halt.exists() else None
                allowed={'Unknown batch model outcome'}
                allowed.update('Service restore failed or outcome unknown: '+key for key,_ in uncertain)
                if self.lab.halted and reason not in allowed:
                    f.update(status='RESET_BLOCKED',error='其他原因导致队列暂停，不能随本轮重置解除')
                    self.save(f);return
                f['reset_recovery']={'halt_sha256':sha(halt) if halt.exists() else None,
                    'discarded_unknown_tasks':[{'task_id':key,'status':t['status']} for key,t in uncertain],
                    'outcomes_remain_unknown':True}
                self.save(f)
            self._delete(f)

    def _finish_reset_halt(self, recovery):
        if not recovery:return
        halt=self.lab.root/'HALTED.json'
        expected=recovery.get('halt_sha256')
        if halt.exists():
            if not expected or sha(halt)!=expected:raise ValueError('Queue halt changed during reset')
            halt.unlink()
        self.lab.halted=False

    def _delete(self, f):
        if f.get('reset_recovery'):
            guard=getattr(self.lab,'reset_resource_guard',None)
            if not callable(guard):
                f.update(status='RESET_BLOCKED',error='缺少资源实时核验入口；尚未继续删除')
                self.save(f);return
            try:
                with guard(f):
                    self._delete_files(f)
            except Exception as e:
                f.update(status='RESET_BLOCKED',error='重置资源核验未通过：'+str(e))
                if self.path(f['flow_id']).exists():self.save(f)
            return
        self._delete_files(f)

    def _delete_files(self, f):
        roots = set(f['owned_roots'])
        # External registered tickets/manifests must not hold a reference to any
        # owned root. Block, rather than silently break another flow's assets.
        for p in self.lab.root.rglob('*.json'):
            rel = p.relative_to(self.lab.root)
            if rel.parts[0] in roots or (rel.parts[0]=='workspace-flows' and f['flow_id'] in rel.parts):
                continue
            if rel.parts[0]=='workspace-flows' and p.name=='current.json':
                continue
            if p == self.root/'reset-journal.json':continue
            if p == self.lab.root/'HALTED.json' and f.get('reset_recovery') and sha(p)==f['reset_recovery']['halt_sha256']:continue
            raw = p.read_text(encoding='utf8')
            if any(n in raw for n in roots):
                f.update(status='RESET_BLOCKED', error='本轮素材被其他记录引用：'+str(rel))
                self.save(f);return
        journal = self.root/'reset-journal.json'
        existing = json.loads(journal.read_bytes()) if journal.exists() else None
        if existing and existing['flow_id'] != f['flow_id']:
            raise ValueError('Another reset journal needs recovery')
        # Persist an explicit file inventory before deletion. Symlinks are never
        # traversed. Only generated roots registered to this exact flow qualify.
        if not existing:
            entries = []
            for n in sorted(roots):
                if not re.fullmatch(r'(trial|batch|discussion)_[0-9a-f]{32}',n):
                    raise ValueError('Unsafe reset root')
                root = self.lab.root/n
                if root.is_symlink() or not root.resolve().is_relative_to(self.lab.root.resolve()):
                    raise ValueError('Unsafe reset path')
                for p in root.rglob('*'):
                    if p.is_symlink():
                        raise ValueError('Symlink in reset inventory')
                    if p.is_file():
                        entries.append({'path':p.relative_to(self.lab.root).as_posix(), 'sha256':sha(p)})
            existing = {'flow_id':f['flow_id'], 'new_flow_id':'flow_'+uuid4().hex,
                        'request_id':f['reset_request_id'], 'roots':sorted(roots), 'files':entries}
            atomic(journal, existing)
        self.archive.seal_for_reset(f)
        for item in existing['files']:
            p = self.lab.root/item['path']
            if not p.resolve().is_relative_to(self.lab.root.resolve()) or p.is_symlink():
                raise ValueError('Unsafe deletion inventory')
            if p.exists():
                if sha(p) != item['sha256']:
                    raise ValueError('Reset file changed after deletion inventory')
                p.unlink()
        for n in existing['roots']:
            base = self.lab.root/n
            if base.exists():
                # No recursive delete of unregistered late-arriving files.
                for p in sorted(base.rglob('*'),key=lambda x:len(x.parts),reverse=True):
                    if p.is_dir():p.rmdir()
                base.rmdir()
        # Receipt and fresh pointer are durable before old private state removal.
        receipt_path = self.root/'resets'/(f['flow_id']+'.json')
        if receipt_path.exists():
            new_id = json.loads(receipt_path.read_bytes())['new_flow_id']
            atomic(self.root/'current.json', {'flow_id':new_id})
        else:
            if not self.path(existing['new_flow_id']).exists():
                self.create('reset-'+f['reset_request_id'], existing['new_flow_id'], publish=False)
            atomic(receipt_path, {'flow_id':f['flow_id'], 'new_flow_id':existing['new_flow_id'],
                                  'request_id':f['reset_request_id'], 'at':time.time(), 'deleted':True,
                                  'recovery':f.get('reset_recovery')})
            atomic(self.root/'current.json', {'flow_id':existing['new_flow_id']})
        self._finish_reset_halt(f.get('reset_recovery'))
        old_root=self.path(f['flow_id']).parent
        if old_root.is_symlink() or not old_root.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('Unsafe old flow state root')
        shutil.rmtree(old_root)
        journal.unlink(missing_ok=True)
