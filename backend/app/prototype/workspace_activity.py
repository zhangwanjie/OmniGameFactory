"""Display-only observations. Never controls a Job, model, lease or outcome."""
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
import json
import os
import time
from uuid import uuid4
from .registry import atomic

ROLES = ('planner', 'artist', 'architect', 'tester')
MODELS = {'qwen_coder_16k': ('planner', '提示词生成中'),
          'zimage_turbo': ('artist', '图片生成中'),
          'h3_ref2va_int8': ('artist', '视频生成中')}

def identity(pid):
    try:
        return (Path('/proc')/str(pid)/'stat').read_text().split()[21]
    except (OSError, IndexError):
        return None

@contextmanager
def observe(root, role, label):
    p = Path(root)/('ui-activity-'+uuid4().hex+'.json')
    value = dict(role=role, label=label, active=True, pid=os.getpid(),
                 start_ticks=identity(os.getpid()), started_at=time.time())
    def save():
        try:
            atomic(p, value)
        except OSError:
            pass  # Presentation failure must never change execution semantics.
    save()
    try:
        yield
    finally:
        value.update(active=False, finished_at=time.time())
        save()

def observed_inference(fn):
    @wraps(fn)
    def run(self, target, *args, **kwargs):
        entry = MODELS.get(target.model_key)
        if entry is None:
            return fn(self, target, *args, **kwargs)
        with observe(self.out, *entry):
            return fn(self, target, *args, **kwargs)
    return run

def snapshot(root):
    """Only live observations inside currently RUNNING tickets are eligible."""
    root = Path(root)
    roles = {r: {'working': False, 'label': '等待任务', 'task_ids': []} for r in ROLES}
    tickets = [*root.glob('discussion_*/ticket.json'), *root.glob('trial_*/ticket.json'), *root.glob('action_*/ticket.json'),
               *root.glob('batch_*/ticket.json'), *root.glob('agentanim_*/ticket.json'),
               *root.glob('batch_*/previews/preview_*/ticket.json')]
    for ticket in tickets:
        try:
            t = json.loads(ticket.read_bytes())
            if t.get('status') != 'RUNNING':
                continue
            for p in ticket.parent.rglob('ui-activity-*.json'):
                v = json.loads(p.read_bytes())
                role = v.get('role')
                if role not in roles or v.get('active') is not True:
                    continue
                if not v.get('start_ticks') or identity(v['pid']) != v['start_ticks']:
                    continue
                roles[role]['working'] = True
                roles[role]['label'] = v['label']
                tid = ticket.parent.name
                if tid not in roles[role]['task_ids']:
                    roles[role]['task_ids'].append(tid)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {'schema': 'ogf-workspace-activity-1', 'observed_at': time.time(), 'roles': roles}
