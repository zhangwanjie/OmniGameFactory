"""Portable host configuration. Importing this module never controls a service."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def configuration():
    path = Path(os.environ.get('OGF_CONFIG', ROOT / 'configs/local.json')).expanduser()
    if not path.is_file():
        raise RuntimeError('Copy configs/example.json to configs/local.json before starting OGF')
    value = json.loads(path.read_text(encoding='utf-8'))
    if value.get('schema') != 'ogf-dgx-deployment-1':
        raise ValueError('Unknown OGF configuration schema')
    # Transport/identity validators currently deliberately pin these internal ports.
    if value.get('ports') != {'workspace':18074,'queue':18073,'qwen':8001,'zimage':8188,'h3':8189}:
        raise ValueError('This release uses the documented fixed loopback port profile')
    return value


def path(name):
    raw = configuration()['paths'][name]
    p = Path(os.path.expandvars(raw)).expanduser()
    return p.resolve() if p.is_absolute() else (ROOT / p).resolve()


def lifecycle_dir():
    return path('data') / 'lifecycle'


def service_roots():
    return {'zimage_turbo':path('zimage'),'h3_ref2va_int8':path('h3')}


def units():
    return configuration()['units']


def deployment_lock():
    p = path('data') / 'deployment-lock.json'
    if not p.is_file():
        raise RuntimeError('Run deploy/setup.py register after provisioning the model services')
    return json.loads(p.read_text(encoding='utf-8'))


def weight_records(key):
    return deployment_lock()['weights'][key]


def launch(key):
    return deployment_lock()['services'][key]['launch']


def factory_jobs(directory):
    """Other executing jobs only. Queued requests do not own a model lease.

    The Lab has a host flock and a single executor. An enclosing ticket is this
    operation itself, including a Batch's child stage. No legacy API is mocked.
    """
    out = Path(directory).resolve()
    queue = path('data') / 'queue'
    result = []
    for p in queue.glob('*/ticket.json'):
        ticket = json.loads(p.read_text())
        if out.is_relative_to(p.parent.resolve()):
            continue
        if ticket.get('status') in {'RUNNING','OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED'}:
            result.append({'status':'running','id':p.parent.name})
    return result
