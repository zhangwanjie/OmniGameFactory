"""Observation ONLY. Does not implement the lifecycle Adapter protocol."""
from dataclasses import dataclass
import json
from pathlib import Path
import socket
import time
import urllib.error
import urllib.request

from app.services.host_resource_observer import HostResourceObserver


@dataclass(frozen=True)
class ServiceSpec:
    model_key: str
    port: int
    script: str | None = None
    cwd: str | None = None
    python: str | None = None
    model_name: str | None = None
    context: int | None = None


def service_specs():
    from app.deployment import service_roots
    roots=service_roots()
    return (ServiceSpec('qwen_coder_16k',8001,model_name='Qwen3-Coder-30B-A3B-Instruct-FP8',context=16384),
            *(ServiceSpec(key,8188 if key=='zimage_turbo' else 8189,str(root/'ComfyUI/main.py'),str(root/'ComfyUI'),str(root/'venv/bin/python')) for key,root in roots.items()))


class ReadOnlyHTTP:
    """Fixed loopback GET allowlist, no proxy/redirect and bounded response."""
    def __init__(self, timeout=3):
        self.timeout = timeout

    def get(self, port, path, *, method='GET'):
        allowed = {8001: {'/health', '/v1/models'}, 8188: {'/system_stats'}, 8189: {'/system_stats'}}
        if method != 'GET' or path not in allowed.get(port, set()):
            raise ValueError('Read-only endpoint not allowed')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(urllib.request.Request(f'http://127.0.0.1:{port}{path}', method='GET'), timeout=self.timeout) as response:
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    return {'status': 'invalid', 'error': 'response_too_large'}
                return {'status': 'ok', 'http_status': response.status, 'data': json.loads(raw) if raw else None}
        except (TimeoutError, socket.timeout):
            return {'status': 'timeout'}
        except urllib.error.HTTPError as error:
            return {'status': 'http_error', 'http_status': error.code}
        except urllib.error.URLError as error:
            return {'status': 'timeout' if isinstance(error.reason, (TimeoutError, socket.timeout)) else 'connection_error'}
        except (ValueError, OSError) as error:
            return {'status': 'invalid', 'error': type(error).__name__}


class ProcessObserver:
    def __init__(self, resources):
        self.resources = resources

    def snapshot(self):
        rows, denied = [], []
        for path in self.resources.proc.glob('[0-9]*'):
            row = self.resources.process(int(path.name))
            if row.get('argv') is None:
                denied.append(row['pid'])
            rows.append(row)
        ports = []
        try:
            for proto in ('tcp', 'tcp6'):
                for line in (self.resources.proc / 'net' / proto).read_text().splitlines()[1:]:
                    fields = line.split()
                    if fields[3] == '0A':
                        ports.append(int(fields[1].split(':')[1], 16))
        except OSError:
            ports = None
        return {'processes': rows, 'unreadable_processes': denied, 'ports': ports,
                'observed_at': self.resources.clock()}


class ModelIdentityResolver:
    @staticmethod
    def candidates(spec, snapshot):
        matches = []
        for p in snapshot['processes']:
            args = p.get('argv') or []
            if spec.model_name:
                ok = any(Path(a).name == 'vllm' for a in args[:2]) and spec.model_name in args and '--served-model-name' in args
            else:
                ok = spec.script in args and args[0] == spec.python and p.get('cwd') == spec.cwd
            if ok:
                matches.append(p)
        return matches


