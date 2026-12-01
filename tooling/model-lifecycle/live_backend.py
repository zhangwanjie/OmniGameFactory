"""Exact-target DGX transport. Imported only by the explicit C2 experiment runner.

No shell, package installation, configuration edits, or model downloads.
"""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from app.services.host_resource_observer import HostResourceObserver
from app.services.model_observer import ModelObserver, service_specs
from app.services.model_registry import candidate_registry, FLOOR, GIB
from app.services.resource_monitor import ReleaseEvidence, MemorySnapshot
from app.services.lifecycle_adapters import LifecycleTarget, digest

from app import deployment
CID = deployment.deployment_lock()['qwen']['id']
IMAGE = deployment.deployment_lock()['qwen']['image']
ROOTS = deployment.service_roots()
UNITS = deployment.units()



class LiveBackend:
    evidence_level='observed_real'
    def __init__(self,directory):
        self.out=Path(directory);self.out.mkdir(parents=True,exist_ok=False)
        self.clock=time.monotonic
        self.resources_reader=HostResourceObserver(clock=self.clock)
        self.observer=ModelObserver(candidate_registry(),clock=self.clock,resources=self.resources_reader)
        self.targets={};self.launches={};self.workloads={};self.tracked=set()
        self.commands=[];self.http=[];self.fault=None;self.stopping=False
        self.since={};self.baselines={};self.executed={};self.stop_event=threading.Event()
        self.observations=[];self._lock=threading.Lock()
        self.sampler=None
        self.initial_oom=None
        self.weight_identity={}
        self.restoring=False
        self.last_gpu=0
        self.phase='preflight'
        self.started_identities={}
        self.psi_warnings=[]

    def write(self,name,value):
        path=self.out/name;path.parent.mkdir(parents=True,exist_ok=True)
        raw=json.dumps(value,ensure_ascii=False,indent=2,default=str)
        with path.open('x',encoding='utf-8') as stream:stream.write(raw)

    def command(self,argv,*,timeout=30,pulse=None):
        if pulse:pulse()
        began=self.clock()
        with tempfile.TemporaryFile() as stdout,tempfile.TemporaryFile() as stderr:
            p=subprocess.Popen(argv,stdout=stdout,stderr=stderr,shell=False)
            try:
                while p.poll() is None:
                    if pulse:pulse()
                    if self.clock()-began>timeout:raise TimeoutError('Command timeout: '+argv[0])
                    time.sleep(.2)
            except BaseException:
                p.terminate();p.wait(timeout=5)
                raise
            stdout.seek(0);stderr.seek(0)
            a,b=stdout.read(32*1024**2+1),stderr.read(32*1024**2+1)
        if max(len(a),len(b))>32*1024**2:raise RuntimeError('Command output exceeds bound')
        row={'argv':argv,'returncode':p.returncode,'stdout':a.decode(errors='replace'),
             'stderr':b.decode(errors='replace'),'seconds':self.clock()-began}
        self.commands.append(row)
        with (self.out/'commands.jsonl').open('a',encoding='utf-8') as stream:stream.write(json.dumps(row)+'\n')
        if p.returncode:raise RuntimeError('Command failed: '+argv[0]+' '+row['stderr'][:500])
        return row['stdout']

    def request(self,port,path,*,body=None,timeout=8):
        permitted_get=path in {'/health','/v1/models','/metrics','/queue','/system_stats','/api/v1/jobs'} or bool(re.fullmatch('/history/[A-Za-z0-9_-]+',path))
        permitted_post=(port==8001 and path=='/v1/chat/completions') or (port in {8188,8189} and path in {'/prompt','/interrupt'})
        if port not in {8000,8001,8188,8189} or not (permitted_get if body is None else permitted_post):
            raise RuntimeError('Unapproved lifecycle HTTP request')
        method='GET' if body is None else 'POST'
        self.http.append({'port':port,'path':path,'method':method,'at':self.clock()})
        raw=None if body is None else json.dumps(body).encode()
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*a,**kw):return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        with opener.open(urllib.request.Request(f'http://127.0.0.1:{port}{path}',data=raw,
                headers={'Content-Type':'application/json'} if raw else {},method=method),timeout=timeout) as response:
            data=response.read(16*1024**2+1)
            if len(data)>16*1024**2:raise RuntimeError('HTTP response too large')
        if path=='/metrics':return data.decode()
        return json.loads(data) if data else None

    def docker(self):
        fmt='{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},"image_ref":{{json .Config.Image}},"cmd":{{json .Config.Cmd}},"entrypoint":{{json .Config.Entrypoint}},"state":{{json .State}},"ports":{{json .HostConfig.PortBindings}},"mounts":{{json .Mounts}},"restart":{{json .HostConfig.RestartPolicy}}}'
        return json.loads(self.command(['docker','inspect','--type','container','--format',fmt,CID]))

    def unit(self,key):
        raw=self.command(['systemctl','--user','show',UNITS[key],
            '--property=MainPID,ActiveState,SubState,ExecStart,WorkingDirectory,Restart,FragmentPath,ControlGroup'])
        return dict(line.split('=',1) for line in raw.splitlines() if '=' in line)

    def capture(self):
        lock=deployment.deployment_lock()
        q=self.docker()
        if {k:v for k,v in q.items() if k!='state'} != lock['qwen']:
            raise RuntimeError('Registered Qwen configuration changed; inspect before re-registering')
        self.workloads['qwen_coder_16k']={'model':'Qwen3-Coder-30B-A3B-Instruct-FP8','messages':[], 'max_tokens':32}
        self.targets['qwen_coder_16k']=LifecycleTarget('qwen_coder_16k','docker',CID,8001,digest(lock['qwen']),digest(self.workloads['qwen_coder_16k']))
        for key,root in ROOTS.items():
            record=lock['services'][key];launch=record['launch']
            self.launches[key]=launch
            graph=json.loads((deployment.ROOT/'configs/workflows'/(key+'.json')).read_text())
            if digest(graph)!=record['workflow_sha256']:raise RuntimeError('Registered model workflow changed')
            self.workloads[key]={'prompt':graph,'client_id':'ogf-'+self.out.parent.name+'-'+key}
            cfg={'launch':launch,'workflow_sha256':record['workflow_sha256']}
            self.targets[key]=LifecycleTarget(key,'systemd_user',UNITS[key],8188 if key=='zimage_turbo' else 8189,digest(cfg),digest(self.workloads[key]))
        self.write('frozen-targets.json',{k:asdict(v) for k,v in self.targets.items()})
        self.write('frozen-workloads.json',self.workloads)
        for t in self.targets.values():self.preflight(t)
        self.write('initial-services.json',self.status_all())
        return self.targets

    def preflight(self,target):
        if self.targets.get(target.model_key)!=target:raise RuntimeError('Foreign target')
        key=target.model_key
        if key=='qwen_coder_16k':
            for record in deployment.deployment_lock()['qwen_weights']:
                stat=Path(record['path']).stat()
                if (stat.st_size,stat.st_mtime_ns,stat.st_ino)!=(record['bytes'],record['mtime_ns'],record['inode']):
                    raise RuntimeError('Registered Qwen file identity changed')
            data=self.docker();current={k:v for k,v in data.items() if k!='state'}
            actual=digest(current)
        else:
            record=deployment.deployment_lock()['services'][key]
            graph=json.loads((deployment.ROOT/'configs/workflows'/(key+'.json')).read_text())
            actual=digest({'launch':record['launch'],'workflow_sha256':digest(graph)})
            unit=self.unit(key)
            if unit.get('MainPID','0')!='0':
                match=re.search(r'argv\[\]=(.*?) ; ignore_errors=',unit.get('ExecStart',''))
                argv=self.launches[key];start=argv.index(str(ROOTS[key]/'venv/bin/python'))
                if not match or match[1].split()!=argv[start:] or unit.get('WorkingDirectory')!=str(ROOTS[key]/'ComfyUI') or unit.get('Restart')!='no':
                    raise RuntimeError('Running ComfyUI service differs from registered launch')
        if actual!=target.config_sha256:raise RuntimeError('Configuration drift')
        for path,identity in self.weight_identity.get(key,[]):
            stat=path.stat()
            if (stat.st_size,stat.st_mtime_ns,stat.st_ino)!=identity:raise RuntimeError('Weight changed after verification')
        return {'config_sha256':actual,'permission':True,'ambiguous':False}

    def verify_weights(self):
        result=[]
        for key,root in ROOTS.items():
            self.weight_identity[key]=[]
            for record in deployment.weight_records(key):
                path=Path(record['path'])
                if not path.resolve().is_relative_to((root/'modelscope-repo').resolve()):raise RuntimeError('Weight path escaped installation')
                with path.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
                if actual!=record['sha256'] or path.stat().st_size!=record['bytes']:raise RuntimeError('Weight integrity mismatch')
                stat=path.stat();self.weight_identity[key].append((path,(stat.st_size,stat.st_mtime_ns,stat.st_ino)))
                result.append({'model_key':key,'path':str(path),'bytes':stat.st_size,'sha256':actual})
        self.write('weight-verification.json',result)
        return result

    def identify(self,target):
        spec=next(s for s in service_specs() if s.model_key==target.model_key)
        snap=self.observer.processes.snapshot()
        from app.services.model_observer import ModelIdentityResolver
        matches=ModelIdentityResolver.candidates(spec,snap)
        if len(matches)>1:raise RuntimeError('Ambiguous model processes')
        if not matches:return None
        root=matches[0];desc=set()
        actual_pid=self.docker()['state']['Pid'] if target.kind=='docker' else int(self.unit(target.model_key).get('MainPID','0'))
        if actual_pid!=root['pid']:raise RuntimeError('Supervisor PID and process identity disagree')
        while True:
            new={p['pid'] for p in snap['processes'] if p.get('ppid') in ({root['pid']}|desc)}
            if new<=desc:break
            desc|=new
        processes=[p for p in snap['processes'] if p['pid']==root['pid'] or p['pid'] in desc]
        self.tracked.update(p['pid'] for p in processes)
        return {'pid':root['pid'],'start_ticks':root['start_ticks'],'processes':processes}

    def resources(self):
        row=self.resources_reader.sample()
        return MemorySnapshot(row['memory']['MemAvailable'],self.clock(),row['memory']['SwapUsed'])

    def status_all(self):
        return {key:{'identity':self.identify(t),'healthy':self.healthy(t)} for key,t in self.targets.items()}

    def healthy(self,target):
        try:
            if target.port==8001:
                self.request(8001,'/health');d=self.request(8001,'/v1/models')
                return any(m.get('id')=='Qwen3-Coder-30B-A3B-Instruct-FP8' and m.get('max_model_len')==16384 for m in d['data'])
            return 'system' in self.request(target.port,'/system_stats')
        except Exception:return False

    def start(self,target,pulse):
        self.preflight(target);pulse()
        if self.identify(target):raise RuntimeError('Refuse duplicate start')
        self.since[target.model_key]=time.time()
        self.baselines[target.model_key]=self.resources()
        if target.kind=='docker':self.command(['docker','start',CID],pulse=pulse)
        else:
            unit=self.unit(target.model_key)
            if unit.get('FragmentPath'):
                self.command(['systemctl','--user','start',target.identifier],pulse=pulse)
            else:self.command(self.launches[target.model_key],pulse=pulse)
        self.started_identities[target.model_key]=self.identify(target)

    def prepare_loading_cleanup(self,target,identity,pulse):
        pulse();self.preflight(target)
        jobs=deployment.factory_jobs(self.out)
        if any(j['status'] in {'queued','running'} for j in jobs):
            raise RuntimeError('Active factory jobs prevent startup cleanup')
        actual=self.identify(target)
        launched=self.started_identities.get(target.model_key)
        if actual is not None:
            expected=identity or launched
            if not expected or (actual['pid'],actual['start_ticks']) != (expected['pid'],expected['start_ticks']):
                raise RuntimeError('Unidentified startup process; cleanup blocked')
        elif not self.port_closed(target.port):
            raise RuntimeError('Unidentified listener remains during loading cleanup')
        # A late-healthy service can have accepted outside requests: normal drain required.
        healthy=self.healthy(target) if actual is not None else False
        return {'process_identity':actual or identity or launched,
                'requires_ready_drain':healthy,
                'phase':'late_ready' if healthy else ('initializing' if actual else 'exited'),
                'metrics_required':healthy}

    def observe_existing_ready(self,target,expected_identity):
        check=self.preflight(target);actual=self.identify(target)
        if (not actual or not expected_identity or
                (actual['pid'],actual['start_ticks']) !=
                (expected_identity['pid'],expected_identity['start_ticks'])):
            raise RuntimeError('Persisted operation process identity does not match live service')
        if self.port_closed(target.port) or not self.healthy(target):
            raise RuntimeError('Same process is not healthy/ready')
        self.check_memory()
        if self.inflight(target)!=0:raise RuntimeError('Recovery service is busy')
        jobs=deployment.factory_jobs(self.out)
        if any(j['status'] in {'queued','running'} for j in jobs):
            raise RuntimeError('Factory jobs prevent recovery takeover')
        return {'healthy':True,'config_verified':True,'config_sha256':check['config_sha256'],
                'process_identity':actual,'port':target.port,'inflight':0,
                'observed_at':self.clock(),'inference_calls':0}

    def observe_memory(self,row):
        """PSI is a raw observation/warning, never an uncalibrated abort latch."""
        if row['memory']['MemAvailable'] is None or row['memory']['MemAvailable']<FLOOR:
            if self.fault!='oom_counter_changed_or_unknown':self.fault=f'below_{FLOOR // GIB}_gib'
        if self.initial_oom is None:self.initial_oom=row['oom_kill']
        if row['oom_kill'] is None or row['oom_kill']!=self.initial_oom:
            self.fault='oom_counter_changed_or_unknown'
        raw=row.get('pressure_memory')
        if raw and any(float(v)>=10 for v in re.findall(r'avg10=([0-9.]+)',raw)):
            warning={'timestamp_utc':row.get('timestamp_utc'),'observed_at':row['observed_at'],
                     'phase':row.get('phase'),'pressure_memory':raw,
                     'kind':'psi_observation_warning_not_abort'}
            self.psi_warnings.append(warning)
            with (self.out/'psi-warnings.jsonl').open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(warning)+'\n')

    def check_memory(self):
        snapshot=self.resources()
        if snapshot.mem_available is None or snapshot.mem_available<FLOOR:raise RuntimeError(f'MemAvailable below {FLOOR // GIB} GiB')
        if self.fault and (not self.restoring or self.fault=='oom_counter_changed_or_unknown'):raise RuntimeError('Memory monitor: '+self.fault)

    def wait_ready(self,target,pulse):
        deadline=self.clock()+600
        while self.clock()<deadline:
            pulse();self.check_memory()
            if self.healthy(target):return True
            time.sleep(1)
        raise TimeoutError('Model service loading timeout')

    def inflight(self,target):
        if not self.identify(target):return 0
        if target.port==8001:
            raw=self.request(8001,'/metrics')
            counts=[float(line.rsplit(' ',1)[1]) for line in raw.splitlines() if line.startswith(('vllm:num_requests_running{','vllm:num_requests_waiting{'))]
            if len(counts)!=2:raise RuntimeError('Qwen request counters unavailable')
            return sum(counts)
        q=self.request(target.port,'/queue')
        return len(q['queue_running'])+len(q['queue_pending'])

    def drain(self,target,pulse):
        # Manager admission is closed; reject any active legacy game-factory job.
        jobs=deployment.factory_jobs(self.out)
        if any(j['status'] in {'queued','running'} for j in jobs):raise RuntimeError('Active factory jobs prevent controlled drain')
        deadline=self.clock()+60;clear=0
        while self.clock()<deadline:
            pulse()
            if self.inflight(target)==0:clear+=1
            else:clear=0
            if clear>=3:return True
            time.sleep(1)
        raise TimeoutError('Drain timeout')

    def stop(self,target,identity,pulse):
        pulse();self.preflight(target)
        actual=self.identify(target)
        if actual is None:
            state=self.docker()['state'] if target.kind=='docker' else self.unit(target.model_key)
            stopped=(state.get('Running') is False) if target.kind=='docker' else state.get('MainPID')=='0'
            if stopped and self.port_closed(target.port):return  # no duplicate stop command
            raise RuntimeError('Process absent but supervisor/listener unresolved')
        if identity and (actual['pid'],actual['start_ticks'])!=(identity['pid'],identity['start_ticks']):
            raise RuntimeError('Process identity changed before stop')
        if target.kind=='docker':self.command(['docker','stop','--time','-1',CID],timeout=120,pulse=pulse)
        else:self.command(['systemctl','--user','stop',target.identifier],timeout=90,pulse=pulse)

    def port_closed(self,port):
        for proto in ('tcp','tcp6'):
            for line in (Path('/proc/net')/proto).read_text().splitlines()[1:]:
                fields=line.split()
                if fields[3]=='0A' and int(fields[1].split(':')[1],16)==port:return False
        return True

    def wait_process_exit(self,target,identity,pulse):
        deadline=self.clock()+90
        while self.clock()<deadline:
            pulse()
            old=(identity or {}).get('processes',[])
            alive=[p for p in old if (r:=self.resources_reader.process(p['pid'])).get('start_ticks')==p['start_ticks']]
            if not alive and self.identify(target) is None and self.port_closed(target.port):return True
            time.sleep(1)
        raise TimeoutError('Residual model processes or open port')

    def release_evidence(self,target,context,identity,before,pulse):
        samples=[];began=self.clock()
        window=[]
        while self.clock()-began<120:
            pulse()
            row=self.resources_reader.sample((p['pid'] for p in (identity or {}).get('processes',[])))
            samples.append(row)
            window=samples[-21:]
            values=[r['memory']['MemAvailable'] for r in window]
            if (len(window)>=21 and window[-1]['observed_at']-window[0]['observed_at']>=20
                    and all(type(v) is int and v>=FLOOR for v in values)
                    and max(values)-min(values)<=2*GIB
                    and before is not None and min(values)>=before.mem_available-2*GIB):break
            time.sleep(1)
        else:raise RuntimeError('No stable 20-second memory recovery window within 120 seconds')
        available=[r['memory']['MemAvailable'] for r in window]
        baseline=before.mem_available if before else None
        restored=baseline is not None and min(available)>=baseline-2*GIB
        old=(identity or {}).get('processes',[])
        exited=all(self.resources_reader.process(p['pid']).get('start_ticks')!=p['start_ticks'] for p in old)
        absent=self.identify(target) is None
        closed=self.port_closed(target.port)
        state=self.docker()['state'] if target.kind=='docker' else self.unit(target.model_key)
        stopped=(not state['Running']) if target.kind=='docker' else state.get('MainPID','0')=='0'
        initial=self.initial_oom if self.initial_oom is not None else samples[0]['oom_kill']
        oom=samples[-1]['oom_kill']-initial if None not in (samples[-1]['oom_kill'],initial) else None
        psi=all(r['pressure_memory'] and all(float(v)<1 for v in re.findall(r'avg10=([0-9.]+)',r['pressure_memory'])) for r in samples)
        after=MemorySnapshot(available[-1],window[-1]['observed_at'],window[-1]['memory']['SwapUsed'])
        evidence=ReleaseEvidence(context.model_key,context.stage_id,context.lease_owner,context.lease_epoch,context.operation_id,
            stopped and absent,exited and absent,exited and absent,closed,0==self.inflight(target),restored,after,
            'clear' if psi else 'unknown',oom,window[-1]['observed_at']-window[0]['observed_at'],len(window),max(available)-min(available),None)
        receipt={'evidence':asdict(evidence),'process_identity':identity,'container_or_unit_state':state,
            'operation_id':context.operation_id,'model_key':target.model_key,
            'process_start_ticks':identity.get('start_ticks') if identity else None,
            'process_exit_confirmed':exited if identity else None,'child_process_exit_confirmed':exited if identity else None,
            'port_closed':closed,'inflight_requests_zero':evidence.inflight_requests_zero,
            'observation_before':identity,'observation_after':{'process_absent':absent,'state':state,'port_closed':closed},
            'memory_after':asdict(after),'swap_before':before.swap_used if before else None,'swap_after':after.swap_used,
            'oom_delta':oom,'memory_sampling_duration':self.clock()-began,
            'scope':'controlled_process_release' if identity else 'initial_absence_baseline_not_a_prior_unload_claim',
            'memory_before':asdict(before) if before else None,'memory_samples':samples,
            'stable_window_start':len(samples)-len(window),'stable_window_samples':len(window),
            'evidence_timestamp':datetime.now(timezone.utc).isoformat(),
            'memory_recovery_rule':'post-window minimum >= pre-load (or adoption) baseline - 2 GiB; range <=2 GiB',
            'verification_result':'candidate_requires_ResourceMonitor_verification'}
        self.write('release-'+target.model_key+'-'+context.operation_id+'.json',receipt)
        return evidence,receipt

    def inspect_release(self,target,context):
        if self.identify(target) or not self.port_closed(target.port):raise RuntimeError('Service still resident')
        base=self.resources()
        evidence,_=self.release_evidence(target,context,None,base,lambda:None)
        return evidence

    def inference_key(self,key,context):
        return (key,context.stage_id)

    def component_execution_valid(self,target,loaders,ancestors,required):
        names={Path(v).name for item in loaders for v in item['inputs'].values() if isinstance(v,str)}
        return (len(loaders)==(3 if target.model_key=='zimage_turbo' else 5) and required<=names
                and all(v['node_id'] in ancestors and not v['cached'] for v in loaders))

    def infer(self,target,payload,pulse,*,context):
        key=target.model_key
        budget=self.inference_key(key,context)
        if budget in self.executed:raise RuntimeError('Automatic generation retry forbidden')
        self.executed[budget]=True
        label=key+'-'+context.stage_id
        self.write('request-'+label+'.json',payload)
        began=self.clock()
        if key=='qwen_coder_16k':
            pulse();self.check_memory()
            result=self.request(8001,'/v1/chat/completions',body=payload,timeout=120)
            self.write('response-'+label+'.json',result)
            text=result['choices'][0]['message']['content']
            if result['choices'][0]['finish_reason']!='stop' or not text.strip():raise RuntimeError('Qwen response empty or incomplete')
            self.command(['docker','logs','--since',str(int(self.since[key])),'--tail','1200',CID])
            (self.out/(label+'-service.log')).write_text(self.commands[-1]['stdout']+self.commands[-1]['stderr'],encoding='utf-8')
            return {'artifact_verified':True,'components_verified':True,'text':text,'marker_match':text.strip()=='OGF_C2_OK',
                    'usage':result['usage'],'seconds':self.clock()-began}
        submitted=self.request(target.port,'/prompt',body=payload)
        self.write('submission-'+key+'.json',submitted)
        if submitted.get('node_errors') or not submitted.get('prompt_id'):raise RuntimeError('Workflow submission rejected')
        pid=submitted['prompt_id'];deadline=self.clock()+1800
        try:
            while self.clock()<deadline:
                pulse();self.check_memory()
                if self.clock()-self.last_gpu>=5:
                    self.last_gpu=self.clock()
                    try:gpu=self.command(['nvidia-smi','--query-gpu=utilization.gpu,memory.used,memory.total','--format=csv,noheader,nounits'],timeout=3)
                    except Exception as error:gpu='UNKNOWN: '+str(error)
                    with (self.out/'gpu.jsonl').open('a') as stream:stream.write(json.dumps({'at':self.clock(),'model_key':key,'raw':gpu})+'\n')
                history=self.request(target.port,'/history/'+pid)
                if pid in history:break
                time.sleep(1)
            else:raise TimeoutError('Workflow generation timeout')
        except Exception:
            # Only the single owned Comfy queue; no retry or success claim for cancellation.
            try:
                pulse()
                self.write('interrupt-'+key+'.json',{'response':self.request(target.port,'/interrupt',body={})})
            except Exception as error:self.write('interrupt-'+key+'.json',{'error':str(error)})
            raise
        value=history[pid];self.write('history-'+key+'.json',value)
        if value['status']['status_str']!='success' or not value['status']['completed']:raise RuntimeError('Workflow execution failed')
        outputs=[]
        for node in value['outputs'].values():
            for items in node.values():
                if isinstance(items,list):
                    outputs.extend(x for x in items if isinstance(x,dict) and 'filename' in x and x.get('type')=='output')
        paths=[];base=ROOTS[key]/'generated'
        for item in outputs:
            path=(base/item.get('subfolder','')/item['filename']).resolve()
            if not path.is_relative_to(base.resolve()) or not path.is_file():raise RuntimeError('Unsafe/missing generated output')
            if path.suffix.lower() in {'.png','.mp4'}:paths.append(path)
        wanted='.png' if key=='zimage_turbo' else '.mp4'
        files=[p for p in paths if p.suffix.lower()==wanted]
        if len(files)!=1:raise RuntimeError('Expected one real '+wanted+' artifact')
        data=files[0].read_bytes();artifact=self.out/(key+wanted)
        with artifact.open('xb') as stream:stream.write(data)
        media=self.validate_media(artifact,key)
        graph=payload['prompt'];cached=[]
        for event in value['status'].get('messages',[]):
            if event[0]=='execution_cached':cached+=event[1].get('nodes',[])
        loader_types={'UNETLoader','CLIPLoader','VAELoader','LoraLoaderModelOnly'}
        loaders=[{'node_id':n,'class_type':v['class_type'],'inputs':v['inputs'],'cached':n in cached} for n,v in graph.items() if v['class_type'] in loader_types]
        ancestors=set()
        def visit(node):
            if node in ancestors:return
            ancestors.add(node)
            for value in graph[node]['inputs'].values():
                if isinstance(value,list) and len(value)==2 and isinstance(value[0],str) and value[0] in graph:visit(value[0])
        for node,value in graph.items():
            if value['class_type'] in {'SaveImage','SaveVideo'}:visit(node)
        expected_count=3 if key=='zimage_turbo' else 5
        names={Path(v).name for item in loaders for v in item['inputs'].values() if isinstance(v,str)}
        required={c.artifact_name for c in candidate_registry().get(key).components}
        components=self.component_execution_valid(target,loaders,ancestors,required)
        logs=self.command(['journalctl','--user','-u',UNITS[key],'--since','@'+str(int(self.since[key])),'--no-pager','-n','8000'])
        (self.out/(key+'-service.log')).write_text(logs,encoding='utf-8')
        return {'artifact_verified':True,'components_verified':components,'component_execution':loaders,
            'path':str(artifact),'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data),
            'seconds':self.clock()-began,'media':media,'fresh_process':self.identify(target),
            'proof':'successful fresh-process graph, uncached required loaders, exact frozen inputs, service log'}

    def validate_media(self,path,key):
        if key=='zimage_turbo':
            code="from PIL import Image,ImageStat;import sys,json;im=Image.open(sys.argv[1]);im.load();assert im.format=='PNG' and im.size==(512,512);assert max(ImageStat.Stat(im.convert('RGB')).stddev)>1;print(json.dumps({'size':im.size,'format':im.format}))"
            return json.loads(self.command([str(ROOTS[key]/'venv/bin/python'),'-c',code,str(path)]))
        probe=json.loads(self.command(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
            '-show_entries','stream=width,height,nb_read_frames,r_frame_rate,duration','-of','json',str(path)]))
        video=probe['streams'][0]
        if (video['width'],video['height'])!=(320,320) or int(video['nb_read_frames'])!=22:raise RuntimeError('Video dimensions/frame count mismatch')
        if abs(float(video.get('duration',22/24))-22/24)>1/24:raise RuntimeError('Video duration mismatch')
        self.command(['ffmpeg','-v','error','-i',str(path),'-f','null','-'],timeout=30)
        for index in [0,11,21]:
            frame=self.out/('h3-frame-'+str(index)+'.png')
            self.command(['ffmpeg','-v','error','-i',str(path),'-vf',f'select=eq(n\\,{index})','-frames:v','1',str(frame)],timeout=30)
        code="from PIL import Image,ImageStat;import sys,json;stats=[ImageStat.Stat(Image.open(p).convert('RGB')) for p in sys.argv[1:]];assert all(max(s.stddev)>1 for s in stats);print(json.dumps([{'mean':s.mean,'stddev':s.stddev} for s in stats]))"
        probe['decoded_frame_statistics']=json.loads(self.command([str(ROOTS[key]/'venv/bin/python'),'-c',code,
            *[str(self.out/('h3-frame-'+str(i)+'.png')) for i in (0,11,21)]]))
        return probe

    def start_sampling(self):
        def sample():
            reader=HostResourceObserver(clock=self.clock);first_oom=None
            with (self.out/'memory.jsonl').open('x',encoding='utf-8',buffering=1) as stream:
                while not self.stop_event.is_set():
                    began=self.clock();row=reader.sample(self.sample_pids())
                    self.decorate_sample(row)
                    if first_oom is None:first_oom=row['oom_kill']
                    if self.initial_oom is None:self.initial_oom=first_oom
                    row['timestamp_utc']=datetime.now(timezone.utc).isoformat()
                    row['phase']=self.phase
                    with self._lock:self.observations.append(row)
                    stream.write(json.dumps(row)+'\n')
                    self.observe_memory(row)
                    self.stop_event.wait(max(0,1-(self.clock()-began)))
        self.sampler=threading.Thread(target=sample,daemon=True);self.sampler.start()

    def sample_pids(self):
        return list(self.tracked)

    def decorate_sample(self,row):
        pass

    def close(self):
        self.stop_event.set()
        if self.sampler:self.sampler.join(timeout=5)
        self.write('http-audit.json',self.http)
