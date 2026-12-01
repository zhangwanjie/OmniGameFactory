"""Shared, persistent production results and explicit user decisions.

Uses the existing registry lock, Jobs, events and asset versions. No transport,
model lifecycle operations or automatic retries live in this module.
"""
import copy
import json
from pathlib import Path
import shutil
from uuid import uuid4

from .registry import digest, now, sha, atomic

MODEL_KEYS = ('zimage_turbo', 'h3_ref2va_int8')
EXECUTION = ('RUNNING', 'SUCCESS', 'FAILED', 'OUTCOME_UNKNOWN')
QUALITY = ('NOT_CHECKED', 'QUALITY_PASSED', 'NEEDS_REVISION', 'INVALID_OUTPUT')
DECISIONS = ('NOT_REQUIRED', 'WAITING_USER_DECISION', 'REGENERATION_REQUESTED',
             'REGENERATION_RUNNING', 'DEFERRED', 'APPROVED', 'REJECTED')
ACTIVE = ('QUEUED', 'RUNNING', 'OUTCOME_UNKNOWN')


def target(job):
    return {k: job[k] for k in ('slot', 'package_id', 'action_id') if k in job}


def reference_snapshot(m, job):
    if job.get('reference_override'):
        override=job['reference_override']
        return {'asset_id':override['asset_id'],'files':[copy.deepcopy(override['file'])],
                'review_ids':[override['review_id']]}
    if job.get('package_id'):
        p=m['player_action_packages'][job['package_id']]
        return {'asset_id':p['reference_asset_id'],'files':[copy.deepcopy(p['reference_file'])],
                'review_ids':[p['reference_review_receipt']['review_id']]}
    if job.get('purpose') not in ('video','video_revision','video_transport_recovery','sprite_postprocessing'):
        return None  # A revision parent is not image conditioning in Z-Image.
    found=[a for vs in m['assets'].values() for a in vs if a['asset_id']==job.get('parent')]
    if not found:return None
    asset=found[0];rid=asset['metadata'].get('reference_asset_id')
    if rid:
        original=[a for vs in m['assets'].values() for a in vs if a['asset_id']==rid]
        if original:asset=original[0]
    files=[f for f in asset['files'] if f['path'].endswith('character_sheet.png')]
    if not files:files=[f for f in asset['files'] if f['path'].endswith('portrait.png')]
    return {'asset_id':asset['asset_id'],'files':copy.deepcopy(files),
            'review_ids':[r['review_id'] for r in m['reviews'].values() if r['request']['asset_id']==asset['asset_id'] and r['request']['decision']=='APPROVED']}


def _result(m, jid):
    j = m['jobs'][jid]
    return m.setdefault('asset_results', {}).setdefault(jid, {
        'schema': 'asset-production-result-1', 'job_id': jid, 'target': target(j),
        'execution_status': 'RUNNING' if j['status'] in ACTIVE else 'FAILED',
        'quality_status': 'NOT_CHECKED', 'decision_status': 'NOT_REQUIRED',
        'stages': {}, 'files': [], 'checks': [], 'created_at': now(),
        'automatic_retries': 0, 'reconciliation_required': False,
        'input_reference':reference_snapshot(m,j),'prompt_version':'prompt-'+jid,
        'production_version':j.get('production_version'),
    })


def _files(reg, paths):
    out = []
    for path in paths:
        p = Path(path).resolve()
        if not p.is_relative_to(reg.root) or not p.is_file():
            raise ValueError('Result evidence outside project or missing')
        out.append({'path': p.relative_to(reg.root).as_posix(),
                    'sha256': sha(p), 'bytes': p.stat().st_size})
    return sorted(out, key=lambda f: f['path'])


def verify_files(reg, files):
    for f in files:
        p = (reg.root / f['path']).resolve()
        if not p.is_relative_to(reg.root) or not p.is_file() or sha(p) != f['sha256']:
            raise ValueError('Result evidence changed or missing')


def result_sha(result):
    return digest(result)


