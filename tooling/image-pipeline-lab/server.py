"""Loopback image lab. Existing image worker, isolated data, explicit user queue."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
import time
from uuid import uuid4

KINDS = {'player_idle': ('playerRun', 'player', 'pose.png'),
         'portrait': ('playerRun', 'player', 'portrait.png'),
         'character_sheet': ('playerRun', 'player', 'character_sheet.png'),
         'enemy': ('enemyBasic', 'enemy', 'portrait.png'),
         'background': ('background', 'background', None)}


def execute_resident_image(reg,job,phase,runner):
    ok=runner(reg,phase,job['job_id'],resident_pair=True)
    proof=reg.root/'jobs'/job['job_id']/'result.json'
    ready=proof.exists() and json.loads(proof.read_bytes()).get('residency_ready') is True
    return ok,ready


def image_prompt_preview(root, ticket):
    """Read the worker's frozen effective request; never synthesize a prompt."""
    tid, jid = ticket.get('trial_id'), ticket.get('job_id')
    if not isinstance(tid, str) or not re.fullmatch(r'trial_[0-9a-f]{32}', tid):
        return None
    if not isinstance(jid, str) or not re.fullmatch(r'assetjob_[0-9a-f]{32}', jid):
        return None
    base = Path(root).resolve()
    p = base/tid/'data/prompts'/(jid+'-effective-images.json')
    if not p.exists():
        return None
    if not p.resolve().is_relative_to(base) or p.stat().st_size > 1024*1024:
        return {'error': 'Invalid prompt evidence path or size'}
    try:
        raw = p.read_bytes()
        payload = json.loads(raw)
        images = payload['images']
        if not isinstance(images, list) or not 1 <= len(images) <= 2:
            raise ValueError('Invalid image list')
        items = []
        for im in images:
            if (not isinstance(im['positive_prompt'], str) or not isinstance(im['negative_prompt'], str)
                    or type(im['negative_prompt_effective']) is not bool):
                raise ValueError('Invalid prompt fields')
            items.append({k: im[k] for k in ('asset_type', 'positive_prompt', 'negative_prompt',
                                            'negative_prompt_effective', 'seed', 'size')})
        return {'source': 'worker_frozen_effective_images',
                'sha256': hashlib.sha256(raw).hexdigest(), 'images': items}
    except (ValueError, KeyError, TypeError):
        return {'error': 'Prompt evidence is incomplete; no prompt substituted'}


