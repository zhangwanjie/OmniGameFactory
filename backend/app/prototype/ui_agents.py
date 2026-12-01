"""UI-only H3 tickets on the existing Lab FIFO. No game design or asset binding."""
import copy
import json
from pathlib import Path
import re
import shutil
import time
from uuid import uuid4
from .registry import atomic, digest, sha, now

ROLES = ('tester', 'planner', 'artist', 'architect')
NAMES = {'tester': '测试工程师', 'planner': '游戏策划', 'artist': '美术', 'architect': '技术架构师'}
ACTIVE = ('QUEUED', 'RUNNING', 'OUTCOME_UNKNOWN', 'RESOURCE_RECOVERY_FAILED')


class AgentAnimations:
    def __init__(self, lab):
        self.lab = lab
        for p in lab.root.glob('agentanim_*/ticket.json'):
            ticket = json.loads(p.read_bytes())
            if ticket['status'] == 'RUNNING' or (ticket['status']=='COMPLETED' and not ticket.get('services_restored')):
                incomplete_cleanup=ticket['status']=='COMPLETED'
                ticket.update(status='RESOURCE_RECOVERY_FAILED' if incomplete_cleanup else 'OUTCOME_UNKNOWN',
                    error='Interrupted UI animation cleanup; manual recovery required' if incomplete_cleanup else 'Interrupted UI animation operation; no automatic replay')
                atomic(p, ticket)
                lab.halt(ticket['error'])

    def root(self, aid):
        if not isinstance(aid, str) or not re.fullmatch(r'agentanim_[0-9a-f]{32}', aid):
            raise ValueError('Invalid Agent animation batch')
        return self.lab.root/aid

    def read(self, aid):
        return json.loads((self.root(aid)/'ticket.json').read_bytes())

    def tickets(self):
        return sorted([json.loads(p.read_bytes()) for p in self.lab.root.glob('agentanim_*/ticket.json')], key=lambda t:t['created_at'])

    def record(self, root, p):
        p = p.resolve()
        if not p.is_relative_to(root.resolve()) or not p.is_file():
            raise ValueError('Unregistered UI animation artifact')
        return {'path': p.relative_to(root).as_posix(), 'sha256': sha(p), 'bytes': p.stat().st_size}

    def file(self, aid, name):
        t = self.read(aid)
        records = [f for c in t['children'].values() for f in c.get('files', [])]
        records += [c['source'] for c in t['children'].values()]
        matches = [f for f in records if f['path'] == name]
        if len(matches) != 1:
            raise ValueError('Unknown Agent animation artifact')
        root = self.root(aid).resolve(); p = (root/name).resolve()
        if not p.is_relative_to(root) or sha(p) != matches[0]['sha256']:
            raise ValueError('Agent animation artifact changed')
        return p

    @staticmethod
    def asset_sha(child):
        return digest({'source': child['source'], 'files': child['files'], 'prompt': child['prompt'],
                       'agent_id': child['agent_id'], 'animation': child.get('animation')})

    def pilot(self):
        return next(((t, t['children']['tester']) for t in self.tickets() if 'tester' in t['children']), None)

    def status(self):
        batches = self.tickets(); approved = {}
        for t in batches:
            for key,c in t['children'].items():
                if c.get('review', {}).get('decision') == 'APPROVED':
                    receipt = self.root(t['agent_animation_id'])/c['review']['receipt_path']
                    if sha(receipt) != c['review']['receipt_sha256'] or c['asset_sha256'] != self.asset_sha(c):
                        raise ValueError('Agent animation review binding changed')
                    for f in c['files']:
                        self.file(t['agent_animation_id'], f['path'])
                    approved[key] = {'batch_id':t['agent_animation_id'], 'asset_sha256':c['asset_sha256'],
                                     'sheet':next(f for f in c['files'] if f['path'].endswith('/sheet.png')),
                                     'animation':c['animation']}
        # Explicit UI preview installation is distinct from an art-quality approval.
        # A failed batch may contribute a completed child after verified service recovery.
        # Failed children are never installed; the failed parent retains its status.
        display=copy.deepcopy(approved)
        for t in batches:
            installation=t.get('display_installation')
            if not installation:continue
            if t['status'] not in ('COMPLETED','FAILED') or not t.get('services_restored'):raise ValueError('UI preview installation is not complete')
            receipt=self.root(t['agent_animation_id'])/'DISPLAY_INSTALLATION.json'
            if sha(receipt)!=installation['sha256']:raise ValueError('UI preview installation receipt changed')
            installed=json.loads(receipt.read_bytes())
            if installed['mode']!='USER_REQUESTED_PREVIEW' or installed['batch_id']!=t['agent_animation_id'] or not installed['assets'] or not set(installed['assets'])<=set(t['children']):raise ValueError('Invalid UI preview installation binding')
            for key in installed['assets']:
                c=t['children'][key]
                bound=installed['assets'][key]
                if c['status']!='COMPLETED' or c['asset_sha256']!=self.asset_sha(c) or bound!={'asset_sha256':c['asset_sha256'],'source_sha256':c['source']['sha256']}:raise ValueError('UI preview asset binding changed')
                if c.get('review',{}).get('decision')=='REJECTED':
                    display.pop(key,None);continue
                for f in c['files']:self.file(t['agent_animation_id'],f['path'])
                display[key]={'batch_id':t['agent_animation_id'],'asset_sha256':c['asset_sha256'],
                    'sheet':next(f for f in c['files'] if f['path'].endswith('/sheet.png')),'animation':c['animation'],
                    'display_mode':'APPROVED' if c.get('review',{}).get('decision')=='APPROVED' else 'USER_REQUESTED_PREVIEW'}
        p=self.pilot()
        can_remaining=bool(p and p[0].get('services_restored') and p[1].get('review',{}).get('decision')=='APPROVED'
                           and not any(k!='tester' for t in batches for k in t['children']))
        return {'batches':batches,'approved':approved,'display':display,'can_generate_pilot':not bool(p),
                'can_generate_remaining':can_remaining,'halted':self.lab.halted,'paused':(self.lab.root/'PAUSED.json').exists()}

    def submit(self, data):
        if not isinstance(data,dict) or set(data)!={'request_id','phase'}:
            raise ValueError('Expected request_id and phase')
        if data['phase'] not in ('pilot','remaining') or not isinstance(data['request_id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',data['request_id']):
            raise ValueError('Invalid UI Agent animation request')
        with self.lab.lock:
            batches=self.tickets()
            for t in batches:
                if t['request']['request_id']==data['request_id']:
                    if t['request']!=data:raise ValueError('Agent animation idempotency conflict')
                    return t
            if self.lab.halted or (self.lab.root/'PAUSED.json').exists():raise ValueError('Queue paused or halted')
            status=self.status()
            if data['phase']=='pilot':
                if not status['can_generate_pilot']:raise ValueError('Pilot already registered; no automatic regeneration')
                roles=('tester',)
            else:
                if not status['can_generate_remaining']:raise ValueError('Approve the completed tester pilot before generating the other three')
                roles=('planner','artist','architect')
            if any(t['status'] in ACTIVE for t in batches):raise ValueError('UI animation operation already active or unresolved')
            existing=self.lab.tickets()+(self.lab.actions.tickets() if self.lab.actions else [])+(self.lab.batches.tickets() if self.lab.batches else [])
            if sum(t['status'] in ACTIVE for t in existing)+len(roles)>20:raise ValueError('Shared queue capacity reached')
            aid='agentanim_'+uuid4().hex;root=self.root(aid);children={}
            assets=Path(__file__).resolve().parents[3]/'tooling/agent-workspace/assets'
            for role in roles:
                p=assets/('agent_'+role+'.png')
                if not p.is_file():raise ValueError('Original Agent reference missing: '+role)
                out=root/'inputs'/p.name;out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,out)
                children[role]={'agent_id':role,'name':NAMES[role],'job_id':'assetjob_'+uuid4().hex,
                     'status':'QUEUED','stage':'queued','version':1,'source':self.record(root,out),
                     'key_color':'magenta' if role=='tester' else 'green','files':[],'h3_calls':0,'qwen_calls':0,
                     'review':{'decision':'PENDING_REVIEW'},'automatic_retries':0}
            ticket={'schema':'ogf-ui-agent-animation-1','agent_animation_id':aid,'request':copy.deepcopy(data),
                    'status':'QUEUED','stage':'queued','created_at':time.time(),'children':children,'events':[],
                    'scope':'workspace_ui_only','automatic_retries':0,'services_restored':False}
            ticket['source_snapshot_sha256']=digest({k:c['source'] for k,c in children.items()})
            atomic(root/'ticket.json',ticket);return ticket

    def review(self, aid, role, data):
        if not isinstance(data,dict) or set(data)!={'request_id','decision','asset_sha256'} or data['decision'] not in ('APPROVED','REJECTED'):
            raise ValueError('Invalid Agent animation review')
        if not isinstance(data['request_id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',data['request_id']):raise ValueError('Invalid review request ID')
        with self.lab.lock:
            t=self.read(aid);c=t['children'][role]
            if t['status'] not in ('COMPLETED','FAILED') or not t['services_restored'] or c['status']!='COMPLETED':raise ValueError('Video, postprocessing and service restoration must finish before review')
            if c['asset_sha256']!=data['asset_sha256'] or c['asset_sha256']!=self.asset_sha(c):raise ValueError('Stale Agent animation review')
            for f in c['files']:self.file(aid,f['path'])
            if c['review']['decision']!='PENDING_REVIEW':
                old=json.loads((self.root(aid)/c['review']['receipt_path']).read_bytes())
                if old['request']==data:return old
                raise ValueError('Review already saved; no implicit approval changes')
            rid='agentreview_'+uuid4().hex
            receipt={'receipt_id':rid,'batch_id':aid,'agent_id':role,'request':copy.deepcopy(data),
                     'actor':'local_browser_user','source':'agent_workspace_review_api','at':now(),
                     'game_asset_approval':False,'scope':'workspace_ui_only'}
            p=self.root(aid)/'reviews'/(rid+'.json');p.parent.mkdir(parents=True,exist_ok=True)
            with p.open('xb') as f:f.write(json.dumps(receipt,ensure_ascii=False,sort_keys=True).encode())
            c['review']={'decision':data['decision'],'receipt_id':rid,'receipt_path':p.relative_to(self.root(aid)).as_posix(),'receipt_sha256':sha(p)}
            atomic(self.root(aid)/'ticket.json',t);return receipt

    def execute(self,ticket):
        from agent_animation_worker import run
        run(self,ticket)