def quality_images(paths, expected_size=None, *, transparent=False):
    """Technical checks only. Identity/OCR/composition remain human review."""
    from .media import inspect_png
    checks = []
    for path in paths:
        try:
            info = inspect_png(path, expected_size, transparent)
            checks.append({'check': 'image_integrity_dimensions_alpha', 'passed': True,
                           'file': Path(path).name, 'observed': info})
        except Exception as e:
            checks.append({'check': 'image_integrity_dimensions_alpha', 'passed': False,
                           'file': Path(path).name, 'reason': str(e)})
    checks.append({'check': 'identity_costume_palette_text_composition',
                   'passed': None, 'method': 'human_review_required',
                   'reason': 'No automatic identity recognition or OCR is claimed'})
    return checks


VISUAL_QUALITY_CHECKS = frozenset({
    'foreground_boundary', 'normalized_foreground_center_drift', 'foreground_scale',
    'identity_costume_palette_text_composition', 'camera_motion_identity_action_semantics',
})

def blocking_quality_checks(checks):
    return [c for c in checks if c.get('passed') is False and c.get('check') not in VISUAL_QUALITY_CHECKS]

def visual_quality_warnings(checks):
    return [copy.deepcopy(c) for c in checks if c.get('passed') is False and c.get('check') in VISUAL_QUALITY_CHECKS]


def quality_frames(paths, *, movement_limit=.35, scale_ratio_limit=1.25):
    """Green-screen foreground bounds with border noise tolerance; no claim of semantic action recognition."""
    from PIL import Image
    checks, bounds, areas, centers = [], [], [], []
    for i, path in enumerate(paths):
        try:
            im = Image.open(path).convert('RGB'); w, h = im.size
            mask = Image.new('1', im.size)
            mask.putdata([not (g > 75 and (g - max(r, b) >= 25 or (g > r * 1.10 and g > b * 1.20)))
                          for r, g, b in im.getdata()])
            box = mask.getbbox(); bounds.append(box)
            if not box:
                valid = False
                reason = 'Blank character frame (no foreground detected)'
            else:
                pixels = mask.load()
                edge_pixels = 0
                edges = []
                top_hits = sum(1 for x in range(w) if pixels[x, 0])
                bottom_hits = sum(1 for x in range(w) if pixels[x, h - 1])
                left_hits = sum(1 for y in range(h) if pixels[0, y])
                right_hits = sum(1 for y in range(h) if pixels[w - 1, y])
                if top_hits > 8: edges.append(f'top({top_hits}px)')
                if bottom_hits > 8: edges.append(f'bottom({bottom_hits}px)')
                if left_hits > 8: edges.append(f'left({left_hits}px)')
                if right_hits > 8: edges.append(f'right({right_hits}px)')
                edge_pixels = top_hits + bottom_hits + left_hits + right_hits
                # 只有当边缘触碰的像素超过噪声阈值时，才判定为严重肢体截断
                valid = len(edges) == 0
                reason = None if valid else f'Character clipped at border: {", ".join(edges)} (bounds={box})'
            checks.append({'check': 'foreground_boundary', 'frame': i, 'passed': valid,
                           'bounds': box, 'reason': reason})
            if box:
                areas.append((box[2] - box[0]) * (box[3] - box[1]))
                centers.append(((box[0]+box[2])/2/w, (box[1]+box[3])/2/h))
        except Exception as e:
            checks.append({'check': 'frame_decode', 'frame': i, 'passed': False, 'reason': str(e)})
    if centers:
        drift = max(max(c[k] for c in centers)-min(c[k] for c in centers) for k in (0, 1))
        passed = drift <= movement_limit
        checks.append({'check': 'normalized_foreground_center_drift', 'passed': passed,
                       'observed': round(drift, 4), 'limit': movement_limit,
                       'reason': None if passed else f'Center drift {round(drift, 4)} exceeded limit {movement_limit}'})
    if areas:
        ratio = (max(areas)/min(areas))**.5
        passed = ratio <= scale_ratio_limit
        checks.append({'check': 'foreground_scale', 'passed': passed,
                       'observed': round(ratio, 4), 'limit': scale_ratio_limit,
                       'reason': None if passed else f'Scale ratio {round(ratio, 4)} exceeded limit {scale_ratio_limit}'})
    checks.append({'check': 'camera_motion_identity_action_semantics', 'passed': None,
                   'method': 'human_review_required'})
    return checks