class ModelObserver:
    def __init__(self, registry, *, resources=None, http=None, clock=time.time, max_age=5):
        self.registry = registry
        self.clock, self.max_age = clock, max_age
        self.resources = resources or HostResourceObserver(clock=clock)
        self.processes = ProcessObserver(self.resources)
        self.http = http or ReadOnlyHTTP()

    def observe(self, spec, snapshot=None):
        snapshot = self.processes.snapshot() if snapshot is None else snapshot
        matches = ModelIdentityResolver.candidates(spec, snapshot)
        result = {'model_key': spec.model_key, 'observed_at': self.clock(),
            'observation_status': 'UNKNOWN', 'identity_confidence': 'unknown',
            'service_running': None, 'service_healthy': None, 'model_loaded': None,
            'inference_verified': None, 'release_authorized': False,
            'process_ids': [], 'child_process_ids': [], 'listening_ports': [],
            'model_components': [{'component_key': c.component_key, 'artifact_name': c.artifact_name,
                'registered_sha256': c.sha256, 'loaded': None} for c in self.registry.get(spec.model_key).components],
            'memory': {}, 'uptime': None, 'error': None, 'evidence': {'scan':{
                'processes_examined':len(snapshot['processes']),
                'unreadable_process_ids':snapshot['unreadable_processes'],
                'observed_at':snapshot['observed_at'],'host_listening_ports':snapshot['ports']}}}
        if not 0 <= self.clock() - snapshot['observed_at'] <= self.max_age:
            result['error'] = 'stale_observation'
            return result
        if len(matches) > 1:
            result.update(observation_status='AMBIGUOUS', error='multiple_matching_processes')
            result['process_ids'] = [p['pid'] for p in matches]
            return result
        port_open = spec.port in snapshot['ports'] if snapshot['ports'] is not None else None
        result['listening_ports'] = [spec.port] if port_open else []
        if not matches:
            result.update(observation_status='UNKNOWN' if snapshot['unreadable_processes'] or port_open is not False else 'NOT_RUNNING',
                          service_running=False if not snapshot['unreadable_processes'] and port_open is False else None,
                          error='no_verified_identity')
            return result
        p = matches[0]
        descendants = set()
        while True:
            new = {x['pid'] for x in snapshot['processes'] if x.get('ppid') in ({p['pid']} | descendants)}
            if new <= descendants:
                break
            descendants |= new
        children = [x for x in snapshot['processes'] if x['pid'] in descendants]
        result.update(service_running=True, process_ids=[p['pid']], child_process_ids=sorted(descendants),
                      identity_confidence='process_and_service' if port_open else 'process_only',
                      observation_status='PARTIAL', memory={'processes': [p, *children]},
                      evidence={**result['evidence'],'process': p, 'children': children, 'port_scope': 'host; not proof of socket ownership'})
        try:
            uptime = float((self.resources.proc/'uptime').read_text().split()[0])
            import os
            result['uptime'] = max(0, uptime - p['start_ticks']/os.sysconf('SC_CLK_TCK'))
        except (OSError, ValueError):
            pass
        path = '/health' if spec.model_name else '/system_stats'
        health = self.http.get(spec.port, path)
        result['evidence']['health'] = health
        result['service_healthy'] = health.get('status') == 'ok' and health.get('http_status') == 200
        if not result['service_healthy']:
            result['error']='health_'+health.get('status','unknown')
        if spec.model_name:
            models = self.http.get(spec.port, '/v1/models')
            result['evidence']['models'] = models
            entries = (models.get('data') or {}).get('data', []) if isinstance(models.get('data'), dict) else []
            found = [m for m in entries if m.get('id') == spec.model_name and m.get('max_model_len') == spec.context]
            args = p.get('argv') or []
            valid_args = '--max-model-len' in args and args[args.index('--max-model-len')+1:args.index('--max-model-len')+2] == [str(spec.context)]
            engine = any((x.get('comm') or '').startswith('VLLM::Engine') or any(a.startswith('VLLM::EngineCore') for a in (x.get('argv') or [])) for x in children)
            if len(found) == 1 and valid_args and engine and result['service_healthy'] and port_open:
                result['model_loaded'] = True  # declared+engine observed, not inference validation
                result['model_components'][0]['loaded'] = True
        # Comfy system_stats does not identify loaded weight components. Keep unknown.
        complete_process = p.get('status') == 'VERIFIED'
        if result['service_healthy'] and result['model_loaded'] is True and complete_process:
            result['observation_status'] = 'VERIFIED'
        return result

    @staticmethod
    def control_view(observation, *, now=None, max_age=5):
        fresh = 0 <= (time.time() if now is None else now)-observation['observed_at'] <= max_age
        return {'model_key': observation['model_key'], 'source': 'observation_only', 'fresh':fresh,
                'service_running': observation['service_running'] if fresh else None,
                'service_healthy': observation['service_healthy'] if fresh else None,
                'model_loaded': observation['model_loaded'] if fresh else None,
                'inference_verified': observation['inference_verified'] if fresh else None,
                'release_authorized': False, 'memory_restored': None,
                'lifecycle_state_authorized': None, 'profile_validation': 'unverified'}