class Lab:
    def __init__(self, source, root, registry, atomic, execute=None, actions=None):
        self.source, self.root = Path(source).resolve(), Path(root).resolve()
        self.registry, self.atomic, self.execute = registry, atomic, execute
        self.lock = threading.Lock()
        self.actions = actions
        self.batches = None
        self.agent_animations = None
        self.root.mkdir(parents=True, exist_ok=True)
        self.halted = (self.root/'HALTED.json').exists()
        # A process crash never replays an ambiguous generation.
        for p in list(self.root.glob('trial_*/ticket.json'))+list(self.root.glob('discussion_*/ticket.json')):
            t = json.loads(p.read_bytes())
            if t['status'] == 'RUNNING':
                t.update(status='OUTCOME_UNKNOWN', error='Interrupted worker; manual reconciliation required')
                self.atomic(p, t)
                self.halt(t['error'])

    def halt(self, reason):
        self.halted = True
        self.atomic(self.root/'HALTED.json', {'reason': reason})

    def submit(self, data, *, workspace_flow=None):
        if type(data) is not dict or set(data) != {'kind', 'requirements', 'request_id'}:
            raise ValueError('Expected kind, requirements, request_id')
        kind, text, rid = data['kind'], data['requirements'], data['request_id']
        if workspace_flow is not None and not re.fullmatch(r'flow_[0-9a-f]{32}', workspace_flow):
            raise ValueError('Invalid workspace flow')
        if kind not in KINDS or type(text) is not str or not text.strip() or len(text) > 4000:
            raise ValueError('Choose a supported image and enter 1–4000 characters')
        if kind == 'portrait':
            raise ValueError('单独立绘生成已停用，请使用角色设定图；历史立绘保留归档')
        if type(rid) is not str or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', rid):
            raise ValueError('Invalid request_id')
        from app.prototype.prompt_normalization import normalize_visual
        adapted=normalize_visual(text,kind)
        original_text=text; text=adapted['normalized']
        with self.lock:
            if (self.root/'PAUSED.json').exists():
                raise ValueError('Generation paused by user; no task submitted')
            tickets = self.tickets()
            for t in tickets:
                if t['request_id'] == rid:
                    if (t['kind'], t.get('original_requirements',t['requirements']), t.get('workspace_flow_id')) != (kind, original_text, workspace_flow):
                        raise ValueError('Idempotency conflict')
                    return t
            if self.halted:
                raise ValueError('Queue halted; inspect recovery evidence before continuing')
            if sum(t['status'] in ('QUEUED', 'RUNNING', 'OUTCOME_UNKNOWN') for t in tickets+(self.actions.tickets() if self.actions else [])+(self.batches.tickets() if self.batches else [])+(self.agent_animations.tickets() if self.agent_animations else [])) >= 20:
                raise ValueError('Queue limit 20; wait for pending work')
            tid = 'trial_' + uuid4().hex
            from app.prototype.media import GAME_SPRITE_SCALE
            ticket = {**data, 'requirements':text,'original_requirements':original_text,'normalization':adapted, 'trial_id': tid, 'status': 'QUEUED', 'created_at': time.time(),
                      'sprite_resolution_scale':GAME_SPRITE_SCALE,
                      'automatic_retries': 0, 'test_only': True, 'images': [],
                      'design_mode': 'independent_user_design_v1'}
            if workspace_flow is not None:ticket['workspace_flow_id'] = workspace_flow
            self.atomic(self.root/tid/'ticket.json', ticket)
            return ticket

    def prompt_preview(self, ticket):
        return image_prompt_preview(self.root, ticket)

    def tickets(self):
        tickets=[json.loads(p.read_bytes()) for p in self.root.glob('trial_*/ticket.json')]
        for t in tickets:
            path=self.root/t['trial_id']/'data/manifests/prototype.json'
            if t.get('job_id') and path.exists():
                job=json.loads(path.read_bytes()).get('jobs',{}).get(t['job_id'],{})
                t['pipeline_stage']=job.get('stage')
            preview=image_prompt_preview(self.root,t)
            if preview is not None:
                t['prompt_preview']=preview
        return sorted(tickets,key=lambda t:t['created_at'])

    def prepare(self, ticket):
        from app.prototype.image_lab_contract import make_contract
        contract = make_contract(ticket)
        src = self.registry(self.source)
        original = src.read()
        dest = self.root/ticket['trial_id']/'data'
        m = copy.deepcopy(original)
        # A fresh internal workspace carries template inputs, never another user's approval.
        for name in m['protected_files']:
            p=(self.source/name).resolve()
            if not p.is_relative_to(self.source):raise ValueError('Unsafe source file')
            out=dest/name;out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,out)
        m.update(jobs={},events=[],assets={},reviews={},asset_results={},asset_status={k:'NOT_STARTED' for k in m['asset_status']},
                 image_lab={'test_only':True,'source_manifest_sha256':hashlib.sha256(src.path.read_bytes()).hexdigest(),
                            'sprite_resolution_scale':ticket.get('sprite_resolution_scale',1),
                            'design_contract_sha256':hashlib.sha256(json.dumps(contract,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()})
        self.atomic(dest/'lab_design_contract.json', contract)
        for k in ('player_action_packages', 'pending_player_package_id', 'active_player_package_id', 'active_runtime'):
            m.pop(k, None)
        self.atomic(dest/'manifests/prototype.json', m)
        reg = self.registry(dest)
        slot, phase, _ = KINDS[ticket['kind']]
        job = reg.new_job(slot, ticket['request_id'], feedback=ticket['requirements'])
        return reg, job, phase

    def discussion_tickets(self):
        return [json.loads(p.read_bytes()) for p in self.root.glob('discussion_*/ticket.json')]

    def tick(self):
        if getattr(self, 'workspace_flows', None):
            self.workspace_flows.tick()
        with self.lock:
            if self.halted or (self.root/'PAUSED.json').exists():
                return
            live = self.registry(self.source).read()
            if any(j['status'] in ('RUNNING', 'QUEUED', 'OUTCOME_UNKNOWN') for j in live['jobs'].values()):
                return
            action_tickets=self.actions.tickets() if self.actions else []
            batch_tickets=self.batches.tickets()+self.batches.previews() if self.batches else []
            from app.prototype.workspace_flows import may_execute
            pending = sorted([t for t in self.tickets()+self.discussion_tickets()+action_tickets+batch_tickets+(self.agent_animations.tickets() if self.agent_animations else []) if t['status'] == 'QUEUED'
                              and may_execute(self.root,t.get('workspace_flow_id'))],key=lambda t:t['created_at'])
            if not pending:
                return
            t = pending[0]
            if t.get('discussion_id'):path=self.root/t['discussion_id']/'ticket.json'
            elif t.get('agent_animation_id'):path=self.root/t['agent_animation_id']/'ticket.json'
            elif t.get('preview_id'):path=self.root/t['batch_id']/'previews'/t['preview_id']/'ticket.json'
            elif t.get('batch_id'):path=self.root/t['batch_id']/'ticket.json'
            else:path = self.root/t.get('action_trial_id',t.get('trial_id'))/'ticket.json'
            t.update(status='RUNNING', started_at=time.time())
            self.atomic(path, t)
            self.active_ticket=t
        try:
            self.execute_ticket(t,path)
        finally:
            self.active_ticket=None

    def execute_ticket(self,t,path):
        try:
            if t.get('discussion_id'):
                from workspace_discussion_worker import run as run_discussion
                run_discussion(self,t);return
            if t.get('agent_animation_id'):
                self.agent_animations.execute(t);return
            if t.get('preview_id'):
                self.batches.execute_preview(t);return
            if t.get('batch_id'):
                self.batches.execute(t);self.atomic(path,t);return
            if t.get('action_trial_id'):
                self.actions.execute(t)
                t['finished_at']=time.time();self.atomic(path,t)
                return
            reg, job, phase = self.prepare(t)
            t['job_id'] = job['job_id']
            self.atomic(path, t)
            ok, restored = self.execute(reg, job, phase)
            m = reg.read()
            j = m['jobs'][job['job_id']]
            # Expose all real outputs; never substitute an earlier successful image.
            assets = [a for vs in m['assets'].values() for a in vs if a['job_id'] == job['job_id']]
            t['images'] = [f for a in assets for f in a['files'] if f['path'].endswith('.png')]
            t.update(status='COMPLETED' if ok else j['status'], services_restored=restored,
                     error=j.get('error'), finished_at=time.time())
            if not restored:t.update(status='RESOURCE_RECOVERY_FAILED',error=t.get('error') or 'Model retention/release verification failed')
            if not restored or j['status'] == 'OUTCOME_UNKNOWN':
                self.halt('Service restore failed or outcome unknown: ' + t['trial_id'])
        except Exception as e:
            t.update(status='OUTCOME_UNKNOWN', error=type(e).__name__ + ': ' + str(e))
            self.halt(t['error'])
        self.atomic(path, t)


def make_app(lab):
    from fastapi import FastAPI, Request
    from fastapi.responses import FileResponse, JSONResponse
    app = FastAPI(docs_url=None, redoc_url=None)
    from app.prototype.workspace_flows import WorkspaceFlows
    if not getattr(lab,'workspace_flows',None):lab.workspace_flows=WorkspaceFlows(lab)

    @app.get('/api/workspace/flows/current')
    def workspace_current():
        try:return lab.workspace_flows.payload()
        except (ValueError,KeyError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.post('/api/workspace/flows')
    async def workspace_start(request:Request):
        try:
            raw=await request.body()
            if len(raw)>20000:raise ValueError('Request too large')
            return lab.workspace_flows.start(json.loads(raw))
        except (ValueError,KeyError,TypeError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.post('/api/workspace/flows/{fid}')
    async def workspace_change(fid:str,request:Request):
        try:
            raw=await request.body()
            if len(raw)>20000:raise ValueError('Request too large')
            return lab.workspace_flows.mutate(fid,json.loads(raw))
        except (ValueError,KeyError,TypeError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.middleware('http')
    async def local(request: Request, call_next):
        host = request.headers.get('host', '')
        if host.split(':')[0] not in ('127.0.0.1', 'localhost', 'testserver'):
            return JSONResponse({'error': 'Loopback only'}, status_code=403)
        if request.method != 'GET':
            if request.headers.get('x-image-lab') != '1' or request.headers.get('origin', 'http://'+host) != 'http://'+host:
                return JSONResponse({'error': 'Same-origin lab request required'}, status_code=403)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/')
    def index():
        return FileResponse(Path(__file__).with_name('index.html'))

    @app.get('/api/workspace-activity')
    def workspace_activity():
        from app.prototype.workspace_activity import snapshot
        return snapshot(lab.root)

    @app.get('/api/agent-animations')
    def agent_animations():
        try:return lab.agent_animations.status()
        except (ValueError,KeyError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.post('/api/agent-animations')
    async def submit_agent_animation(request:Request):
        try:
            raw=await request.body()
            if len(raw)>4096:raise ValueError('Request too large')
            return lab.agent_animations.submit(json.loads(raw))
        except (ValueError,KeyError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.post('/api/agent-animations/{aid}/{role}/review')
    async def review_agent_animation(aid:str,role:str,request:Request):
        try:
            raw=await request.body()
            if len(raw)>4096:raise ValueError('Request too large')
            return lab.agent_animations.review(aid,role,json.loads(raw))
        except (ValueError,KeyError,OSError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.get('/agent-animation-media/{aid}/{name:path}')
    def agent_animation_media(aid:str,name:str):
        try:return FileResponse(lab.agent_animations.file(aid,name))
        except (ValueError,KeyError,OSError) as e:return JSONResponse({'error':str(e)},status_code=404)

    @app.get('/actions.js')
    def actions_js():
        return FileResponse(Path(__file__).with_name('actions.js'),media_type='application/javascript')

    @app.get('/batches.js')
    def batches_js():return FileResponse(Path(__file__).with_name('batches.js'),media_type='application/javascript')

    @app.get('/api/batch-selection')
    def batch_selection():return lab.batches.choices() if lab.batches else {'available':False,'reason':'Batch executor unavailable'}

    @app.get('/api/batches')
    def batches():
        from app.prototype.registry import digest
        return {'batches':[{**t,'batch_sha256':digest(t)} for t in lab.batches.tickets()] if lab.batches else [],
                'previews':lab.batches.previews() if lab.batches else []}

    @app.post('/api/batches')
    async def batch_create(request:Request):
        raw=await request.body()
        if len(raw)>20000:return JSONResponse({'error':'Request too large'},status_code=413)
        try:
            if lab.batches is None:raise ValueError('Batch executor unavailable')
            return lab.batches.submit(json.loads(raw))
        except (ValueError,KeyError,TypeError,FileNotFoundError) as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.post('/api/batches/{bid}/assemble')
    async def batch_assemble(bid:str,request:Request):
        raw=await request.body()
        if len(raw)>20000:return JSONResponse({'error':'Request too large'},status_code=413)
        try:
            if lab.batches is None:raise ValueError('Batch executor unavailable')
            return lab.batches.request_preview(bid,json.loads(raw))
        except (ValueError,KeyError,TypeError,FileNotFoundError) as e:return JSONResponse({'error':str(e)},status_code=409)

    def _read_leaderboard():
        p=lab.root/'lab_leaderboard.json'
        if not p.exists():return []
        try:return json.loads(p.read_bytes())
        except (ValueError,OSError):return []

    @app.get('/api/lab-leaderboard')
    def get_leaderboard():
        with lab.lock:rows=_read_leaderboard()
        return {'entries':rows[:20]}

    @app.post('/api/lab-leaderboard')
    async def post_leaderboard(request:Request):
        raw=await request.body()
        if len(raw)>4096:return JSONResponse({'error':'Request too large'},status_code=413)
        try:
            data=json.loads(raw)
            score=int(data['score']);kills=int(data['kills']);wave=int(data.get('wave',1))
            if score<0 or kills<0 or wave<1:raise ValueError('Invalid score values')
            name=str(data.get('player_name') or '探险者').strip()[:24] or '探险者'
            entry={'id':uuid4().hex[:12],'player_name':name,'score':score,'kills':kills,'wave':wave,'at':time.time()}
            with lab.lock:
                rows=_read_leaderboard()+[entry]
                rows.sort(key=lambda r:(-int(r['score']),-int(r['kills']),float(r.get('at',0))))
                rank=next(i+1 for i,r in enumerate(rows) if r['id']==entry['id'])
                rows=rows[:50]
                lab.atomic(lab.root/'lab_leaderboard.json',rows)
            return {'current':{**entry,'rank':rank},'entries':rows[:20]}
        except (ValueError,KeyError,TypeError) as e:return JSONResponse({'error':str(e)},status_code=400)

    @app.get('/batch-media/{bid}/{name:path}')
    def batch_media(bid:str,name:str):
        from app.prototype.image_lab_actions import safe_file
        try:
            t=lab.batches.read(bid);records=[s['file'] for s in t['selection'].values()]
            records += [f for child in t['children'].values() for f in child['files']]
            f=next(f for f in records if f['path']==name)
            return FileResponse(safe_file(lab.batches.root(bid)/'data',f))
        except (ValueError,AttributeError,KeyError,StopIteration,FileNotFoundError):return JSONResponse({'error':'Unregistered batch file'},status_code=404)

    def preview_ticket(bid,pid):
        if not re.fullmatch('preview_[0-9a-f]{32}',pid):raise ValueError('Invalid preview ID')
        root=lab.batches.root(bid)/'previews'/pid;t=json.loads((root/'ticket.json').read_bytes())
        if t['status']!='COMPLETED' or t.get('activated') is not True:raise ValueError('No verified playable preview')
        return root,t

    @app.get('/lab-build/{bid}/{pid}')
    def preview_download(bid:str,pid:str):
        try:
            root,t=preview_ticket(bid,pid);p=root/'game.zip'
            if hashlib.sha256(p.read_bytes()).hexdigest()!=t['download_sha256']:raise ValueError('Build changed')
            return FileResponse(p,filename=pid+'.zip')
        except (ValueError,KeyError,AttributeError,FileNotFoundError):return JSONResponse({'error':'No verified build'},status_code=404)

    @app.get('/lab-play/{bid}/{pid}/')
    def preview_index(bid:str,pid:str):return preview_file(bid,pid,'index.html')

    @app.get('/assets/generated/lab/{bid}/{pid}/{name:path}')
    def preview_asset(bid:str,pid:str,name:str):
        return preview_file(bid,pid,'assets/generated/lab/'+bid+'/'+pid+'/'+name)

    @app.get('/lab-play/{bid}/{pid}/{name:path}')
    def preview_file(bid:str,pid:str,name:str):
        try:
            root,t=preview_ticket(bid,pid);p=(root/'dist'/name).resolve()
            if not p.is_relative_to((root/'dist').resolve()) or name not in t['files']:raise ValueError('Unregistered playable file')
            if hashlib.sha256(p.read_bytes()).hexdigest()!=t['files'][name]['sha256']:raise ValueError('Playable bytes changed')
            return FileResponse(p)
        except (ValueError,KeyError,AttributeError,FileNotFoundError):return JSONResponse({'error':'No verified playable file'},status_code=404)

    @app.get('/api/trials')
    def trials():
        return {'halted': lab.halted, 'paused': (lab.root/'PAUSED.json').exists(), 'trials': lab.tickets()}

    @app.post('/api/trials')
    async def create(request: Request):
        raw = await request.body()
        if len(raw) > 20000:
            return JSONResponse({'error': 'Request too large'}, status_code=413)
        try:
            return lab.submit(json.loads(raw))
        except (ValueError, TypeError) as e:
            return JSONResponse({'error': str(e)}, status_code=409)

    @app.get('/api/actions')
    def actions():
        return {'actions':lab.actions.tickets() if lab.actions else []}

    @app.get('/api/trials/{tid}/action-options')
    def action_options(tid:str):
        if lab.actions is None:return JSONResponse({'error':'Action executor unavailable'},status_code=409)
        return {'options':lab.actions.options(tid)}

    @app.post('/api/trials/{tid}/actions')
    async def action_create(tid:str,request:Request):
        raw=await request.body()
        if len(raw)>20000:return JSONResponse({'error':'Request too large'},status_code=413)
        try:
            if lab.actions is None:raise ValueError('Action executor unavailable')
            return lab.actions.submit(tid,json.loads(raw))
        except (ValueError,TypeError,KeyError,FileNotFoundError) as e:
            return JSONResponse({'error':str(e)},status_code=409)

    @app.get('/action-media/{action_id}/{name:path}')
    def action_media(action_id:str,name:str):
        if not re.fullmatch(r'action_[0-9a-f]{32}',action_id):return JSONResponse({'error':'Unknown action'},status_code=404)
        p=lab.root/action_id/'ticket.json'
        if not p.exists():return JSONResponse({'error':'Unknown action'},status_code=404)
        t=json.loads(p.read_bytes());records=t.get('files',[])+[t['reference']]
        f=next((f for f in records if f['path']==name),None)
        if f is None:return JSONResponse({'error':'Unregistered file'},status_code=404)
        from app.prototype.image_lab_actions import safe_file
        try:return FileResponse(safe_file(lab.root/t['source_trial_id']/'data',f))
        except ValueError as e:return JSONResponse({'error':str(e)},status_code=409)

    @app.get('/reference-media/{tid}/{aid}/{name:path}')
    def reference_media(tid:str,aid:str,name:str):
        if lab.actions is None:return JSONResponse({'error':'Unavailable'},status_code=404)
        from app.prototype.image_lab_actions import safe_file
        try:
            reg=lab.actions.registry(tid)
            asset=next(a for vs in reg.read()['assets'].values() for a in vs if a['asset_id']==aid)
            f=next(f for f in asset['files'] if f['path']==name)
            return FileResponse(safe_file(reg.root,f))
        except (ValueError,KeyError,StopIteration,FileNotFoundError):return JSONResponse({'error':'Reference unavailable'},status_code=404)

    @app.get('/media/{tid}/{name:path}')
    def media(tid: str, name: str):
        if not re.fullmatch('trial_[0-9a-f]{32}', tid):
            return JSONResponse({'error': 'Unknown trial'}, status_code=404)
        path = lab.root/tid/'ticket.json'
        if not path.exists():
            return JSONResponse({'error': 'Unknown trial'}, status_code=404)
        t = json.loads(path.read_bytes())
        record = next((f for f in t['images'] if f['path'] == name), None)
        base = (lab.root/tid/'data').resolve()
        p = (base/name).resolve()
        if not record or not p.is_relative_to(base) or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != record['sha256']:
            return JSONResponse({'error': 'Unregistered or changed output'}, status_code=409)
        return FileResponse(p)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--runtime', required=True)
    parser.add_argument('--source', required=True)
    parser.add_argument('--data', required=True)
    parser.add_argument('--port', type=int, default=18073)
    args = parser.parse_args()
    import sys
    runtime = Path(args.runtime).resolve()
    sys.path[:0] = [str(runtime/'backend'), str(runtime/'tooling/prototype')]
    from app.prototype.registry import PrototypeRegistry, atomic
    from worker import run
    from resident_pair import ResidentPair,ResidentQAdapter
    from app.prototype import image_lab_contract
    import fcntl
    Path(args.data).mkdir(parents=True, exist_ok=True)
    guard = open(Path(args.data)/'runner.lock', 'a')
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def execute(reg, job, phase):
        # Actual model exclusivity remains enforced by the existing ModelManager.
        # A competing controller causes fail-closed acquisition, never a lease reset.
        return execute_resident_image(reg,job,phase,run)

    PrototypeRegistry(args.source).create(runtime/'configs/seed', runtime/'templates/side_scroller_shooter/workspace-current')
    lab = Lab(args.source, args.data, PrototypeRegistry, atomic, execute)
    lab.workspace_asset_contract_version=2
    from app.prototype.image_lab_actions import LabActions,validate_action_binding
    from app.prototype.player_actions_v1 import ActionPackages
    from restore import run as restore_qwen
    from player_actions_v1.worker import run_action
    from video import run_video
    lab.actions = LabActions(lab)
    from app.prototype.image_lab_batches import LabBatches
    from batch_worker import run_batch,BatchBackend,BatchH3Adapter
    from lab_preview import build_preview
    lab.batches = LabBatches(lab)
    from app.prototype.ui_agents import AgentAnimations
    from agent_animation_worker import run as run_agent_animation
    lab.agent_animations = AgentAnimations(lab)
    from app.prototype.workspace_flows import WorkspaceFlows
    lab.workspace_flows=WorkspaceFlows(lab)
    from reset_resource_guard import recovered_reset_guard
    lab.reset_resource_guard=lambda flow:recovered_reset_guard(lab,flow)
    import inspect
    import types
    def loaded_identity(fn):
        fn=inspect.unwrap(fn)
        path=Path(inspect.getsourcefile(fn)).resolve()
        def find(code):
            if code.co_qualname==fn.__code__.co_qualname:return code
            for value in code.co_consts:
                if isinstance(value,types.CodeType):
                    got=find(value)
                    if got is not None:return got
        expected=find(compile(path.read_bytes(),str(path),'exec'))
        if expected!=fn.__code__:raise RuntimeError('Loaded pipeline differs from disk')
        return {'source':str(path),'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                'function':fn.__qualname__,'loaded_equals_disk':True}
    from workspace_discussion_worker import run as run_discussion
    from app.prototype.workspace_discussion import run_turns
    from app.prototype.workspace_activity import snapshot,observed_inference
    from app.prototype.workspace_asset_review import mutate_item,finish_adjustment
    from app.prototype.prompt_normalization import normalize_brief,normalize_visual
    from app.prototype.gameplay_progress import instrument_script,read_progress
    from app.services.model_registry import FLOOR
    atomic(Path(args.data)/'STARTUP.json', {
        'pid': os.getpid(), 'cwd': os.getcwd(), 'argv': sys.argv,
        'source': str(lab.source), 'data': str(lab.root),
        'image_worker': inspect.getsourcefile(run),
        'residency_policy': 'qwen_prompt_then_zimage_exclusive_then_qwen_restore',
        'memory_floor_bytes':FLOOR,
        'design_mode': 'independent_user_design_v1',
        'player_image_output': 'character_sheet_only',
        'action_pipeline':'image_lab_h3_actions_v1',
        'batch_pipeline':'versioned_four_video_static_idle_v2_legacy_v1_readable',
        'loaded_pipeline':[loaded_identity(instrument_script),loaded_identity(read_progress),loaded_identity(image_lab_contract.compose_static_idle),loaded_identity(WorkspaceFlows.tasks),loaded_identity(normalize_brief),loaded_identity(normalize_visual),loaded_identity(mutate_item),loaded_identity(finish_adjustment),loaded_identity(run_discussion),loaded_identity(run_turns),loaded_identity(WorkspaceFlows.tick),loaded_identity(WorkspaceFlows.mutate),loaded_identity(snapshot),loaded_identity(observed_inference),loaded_identity(run_agent_animation),loaded_identity(AgentAnimations.submit),loaded_identity(run),loaded_identity(ResidentPair.submit),
                           loaded_identity(ResidentPair.release_for_h3),loaded_identity(ResidentQAdapter.submit),
                           loaded_identity(Lab.prepare),loaded_identity(image_prompt_preview),loaded_identity(image_lab_contract.make_contract),
                           loaded_identity(image_lab_contract.load_contract),loaded_identity(image_lab_contract.character_input),
                           loaded_identity(image_lab_contract.background_messages),loaded_identity(image_lab_contract.compose_background),
                           loaded_identity(LabActions.submit),loaded_identity(LabActions.execute),loaded_identity(LabActions.register_middle),
                           loaded_identity(validate_action_binding),loaded_identity(ActionPackages.create_lab_action),
                           loaded_identity(restore_qwen),loaded_identity(run_action),loaded_identity(run_video),
                           loaded_identity(run_batch),loaded_identity(BatchBackend.infer),loaded_identity(BatchH3Adapter.submit),
                           loaded_identity(LabBatches.submit),loaded_identity(build_preview)],
        'files': {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (Path(__file__), Path(__file__).with_name('index.html'), Path(inspect.getsourcefile(run)))},
        'automatic_retries': 0, 'generate_on_startup': False,
    })
    def loop():
        while True:
            try:
                lab.tick()
            except Exception as e:
                lab.halt(type(e).__name__ + ': ' + str(e))
            time.sleep(2)
    threading.Thread(target=loop, daemon=True).start()
    # Reconcile durable display/continuations while the serial Worker is inside a
    # long inference/build call. It enqueues only; never executes model transport.
    def flow_loop():
        while True:
            try:lab.workspace_flows.tick()
            except Exception as e:
                # Fail closed for this flow; never stop unrelated lab tasks.
                atomic(lab.workspace_flows.root/'ERROR.json',{'error':type(e).__name__+': '+str(e)})
            time.sleep(1)
    threading.Thread(target=flow_loop, daemon=True).start()
    import uvicorn
    uvicorn.run(make_app(lab), host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