def quality_video(path, command, *, expected=(320,320,22)):
    """Host runner does full decode, not just a Comfy success acknowledgement."""
    try:
        raw=command(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
                     '-show_entries','stream=width,height,nb_read_frames','-of','json',str(path)],timeout=30)
        stream=json.loads(raw)['streams'][0]
        actual=(stream['width'],stream['height'],int(stream['nb_read_frames']))
        if actual!=tuple(expected):raise ValueError('Video dimensions/frame count outside registered profile')
        command(['ffmpeg','-v','error','-i',str(path),'-f','null','-'],timeout=30)
        return [{'check':'video_decode','passed':True,'observed':list(actual),'method':'ffprobe and full ffmpeg decode'}]
    except Exception as e:
        return [{'check':'video_decode','passed':False,'reason':str(e)}]


class AssetResults:
    def __init__(self, registry):
        self.reg = registry

    def begin(self, jid, model_key, label, payload):
        """Persist a complete immutable workload before submission, not after."""
        if not isinstance(label,str) or not 1 <= len(label) <= 80 or not all(c.isalnum() or c in '_-' for c in label):
            raise ValueError('Host stage label required')
        p = self.reg.root/'jobs'/jid/'result-inputs'/(label+'.json')
        if p.exists():
            if json.loads(p.read_bytes()) != payload: raise ValueError('Frozen workload changed')
        else:
            atomic(p, payload)
        def write(m):
            r = _result(m, jid)
            if label in r['stages']: raise ValueError('Stage already consumed; no automatic resubmission')
            r['stages'][label] = {'model_key': model_key, 'status': 'RUNNING',
                'payload': _files(self.reg, [p])[0], 'started_at': now()}
            r.update(execution_status='RUNNING', decision_status=(
                'REGENERATION_RUNNING' if m['jobs'][jid].get('regeneration') else 'NOT_REQUIRED'))
            self.reg.event(m, 'asset.execution_started', job_id=jid, label=label, model_key=model_key)
        self.reg.change(write)

    def finish_stage(self, jid, label, output):
        p = self.reg.root/'jobs'/jid/'result-inputs'/(label+'-output.json')
        atomic(p, output)
        def write(m):
            r = _result(m, jid); stage = r['stages'][label]
            if stage['status'] != 'RUNNING': raise ValueError('Stage not running')
            stage.update(status='SUCCESS', output=_files(self.reg, [p])[0], completed_at=now())
            # Resource release is verified separately; this is the actual model result.
            if stage['model_key'] in MODEL_KEYS: r['execution_status'] = 'SUCCESS'
        self.reg.change(write)

    def observe_histories(self, jid, evidence_directory):
        """Model completion remains distinct from adapter artifact validation."""
        directory=Path(evidence_directory).resolve()
        if not directory.is_relative_to(self.reg.root/'jobs'/jid):raise ValueError('History evidence scope')
        def write(m):
            r=_result(m,jid)
            for stage in r['stages'].values():
                if stage['model_key'] not in MODEL_KEYS or stage['status']!='RUNNING':continue
                verify_files(self.reg,[stage['payload']]);payload=json.loads((self.reg.root/stage['payload']['path']).read_bytes())
                expected=[(directory/('history-'+stage['model_key']+'.json'),payload['prompt'])] if stage['model_key']=='h3_ref2va_int8' else [
                    (directory/(item['asset_type']+'-history.json'),item['prompt']) for item in payload['images']]
                if not expected or not all(p.is_file() for p,g in expected):continue
                values=[json.loads(p.read_bytes()) for p,g in expected]
                if any(v.get('prompt',[None,None,None])[2]!=graph for v,(p,graph) in zip(values,expected)):
                    raise ValueError('Comfy history/workload evidence conflict')
                if all(v.get('status',{}).get('completed') is True and v['status'].get('status_str')=='success' for v in values):
                    stage.update(status='SUCCESS',execution_history=_files(self.reg,[p for p,g in expected]),
                                 verification='Exact workload-bound Comfy completion; artifact validation may have failed')
                    r['execution_status']='SUCCESS'
        self.reg.change(write)

    def quality(self, jid, checks, paths=()):
        records = _files(self.reg, paths)
        def write(m):
            r = _result(m, jid)
            failed=[c for c in checks if c.get('passed') is False]
            invalid=any(c['check'] in ('video_decode','frame_decode','file_exists') for c in failed)
            r.update(checks=copy.deepcopy(checks), files=records,
                     quality_status='INVALID_OUTPUT' if invalid else 'NEEDS_REVISION' if failed else 'QUALITY_PASSED',
                     decision_status='WAITING_USER_DECISION', updated_at=now())
            self.reg.event(m, 'asset.quality_checked', job_id=jid, quality_status=r['quality_status'])
        self.reg.change(write)

    def stopped(self, jid, error, *, unknown=False, paths=()):
        """Never rewrite the original Job or fabricate successful model history."""
        records = _files(self.reg, paths)
        def write(m):
            r = _result(m, jid)
            stages = list(r['stages'].values())
            generated = any(s['model_key'] in MODEL_KEYS and s['status'] == 'SUCCESS' for s in stages)
            for stage in stages:
                if stage['status']=='RUNNING':stage.update(status='OUTCOME_UNKNOWN' if unknown else 'FAILED',error=str(error))
            r.update(execution_status='OUTCOME_UNKNOWN' if unknown else 'SUCCESS' if generated else 'FAILED',
                     quality_status=r['quality_status'] if r['quality_status'] in ('INVALID_OUTPUT','NEEDS_REVISION') else 'NEEDS_REVISION' if generated else 'NOT_CHECKED',
                     decision_status='WAITING_USER_DECISION', error=str(error),
                     reconciliation_required=unknown, updated_at=now())
            if records: r['files'] = records
            self.reg.event(m, 'asset.waiting_user_decision', job_id=jid,
                           execution_status=r['execution_status'], error=str(error))
        self.reg.change(write)

    def published(self, jid, asset_id):
        def write(m):
            r = _result(m, jid)
            r.update(execution_status='SUCCESS', quality_status=r['quality_status'] if r['quality_status'] in ('NEEDS_REVISION','INVALID_OUTPUT') else 'QUALITY_PASSED',
                     decision_status='WAITING_USER_DECISION', asset_id=asset_id)
        self.reg.change(write)

    def reviewed(self, jid, decision):
        def write(m):
            r = _result(m, jid)
            r['decision_status'] = 'APPROVED' if decision == 'APPROVED' else (
                'WAITING_USER_DECISION' if decision == 'REVISION_REQUESTED' else 'REJECTED')
        self.reg.change(write)

    def revision_request(self, aid, *, expected_sha, feedback, request_id):
        """Keep a previously approved asset immutable; record feedback separately."""
        if not isinstance(feedback,str) or not 1 <= len(feedback.strip()) <= 4000:
            raise ValueError('Revision feedback required')
        if not isinstance(request_id,str) or not 1 <= len(request_id) <= 120:
            raise ValueError('Review request ID required')
        payload={'asset_id':aid,'expected_sha':expected_sha,'decision':'REVISION_REQUESTED','feedback':feedback}
        def write(m):
            if request_id in m['reviews']:
                if m['reviews'][request_id]['request']!=payload:raise ValueError('Review idempotency conflict')
                return m['reviews'][request_id]
            found=[a for vs in m['assets'].values() for a in vs if a['asset_id']==aid]
            if len(found)!=1:raise ValueError('Unknown approved asset')
            a=found[0];self.reg.verify_asset(a)
            if a['review_status']!='APPROVED' or digest(a['files'])!=expected_sha:
                raise ValueError('Approved version/SHA mismatch')
            receipt={'review_id':request_id,'request':payload,'at':now(),'actor':'local_browser_user',
                     'identity_assurance':'local prototype UI action; no authenticated account identity asserted',
                     'approved_asset_preserved':True,'prototype_only':True}
            m['reviews'][request_id]=receipt
            r=_result(m,a['job_id']);r.update(decision_status='WAITING_USER_DECISION',revision_feedback=feedback)
            self.reg.event(m,'asset.revision_feedback_recorded',asset_id=aid,review_id=request_id,
                           approved_asset_preserved=True,model_calls=0)
            return receipt
        return self.reg.change(write)

    def resource_ready(self, jid, ready):
        def write(m):
            r = _result(m, jid); r['resource_ready'] = bool(ready)
            self.reg.event(m, 'asset.resource_restoration', job_id=jid, verified=bool(ready))
        self.reg.change(write)

    def snapshot(self, jid):
        r = copy.deepcopy(self.reg.read().get('asset_results', {})[jid])
        r['result_sha256'] = result_sha(r)
        return r

    def reconcile_unknown(self, jid, *, evidence_files, outcome):
        """Host-only reconciliation; HTTP decision API cannot clear uncertainty."""
        if outcome not in ('SUCCESS', 'FAILED') or not evidence_files:
            raise ValueError('Explicit host reconciliation evidence required')
        records = _files(self.reg, evidence_files)
        def write(m):
            r = _result(m, jid)
            if not r['reconciliation_required']: raise ValueError('Result not unknown')
            r.update(execution_status=outcome, reconciliation_required=False,
                     reconciliation={'files': records, 'outcome': outcome, 'at': now(), 'actor': 'host_reconciler'})
            self.reg.event(m, 'asset.outcome_reconciled', job_id=jid, outcome=outcome)
        self.reg.change(write)

    def decide(self, jid, *, expected_sha, action, request_id, changes=None):
        if action not in ('same', 'adjust', 'defer', 'abandon', 'postprocess'):
            raise ValueError('Unknown user decision')
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 120 or not all(c.isalnum() or c in '_-' for c in request_id):
            raise ValueError('Decision request ID required')
        changes = changes or {}
        if not isinstance(changes, dict) or set(changes) - {'feedback','reference_asset_id'}:
            raise ValueError('Only presentation feedback and an approved reference are supported; parameters are frozen')
        if changes and action != 'adjust': raise ValueError('Changes require adjusted regeneration')
        if action == 'adjust' and (not isinstance(changes.get('feedback'), str) or not 1 <= len(changes['feedback'].strip()) <= 4000):
            raise ValueError('Presentation feedback required')
        request = {'job_id': jid, 'expected_sha': expected_sha, 'action': action, 'changes': changes}
        def write(m):
            receipts = m.setdefault('asset_decisions', {})
            if request_id in receipts:
                if receipts[request_id]['request'] != request: raise ValueError('Decision idempotency conflict')
                return receipts[request_id]
            r = _result(m, jid); old = m['jobs'][jid]
            if result_sha(r) != expected_sha: raise ValueError('Stale production result')
            if action!='defer' and (r['reconciliation_required'] or old['status'] == 'OUTCOME_UNKNOWN' and not r.get('reconciliation')):
                raise ValueError('OUTCOME_UNKNOWN_RECONCILIATION_REQUIRED')
            if old['status'] in ('QUEUED', 'RUNNING'): raise ValueError('Job is active')
            if r['decision_status'] not in ('WAITING_USER_DECISION', 'DEFERRED', 'REJECTED', 'APPROVED'):
                raise ValueError('Result already decided')
            verify_files(self.reg, r['files'])
            if action not in ('defer','abandon') and any(target(j) == target(old) and j['status'] in ACTIVE
                   and not (j['status']=='OUTCOME_UNKNOWN' and m.get('asset_results',{}).get(j['job_id'],{}).get('reconciliation'))
                   for j in m['jobs'].values()):
                raise ValueError('Asset has an active or unknown Job')
            if action == 'abandon':
                required = True
                if old.get('package_id'):
                    a = next(a for a in m['player_action_packages'][old['package_id']]['contract']['actions'] if a['action_id'] == old['action_id'])
                    required = a['required']
                if required: raise ValueError('Required asset cannot be abandoned')
            receipt = {'decision_id': request_id, 'request': request, 'at': now(),
                       'actor': 'local_browser_user', 'identity_assurance': 'local prototype UI action; no authenticated account identity asserted'}
            if m.get('fixture_only'):
                receipt.update(actor='offline_fixture_browser',identity_assurance='isolated automated UI fixture; no real user generation authorization')
            if action in ('defer', 'abandon'):
                r['decision_status'] = 'DEFERRED' if action == 'defer' else 'REJECTED'
            else:
                if not r.get('resource_ready'): raise ValueError('Resource restoration must be verified before another Job')
                stages = copy.deepcopy(r['stages'])
                if action == 'same' and not stages: raise ValueError('Frozen replay workload missing; use adjusted plan')
                if action == 'postprocess' and not any(f['path'].endswith('.mp4') for f in r['files']):
                    raise ValueError('Valid raw video required for CPU-only reprocessing')
                if action == 'postprocess' and r['execution_status']!='SUCCESS':
                    raise ValueError('Completed original model execution required for CPU reprocessing')
                if action == 'postprocess' and any(c.get('passed') is False and c.get('check') in (
                    'foreground_boundary','normalized_foreground_center_drift','foreground_scale','video_decode','frame_decode') for c in r['checks']):
                    raise ValueError('Raw media fails quality checks; CPU processing cannot restore cropped or missing source content')
                new_id = 'assetjob_' + uuid4().hex
                j = {k: copy.deepcopy(v) for k, v in old.items() if k in (
                    'slot', 'package_id', 'action_id', 'purpose', 'parent')}
                if changes.get('reference_asset_id'):
                    refs=[a for vs in m['assets'].values() for a in vs if a['asset_id']==changes['reference_asset_id']]
                    if len(refs)!=1 or refs[0]['slot']!=old['slot'] or refs[0]['review_status']!='APPROVED' or refs[0]['metadata'].get('binding_ready'):
                        raise ValueError('Approved same-design reference image required')
                    ref=refs[0];self.reg.verify_asset(ref)
                    review=[v for v in m['reviews'].values() if v['request']['asset_id']==ref['asset_id'] and v['request']['decision']=='APPROVED']
                    images=[f for f in ref['files'] if f['path'].endswith('character_sheet.png')]
                    if not images:images=[f for f in ref['files'] if f['path'].endswith('portrait.png')]
                    if len(review)!=1 or len(images)!=1:raise ValueError('Approved reference file/receipt ambiguous')
                    if old.get('purpose') not in ('player_action','video','video_revision','video_transport_recovery'):
                        raise ValueError('Reference conditioning unavailable for this image executor')
                    j['reference_override']={'asset_id':ref['asset_id'],'file':copy.deepcopy(images[0]),'review_id':review[0]['review_id']}
                    j['parent']=ref['asset_id']
                    if j.get('purpose')!='player_action':j['purpose']='video'
                if j.get('purpose') == 'video_transport_recovery': j['purpose'] = 'video'
                j.update(job_id=new_id, request_key='decision-'+request_id, status='QUEUED', stage='queued',
                         created_at=now(), prototype_only=True, automatic_retries=0,
                         production_version=1+sum(target(v)==target(old) for v in m['jobs'].values()),
                         feedback=changes.get('feedback'), source_job_id=jid,
                         regeneration={'mode': action, 'decision_id': request_id, 'source_result_sha256': expected_sha,
                                       'stages': stages, 'files': copy.deepcopy(r['files'])})
                m['jobs'][new_id] = j
                if action=='postprocess':
                    child=_result(m,new_id)
                    child.update(execution_status='SUCCESS',source_model_execution_job_id=jid,
                        stages={k:{**copy.deepcopy(v),'actual_model_call':False,'reused_from_job_id':jid} for k,v in stages.items()})
                r['decision_status'] = 'REGENERATION_REQUESTED'
                receipt['new_job_id'] = new_id
                self.reg.event(m, 'asset.regeneration_requested', job_id=new_id, source_job_id=jid, decision_id=request_id)
            receipts[request_id] = receipt
            self.reg.event(m, 'asset.user_decision', job_id=jid, action=action, decision_id=request_id)
            return receipt
        return self.reg.change(write)

    def replay(self, job, key, label, payload):
        """Exact replay skips Qwen; only output namespace/client ID changes."""
        regen = job.get('regeneration', {})
        if regen.get('mode') != 'same': return payload, None
        stage = regen['stages'].get(label)
        if not stage:
            # A prompt/tokenizer/load failure can precede construction of any
            # image/video request. There is no old artifact prompt to overwrite.
            if not any(s['model_key'] in MODEL_KEYS for s in regen['stages'].values()):return payload,None
            raise ValueError('Frozen replay stage missing')
        if stage['model_key'] != key: raise ValueError('Frozen replay model mismatch')
        verify_files(self.reg, [stage['payload']])
        frozen = json.loads((self.reg.root/stage['payload']['path']).read_bytes())
        if key == 'qwen_coder_16k':
            if stage['status']!='SUCCESS' or not stage.get('output'):return frozen,None
            verify_files(self.reg, [stage['output']])
            def reused(m):
                r = _result(m, job['job_id'])
                r['stages'][label] = {**copy.deepcopy(stage), 'actual_model_call': False,
                                      'reused_from_job_id': job['source_job_id']}
            self.reg.change(reused)
            return frozen, json.loads((self.reg.root/stage['output']['path']).read_bytes())
        def namespace(value):
            if isinstance(value, dict):
                result={k: ('prototype/'+job['job_id']+'/'+Path(v).name if k == 'filename_prefix' and isinstance(v, str)
                            else 'regeneration-'+job['job_id'] if k == 'client_id' else namespace(v)) for k,v in value.items()}
                if 'workflow_sha256' in result and 'prompt' in result:result['workflow_sha256']=digest(result['prompt'])
                return result
            if isinstance(value, list): return [namespace(v) for v in value]
            return value
        return namespace(frozen), None


