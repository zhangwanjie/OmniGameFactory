"""Real local transport over the accepted C2.2 lifecycle implementation."""
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time
from serial_backend import SerialBackend
from live_backend import ROOTS, CID
from app.services.lifecycle_adapters import digest
from app.pilot.character import inspect_png
from app.pilot.prompt_composer import parse_creative, compose_prompts
from app.pilot.response_outcome import OutcomeJournal, receive_http, ResponseOutcome
import urllib.request
from app.pilot.comfy import verify_history
from app.harness.runtime_tokenizer import RuntimeTokenizer
from app.harness.context_policy import SERVICE_CONTEXT_POLICY
from app.harness.runtime_common import canonical

Q, Z, H = 'qwen_coder_16k', 'zimage_turbo', 'h3_ref2va_int8'


class CharacterBackend(SerialBackend):
    def loader_cache_allowed(self,index,loaders,cached):
        # Historical independent-process jobs still require fresh first loaders.
        return index != 0 or not any(n in cached for n,_ in loaders)

    def __init__(self, directory, character):
        super().__init__(directory)
        self.character = character
        self.token_receipt = None
        self.active_payload = None
        self.response_journal = None
        self.response_binding = None

    def command(self, argv, **kwargs):
        # Retain exact existing Qwen/Z lifecycle commands only; no H3 operation.
        if any('h3' in str(a).lower() for a in argv) and any(a in ('start', 'stop', 'restart') for a in argv):
            raise RuntimeError('H3 lifecycle forbidden')
        return super().command(argv, **kwargs)

    def start(self, target, pulse):
        if target.model_key not in {Q, Z}:
            raise RuntimeError('Only Qwen/Z-Image may load')
        peer = Z if target.model_key == Q else Q
        if self.identify(self.targets[peer]) is not None or not self.port_closed(self.targets[peer].port):
            raise RuntimeError('Peer model release not proven')
        return super().start(target, pulse)

    def identify(self, target):
        raw = super().identify(target)
        if raw is None:
            return None
        return {'pid': raw['pid'], 'start_ticks': raw['start_ticks'],
            'processes': [{k: p[k] for k in ('pid', 'start_ticks', 'ppid', 'comm')}
                          for p in raw['processes']]}

    def inflight(self, target):
        value = super().inflight(target)
        if value < 0 or not float(value).is_integer():
            raise RuntimeError('Invalid service counters')
        return int(value)

    def capture(self):
        # LiveBackend.capture is deliberately used; SerialBackend.capture would
        # register historical long-inference experiments which this pilot forbids.
        from live_backend import LiveBackend
        targets = LiveBackend.capture(self)
        if self.identify(targets[H]) is not None or not self.port_closed(8189):
            raise RuntimeError('H3 must remain stopped')
        self.initial_oom = self.resources_reader.sample()['oom_kill']
        self.since[Q] = time.time()
        return targets

    def verify_zimage_weights(self):
        from live_backend import LiveBackend
        result=LiveBackend.verify_weights(self)
        result=[r for r in result if r['model_key']==Z]
        self.write('zimage-weight-verification.json',result)
        return result

    def freeze_workload(self, key, payload, label):
        self.targets[key] = replace(self.targets[key], workload_sha256=digest(payload))
        self.workloads[key] = payload
        self.write('frozen-'+label+'.json', {'target': self.targets[key].__dict__, 'payload': payload})
        return self.targets[key]

    def tokenize_prompt(self, payload):
        receipt = asyncio.run(RuntimeTokenizer(context_policy=SERVICE_CONTEXT_POLICY).count(canonical(payload['messages'])))
        if receipt.max_model_len != 16384 or receipt.input_tokens+2048+256+512 > 16384:
            raise RuntimeError('Full prompt exceeds 16K budget')
        self.token_receipt = receipt
        self.active_payload = payload
        self.write('tokenizer.json', {'receipt': receipt.manifest(), 'output': 2048,
            'original_reserve': 256, 'safety_reserve': 512, 'retries': 0})
        return receipt

    def infer(self, target, payload, pulse, *, context):
        if (target.model_key, context.stage_id) in self.executed:
            raise RuntimeError('No automatic generation retry')
        self.executed[target.model_key, context.stage_id] = True
        if target.model_key == Q:
            if self.token_receipt is None or payload != self.active_payload:
                raise RuntimeError('Missing fresh real tokenizer receipt')
            pulse(); self.check_memory()
            began = self.clock()
            self.write('qwen-request.json', payload)
            if self.response_binding is None:
                raise RuntimeError('Host response binding missing')
            journal = OutcomeJournal(self.out/'response-journal',self.response_binding,payload)
            self.response_journal = journal
            def open_response():
                self.http.append({'port':8001,'path':'/v1/chat/completions','method':'POST','at':self.clock()})
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self,*args,**kwargs):return None
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
                req=urllib.request.Request('http://127.0.0.1:8001/v1/chat/completions',
                    data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'},method='POST')
                return opener.open(req,timeout=180)
            response = receive_http(journal,open_response)
            self.write('qwen-response.json', response)
            try:
                choice = response['choices'][0]
                if (choice['finish_reason'] != 'stop' or response.get('model') != payload['model']
                        or response['usage']['prompt_tokens'] != self.token_receipt.input_tokens
                        or not 0 < response['usage']['completion_tokens'] <= 2048):
                    raise RuntimeError('Qwen identity/finish/usage mismatch')
                creative = parse_creative(choice['message']['content'],self.character)
                frozen_contract=json.loads(payload['messages'][1]['content'])['frozen_anchor_contract']
                prompts = compose_prompts(self.character,creative,expected_contract=frozen_contract)
            except Exception as error:
                journal.decide(ResponseOutcome.REJECTED,type(error).__name__+': '+str(error))
                raise
            received = journal.decide(ResponseOutcome.ACCEPTED)
            return {'artifact_verified': True, 'components_verified': True, 'prompts': prompts,
                'usage': response['usage'], 'finish_reason': choice['finish_reason'],
                'seconds': self.clock()-began, 'response_id': response['id'],'response_outcome':received}
        if target.model_key != Z or digest(payload) != target.workload_sha256:
            raise RuntimeError('Only frozen character image workload is allowed')
        result = []
        for index, item in enumerate(payload['images']):
            pulse(); self.check_memory()
            kind = item['asset_type']
            request = {'prompt': item['prompt'], 'client_id': payload['client_id']+'-'+kind}
            self.write(kind+'-request.json', request)
            # Persist consumption before transport; uncertain enqueue never retried.
            self.write(kind+'-consumed.json', {'operation_id': context.operation_id, 'automatic_retries': 0})
            began = self.clock()
            submitted = self.request(8188, '/prompt', body=request)
            self.write(kind+'-submission.json', submitted)
            if submitted.get('node_errors') or not submitted.get('prompt_id'):
                raise RuntimeError('ComfyUI rejected character workflow')
            pid = submitted['prompt_id']
            deadline = self.clock()+1200
            while self.clock() < deadline:
                pulse(); self.check_memory()
                history = self.request(8188, '/history/'+pid)
                if pid in history:
                    break
                time.sleep(1)
            else:
                raise TimeoutError('Character image generation timed out')
            value = history[pid]
            self.write(kind+'-history.json', value)
            image = verify_history(pid, value, item['prompt'])
            cached = {n for name, info in value['status'].get('messages', [])
                      if name == 'execution_cached' for n in info.get('nodes', [])}
            loaders = [(n, v) for n, v in item['prompt'].items()
                       if v['class_type'] in {'UNETLoader', 'CLIPLoader', 'VAELoader'}]
            from app.services.model_registry import candidate_registry
            required = {c.artifact_name for c in candidate_registry().get(Z).components}
            names = {Path(v).name for _, node in loaders for v in node['inputs'].values() if isinstance(v, str)}
            if len(loaders) != 3 or not required <= names or not self.loader_cache_allowed(index,loaders,cached):
                raise RuntimeError('Fresh verified Z-Image components not executed')
            base = ROOTS[Z]/'generated'
            path = base/image.get('subfolder', '')/image['filename']
            if not path.resolve().is_relative_to(base.resolve()) or path.is_symlink() or not path.is_file():
                raise RuntimeError('ComfyUI output path missing/unsafe')
            raw = path.read_bytes()
            info = inspect_png(raw, item['size'])
            evidence = {**item, **info, 'comfy_prompt_id': pid, 'comfy_history_id': pid,
                'original_file_path': str(path), 'seconds': self.clock()-began,
                'component_execution': [{'node_id': n, 'inputs': node['inputs'], 'cached': n in cached} for n, node in loaders]}
            self.write(kind+'-output.json', evidence)
            result.append(evidence)
        return {'artifact_verified': True, 'components_verified': True, 'images': result,
                'evidence_level': 'observed_real'}
