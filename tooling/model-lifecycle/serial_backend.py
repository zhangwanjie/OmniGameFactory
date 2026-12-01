"""C2.2 measurement hooks over the accepted exact-target LiveBackend."""
import asyncio
from dataclasses import replace,asdict
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import subprocess
import time
import re
import math

from live_backend import LiveBackend,CID,ROOTS,UNITS
from app.services.lifecycle_adapters import digest



class SerialBackend(LiveBackend):
    def __init__(self,directory):
        super().__init__(directory)
        self.roots={};self.child_identities={};self.exit_identities={}
        self.expected_text={};self.token_receipts={};self.helper=None
        self.restoration_payload=None

    def identify(self,target):
        identity=super().identify(target)
        if identity:self.roots[target.model_key]=identity
        return identity

    def capture(self):
        return super().capture()

    def set_workload(self,payload,label):
        key='qwen_coder_16k'
        if digest(payload) not in self.expected_text:raise RuntimeError('Unregistered frozen Qwen payload')
        self.workloads[key]=payload
        self.targets[key]=replace(self.targets[key],workload_sha256=digest(payload))
        self.write('frozen-'+label+'-target.json',asdict(self.targets[key]))
        return self.targets[key]

    def tokenize(self,payload,label):
        from app.harness.runtime_tokenizer import RuntimeTokenizer
        from app.harness.context_policy import SERVICE_CONTEXT_POLICY
        from app.harness.runtime_common import canonical
        receipt=asyncio.run(RuntimeTokenizer(context_policy=SERVICE_CONTEXT_POLICY).count(canonical(payload['messages'])))
        if receipt.max_model_len!=16384 or receipt.input_tokens+payload['max_tokens']+256+512>receipt.max_model_len:
            raise RuntimeError('Real full-message tokenizer budget failed')
        self.token_receipts[digest(payload)]=receipt
        self.write('tokenizer-'+label+'.json',{'receipt':receipt.manifest(),'output_budget':payload['max_tokens'],
            'original_reserve':256,'safety_reserve':512,'total':receipt.input_tokens+payload['max_tokens']+768,
            'count_calls':1,'automatic_retries':0})
        return receipt

    def sample_pids(self):
        # Track late EngineCore children by verified root pid/start_ticks, without
        # issuing lifecycle commands or inferring identity from PID alone.
        if self.roots:
            rows=self.observer.processes.snapshot()['processes']
            if not hasattr(self,'child_identities'):self.child_identities={}
            for key,root in list(self.roots.items()):
                valid=next((r for r in rows if r['pid']==root['pid'] and r.get('start_ticks')==root['start_ticks']),None)
                if valid is None:continue
                descendants={root['pid']}
                while True:
                    new={r['pid'] for r in rows if r.get('ppid') in descendants}
                    if new<=descendants:break
                    descendants|=new
                self.tracked.update(descendants)
                captured=self.child_identities.setdefault(key,{})
                for row in rows:
                    if row['pid'] in descendants and row.get('start_ticks') is not None:
                        captured[(row['pid'],row['start_ticks'])]={'pid':row['pid'],'start_ticks':row['start_ticks']}
        return list(self.tracked)

    def decorate_sample(self,row):
        vm=self.resources_reader.fields(Path('/proc/vmstat').read_text())
        row['swap_io_pages']={'pswpin':vm.get('pswpin'),'pswpout':vm.get('pswpout')}

    def release_evidence(self,target,context,identity,before,pulse):
        identity=self.exit_identities.get(target.model_key,identity)
        evidence,receipt=super().release_evidence(target,context,identity,before,pulse)
        if evidence.psi_status=='unknown':
            raw=[r.get('pressure_memory') for r in receipt['memory_samples']]
            complete=all(s and len(re.findall(r'avg(?:10|60|300)=([0-9.]+)',s))==6
                         and all(math.isfinite(float(v)) for v in re.findall(r'avg(?:10|60|300)=([0-9.]+)',s)) for s in raw)
            if complete:
                evidence=replace(evidence,psi_status='warning_observed')
                receipt={**receipt,'evidence':asdict(evidence),
                    'psi_policy':'user-authorized observe; raw high values retained; no pressure-normal claim'}
                self.write('release-psi-observation-'+context.operation_id+'.json',receipt)
        return evidence,receipt

    def stop(self,target,identity,pulse):
        live=self.identify(target)
        if identity and live and (live['pid'],live['start_ticks'])!=(identity['pid'],identity['start_ticks']):
            raise RuntimeError('Stop target changed')
        proof=identity or live
        if proof:
            processes={(r['pid'],r['start_ticks']):r for r in proof.get('processes',[])}
            processes.update(self.child_identities.get(target.model_key,{}))
            if live:processes.update({(r['pid'],r['start_ticks']):r for r in live.get('processes',[])})
            proof={**proof,'processes':list(processes.values())}
        self.exit_identities[target.model_key]=proof
        return super().stop(target,identity,pulse)

    def wait_process_exit(self,target,identity,pulse):
        return super().wait_process_exit(target,self.exit_identities.get(target.model_key,identity),pulse)

    def infer(self,target,payload,pulse,*,context):
        if target.model_key=='zimage_turbo':raise RuntimeError('No repeated Z-Image generation authorized')
        if target.model_key=='qwen_coder_16k':
            receipt=self.token_receipts.get(digest(payload))
            if receipt is None:raise RuntimeError('Missing real tokenizer receipt')
            result=super().infer(target,payload,pulse,context=context)
            match=result['text'].strip()==self.expected_text[digest(payload)]
            usage=result['usage']
            if (not match or usage['prompt_tokens']!=receipt.input_tokens
                    or not 0<usage['completion_tokens']<=payload['max_tokens']):
                raise RuntimeError('Qwen exact output/usage verification failed')
            self.check_memory()
            result.update(marker_match=True,input_tokens=receipt.input_tokens)
            return result
        # Same frozen H3 graph, only an observer client before the one prompt POST.
        path=self.out/'h3-events.jsonl'
        output=(self.out/'h3-events-driver.log').open('xb')
        self.helper=subprocess.Popen([str(ROOTS['h3_ref2va_int8']/'venv/bin/python'),'-B',
            str(Path(__file__).with_name('comfy_events.py')),payload['client_id'],str(path)],
            stdout=output,stderr=subprocess.STDOUT,shell=False)
        output.close()
        try:
            deadline=self.clock()+15
            while not path.with_suffix('.ready.json').exists():
                pulse();self.check_memory()
                if self.helper.poll() is not None:raise RuntimeError('H3 observer unavailable')
                if self.clock()>deadline:raise TimeoutError('H3 observer readiness timeout')
                time.sleep(.2)
            return super().infer(target,payload,pulse,context=context)
        finally:
            if self.helper and self.helper.poll() is None:
                self.helper.terminate();self.helper.wait(timeout=10)
            self.helper=None

    def close(self):
        if self.helper and self.helper.poll() is None:
            self.helper.terminate();self.helper.wait(timeout=10)
        super().close()