def token_metadata(backend, reg, job):
    if hasattr(backend, 'token_receipt'): return backend.token_receipt.manifest()
    if job.get('regeneration', {}).get('mode') == 'same':
        p = reg.root/'jobs'/job['source_job_id']/'evidence/tokenizer.json'
        return {'reused_prompt_no_new_qwen_call': True, 'original_receipt':
                json.loads(p.read_bytes()) if p.exists() else None, 'source_job_id': job['source_job_id']}
    raise ValueError('Tokenizer receipt missing')


def retained_files(reg, jid):
    """Whitelisted evidence, never arbitrary host paths or model directories."""
    paths = []
    for base in (reg.root/'jobs'/jid, reg.root/'assets'):
        if not base.exists(): continue
        for p in base.rglob('*'):
            if p.is_file() and p.suffix.lower() in ('.png', '.mp4') and (base.name == jid or jid in p.parts):
                paths.append(p)
    return paths


def retain_partial_images(reg, jid, evidence_directory, generated_root):
    """Keep verified members of a failed multi-image batch without publishing."""
    dest=reg.root/'assets/partial'/jid;retained=[]
    for receipt in Path(evidence_directory).glob('*-output.json'):
        info=json.loads(receipt.read_bytes())
        if not isinstance(info,dict) or 'original_file_path' not in info:continue
        source=Path(info['original_file_path']).resolve()
        if not source.is_relative_to(Path(generated_root).resolve()) or jid not in source.parts:
            raise ValueError('Partial image path/workload namespace mismatch')
        if not source.is_file() or source.stat().st_size>16*1024**2 or sha(source)!=info['sha256']:
            raise ValueError('Partial image receipt SHA mismatch')
        dest.mkdir(parents=True,exist_ok=True);path=dest/(receipt.stem+'.png')
        if path.exists():
            if sha(path)!=info['sha256']:raise ValueError('Partial evidence collision')
        else:shutil.copy2(source,path)
        retained.append(path)
    return retained
