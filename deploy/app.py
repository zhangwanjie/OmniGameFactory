"""Start/stop only the two OGF application processes, never a model service."""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app import deployment as d


def active_jobs(data):
    jobs=[]
    for p in (data/'queue').glob('*/ticket.json'):
        t=json.loads(p.read_text())
        if t.get('status') in {'RUNNING','OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED'} or (t.get('started_at') and not t.get('finished_at') and 'children' in t):
            jobs.append(p.parent.name)
    return jobs


def live(record):
    proc=Path('/proc')/str(record['pid'])
    try:
        stat=(proc/'stat').read_text().rsplit(')',1)[1].split()
        argv=(proc/'cmdline').read_bytes().split(b'\0')
        return stat[19]==record['start_ticks'] and record['entry'].encode() in argv
    except (FileNotFoundError,ProcessLookupError):return False


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['start','status','stop'])
    args=parser.parse_args();data=d.path('data');receipt=data/'apps.json'
    records=json.loads(receipt.read_text()) if receipt.exists() else []
    if args.operation=='status':
        print(json.dumps({'applications':[{**r,'alive':live(r)} for r in records],'active_or_unknown_jobs':active_jobs(data)},indent=2));return
    if args.operation=='stop':
        if active_jobs(data):raise RuntimeError('Active/unknown work prevents app stop. Inspect existing evidence; do not clear leases')
        for r in reversed(records):
            if live(r):os.kill(r['pid'],signal.SIGTERM)
        print('Application SIGTERM sent only to verified application PIDs; model services/lease untouched.');return
    if any(live(r) for r in records):raise RuntimeError('Application already running; inspect status instead of starting another worker')
    if receipt.exists() and active_jobs(data):raise RuntimeError('Interrupted work must be reconciled before restarting; no automatic replay')
    # No HTTP, Tokenizer, model loading, or lease acquisition in this launcher.
    d.deployment_lock()
    for port in (18073,18074):
        with socket.socket() as s:s.bind(('127.0.0.1',port))
    (data/'logs').mkdir(parents=True,exist_ok=True)
    (data/'lifecycle').mkdir(exist_ok=True)
    env={**os.environ,'PYTHONPATH':str(ROOT/'backend'),'PYTHONDONTWRITEBYTECODE':'1',
         'DATABASE_URL':'sqlite+aiosqlite:///:memory:'}
    commands=[('queue',ROOT/'tooling/image-pipeline-lab/server.py',['--runtime',str(ROOT),'--source',str(data/'source'),'--data',str(data/'queue'),'--port','18073']),
              ('workspace',ROOT/'tooling/agent-workspace/server.py',['--port','18074'])]
    records=[]
    for name,entry,options in commands:
        with (data/'logs'/f'{name}.log').open('ab') as log:
            p=subprocess.Popen([sys.executable,'-B',str(entry),*options],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
        time.sleep(1)
        if p.poll() is not None:
            # Record the surviving application rather than silently restarting.
            receipt.write_text(json.dumps(records,indent=2)+'\n')
            raise RuntimeError(name+' exited; inspect its log. No automatic restart')
        start_ticks=(Path('/proc')/str(p.pid)/'stat').read_text().rsplit(')',1)[1].split()[19]
        records.append({'name':name,'pid':p.pid,'start_ticks':start_ticks,'entry':str(entry)})
        receipt.write_text(json.dumps(records,indent=2)+'\n')
    print('OGF application processes started: http://127.0.0.1:18074/ . This does not prove model readiness.')


if __name__=='__main__':main()
