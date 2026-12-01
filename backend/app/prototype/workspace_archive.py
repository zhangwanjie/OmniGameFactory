"""Passive per-flow evidence recorder. Never queues jobs or calls model services."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import shutil
import threading
import time
from uuid import uuid4
import zipfile

FLOW = re.compile(r'flow_[0-9a-f]{32}')
OWNED = re.compile(r'(trial|batch|discussion)_[0-9a-f]{32}')
STEPS = ['requirements','design','images','image_review','actions','action_review','assembly','validation','delivery']
SECRET_KEYS = {'authorization','api_key','password','access_token','refresh_token','client_secret','private_key'}

def encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')

def write_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name('.'+path.name+'.'+uuid4().hex+'.tmp')
    try:
        with tmp.open('xb') as handle:handle.write(encoded(value));handle.flush();os.fsync(handle.fileno())
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)

def file_sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def contains_secret(value):
    if isinstance(value,dict):
        return any((k.lower() in SECRET_KEYS and isinstance(v,str) and bool(v.strip())) or contains_secret(v) for k,v in value.items())
    return isinstance(value,list) and any(contains_secret(v) for v in value)

class FlowArchive:
    def __init__(self,runtime,queue=None,root=None):
        self.runtime=Path(runtime).resolve()
        self.queue=Path(queue or __import__('app.deployment',fromlist=['path']).path('data')/'queue').resolve()
        self.root=Path(root or self.queue.parent/'flow-archives').resolve()
        if self.root.is_relative_to(self.queue):raise ValueError('Archive must be outside the reset workspace')
        self.root.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.stop=threading.Event();self.cache={};self.last_check={}

    @contextmanager
    def exclusive(self):
        # Shared with the reset barrier in the existing worker process.
        with self.lock:
            try:import fcntl
            except ImportError:
                yield;return
            with (self.root/'archive.lock').open('a') as handle:
                fcntl.flock(handle,fcntl.LOCK_EX)
                try:yield
                finally:fcntl.flock(handle,fcntl.LOCK_UN)

    def record_revision(self,flow):
        with self.exclusive():
            folder=self.folder(flow['flow_id']);path=folder/'revisions'/f"{flow['revision']:08d}.json"
            if path.exists():
                if json.loads(path.read_bytes())!=flow:raise ValueError('Recorded revision changed')
            else:write_json(path,flow)

    def seal_for_reset(self,flow):
        folder=self.folder(flow['flow_id']);seal=folder/'RESET_PRESERVATION.json'
        if seal.exists():return
        manifest=self.capture(flow,origin='reset_before_delete')
        if manifest['deferred']:raise ValueError('流程归档尚未完整保存，暂不删除工作区文件')
        with self.exclusive():write_json(seal,{'flow_id':flow['flow_id'],'at':time.time(),'preserved':True,'manifest_sha256':file_sha(folder/'manifest.json')})

    def folder(self,fid):
        if not isinstance(fid,str) or not FLOW.fullmatch(fid):raise ValueError('Invalid flow ID')
        p=self.root/fid
        if p.is_symlink():raise ValueError('Archive symlink forbidden')
        return p

    def failure(self,error):
        value={'at':time.time(),'error':type(error).__name__+': '+str(error)}
        write_json(self.root/'errors'/(uuid4().hex+'.json'),value)
        write_json(self.root/'RECORDER_ERROR.json',value)

    def begin_request(self,url,body):
        request=json.loads(body)
        if not isinstance(request,dict):raise ValueError('Invalid flow request')
        key='request_'+uuid4().hex
        write_json(self.root/'pending'/f'{key}.json',{'record_id':key,'submitted_at':time.time(),'url':url,'request':request,'request_body_utf8':body.decode('utf-8'),'request_body_sha256':hashlib.sha256(body).hexdigest(),'result':'PENDING_RESPONSE'})
        return key

    def finish_request(self,key,status,body):
        with self.lock:
            pending=self.root/'pending'/f'{key}.json';record=json.loads(pending.read_bytes())
            try:value=json.loads(body)
            except (ValueError,UnicodeError):value={'response_not_json':True}
            record.update(http_status=status,response=value,received_at=time.time(),result='RESPONDED')
            flow=value.get('flow') if isinstance(value,dict) else None
            url_fid=record['url'].rsplit('/',1)[-1]
            fid=url_fid if FLOW.fullmatch(url_fid) else flow.get('flow_id') if isinstance(flow,dict) else ''
            if not FLOW.fullmatch(fid):write_json(pending,record);return
            write_json(self.folder(fid)/'requests'/f'{key}.json',record)
            pending.unlink()
            # The exact initial response establishes coverage from flow creation.
            if isinstance(flow,dict):self.capture(flow,origin='gateway_response')

    def _store(self,path):
        stat=path.stat();cache_key=str(path);fingerprint=(stat.st_mtime_ns,stat.st_ctime_ns,stat.st_size)
        previous=self.cache.get(cache_key)
        if previous and previous[0]==fingerprint and (self.root/'objects'/previous[1]).is_file():return previous[1],stat.st_size
        if path.is_symlink():raise ValueError('Evidence symlink forbidden')
        if shutil.disk_usage(self.root).free < stat.st_size+1024**3:raise OSError('Archive disk headroom below 1 GiB')
        tmp=self.root/('object-'+uuid4().hex+'.tmp');h=hashlib.sha256()
        try:
            with path.open('rb') as src,tmp.open('xb') as dest:
                for chunk in iter(lambda:src.read(1024*1024),b''):h.update(chunk);dest.write(chunk)
                dest.flush();os.fsync(dest.fileno())
            after=path.stat()
            if fingerprint!=(after.st_mtime_ns,after.st_ctime_ns,after.st_size):return None
            sha=h.hexdigest();obj=self.root/'objects'/sha;obj.parent.mkdir(exist_ok=True)
            if obj.exists():tmp.unlink()
            else:os.replace(tmp,obj)
            self.cache[cache_key]=(fingerprint,sha)
            return sha,stat.st_size
        finally:tmp.unlink(missing_ok=True)

    def _sources(self):
        patterns=['tooling/prototype/**/*.py','tooling/agent-workspace/*.py','tooling/agent-workspace/*.js','tooling/agent-workspace/*.css','tooling/agent-workspace/index.html','tooling/image-pipeline-lab/*.py','tooling/image-pipeline-lab/*.js','backend/app/prototype/**/*.py','backend/app/prototype/**/*.json','backend/app/services/**/*.py','backend/app/managers/**/*.py','backend/app/harness/**/*.py','backend/app/planning/**/*.py','backend/app/planning/**/*.json','tooling/model-lifecycle/**/*.py','tooling/model-lifecycle/**/*.json','deploy/*.py','configs/workflows/*.json','configs/seed/*.json','tooling/game-build/**/*.py','tooling/game-build/**/*.mjs','tooling/browser-test/**/*.py','tooling/browser-test/**/*.mjs','prompt_templates/**/*.json','prompt_templates/**/*.md','prompt_templates/**/*.txt']
        result=set()
        for pattern in patterns:result.update(p for p in self.runtime.glob(pattern) if p.is_file() and not p.name.startswith('test_'))
        for name in ['requirements.txt','backend/app/deployment.py','configs/example.json','configs/model-files.json','configs/qwen-launch.json','configs/browser-image-source.json','backend/app/core/config.py','backend/app/harness/runtime_tokenizer.py','backend/app/managers/model_manager.py','backend/app/managers/model_lifecycle.py','backend/app/services/model_registry.py','backend/app/services/resource_monitor.py','backend/app/services/lifecycle_adapters.py']:
            if (self.runtime/name).is_file():result.add(self.runtime/name)
        return [('source/'+p.relative_to(self.runtime).as_posix(),p) for p in sorted(result)]

    def capture(self,flow,origin='observer'):
        with self.exclusive():
            fid=flow['flow_id'];folder=self.folder(fid);manifest_path=folder/'manifest.json'
            old=json.loads(manifest_path.read_bytes()) if manifest_path.exists() else None
            if (folder/'RESET_PRESERVATION.json').exists() and old:return old
            state=json.loads(encoded(flow));state.pop('tasks',None)
            # Enriched HTTP projection is not a substitute for the persisted state.
            state_path=self.queue/'workspace-flows'/fid/'state.json'
            if state_path.is_file():state=json.loads(state_path.read_bytes())
            if state['flow_id']!=fid:raise ValueError('Flow identity conflict')
            for pending in (self.root/'pending').glob('*.json'):
                record=json.loads(pending.read_bytes());rid=record.get('request',{}).get('request_id')
                if record.get('url','').endswith('/'+fid) or (rid and (rid in state.get('requests',{}) or rid==state.get('create_request_id'))):
                    target=folder/'requests'/pending.name
                    if not target.exists():write_json(target,record)
            manifest=old or {'schema':'ogf-flow-archive-1','capture_mode':'observational_file_checkpoints_with_exact_flow_revisions','flow_id':fid,'first_observed_at':time.time(),'coverage_from_start':(state.get('step')=='requirements' and state.get('revision',0)==0) or (folder/'revisions/00000000.json').is_file(),'files':{},'versions':{},'sequence':0,'exclusions':[],'retained_after_reset':True,'environment':{'python':sys.version,'platform':sys.platform+' '+str(getattr(os,'uname',lambda:())()),'runtime_path':str(self.runtime)}}
            sources=self._sources() if time.time()-self.last_check.get(fid,0)>30 else []
            if sources:self.last_check[fid]=time.time()
            sources += [('flow/state.json',state_path)] if state_path.exists() else []
            for label,p in [('worker_STARTUP.json',self.queue/'STARTUP.json'),('worker_PROCESS.json',self.queue.parent/'PROCESS.json'),('gateway_PROCESS.json',self.runtime/'prototype/agent-workspace-18074/PROCESS.json')]:
                if p.is_file():sources.append(('runtime/'+label,p))
            reset_journal=self.queue/'workspace-flows/reset-journal.json'
            if reset_journal.exists() and json.loads(reset_journal.read_bytes()).get('flow_id')==fid:sources.append(('runtime/reset-journal.json',reset_journal))
            deferred=[]
            for name in state.get('owned_roots',[]):
                if not OWNED.fullmatch(name):raise ValueError('Unregistered evidence root')
                base=self.queue/name
                if base.is_symlink() or not base.resolve().is_relative_to(self.queue):raise ValueError('Unsafe evidence root')
                ticket=base/'ticket.json'
                if not ticket.exists():deferred.append(name+'/ticket.json');continue
                if json.loads(ticket.read_bytes()).get('workspace_flow_id')!=fid:raise ValueError('Foreign task in archive')
                for path in sorted(base.rglob('*')):
                    if path.is_symlink():deferred.append(path.relative_to(self.queue).as_posix()+' (symlink)');continue
                    if path.is_file():sources.append(('tasks/'+path.relative_to(self.queue).as_posix(),path))
            changes={};excluded={x['path']:x for x in manifest['exclusions']}
            for logical,path in sources:
                if path.name.startswith('.') or path.suffix in ('.tmp','.lock','.pyc') or any(x in path.parts for x in ('__pycache__','node_modules','.venv','.git')):continue
                if path.suffix.lower() in ('.env','.pem','.key','.sqlite','.sqlite3','.db','.safetensors','.gguf','.pt','.pth','.ckpt') or path.name.lower() in ('credentials.json','auth.json'):
                    excluded[logical]={'path':logical,'reason':'credentials, database or model weights excluded'};continue
                try:
                    if path.suffix=='.json' and path.stat().st_size<16*1024*1024 and contains_secret(json.loads(path.read_bytes())):
                        excluded[logical]={'path':logical,'reason':'credential-bearing JSON excluded'};continue
                    stored=self._store(path)
                    if stored is None:deferred.append(logical);continue
                    sha,size=stored;record={'sha256':sha,'bytes':size}
                    if manifest['files'].get(logical)!=record:
                        manifest['files'][logical]=record
                        versions=manifest['versions'].setdefault(logical,[])
                        if not versions or versions[-1]['sha256']!=sha:versions.append({**record,'observed_at':time.time()})
                        changes[logical]=record
                except (OSError,ValueError) as error:deferred.append(logical+' ('+type(error).__name__+')')
            manifest['exclusions']=list(excluded.values())
            complete=state.get('status')=='COMPLETED' and not deferred
            summary={k:state.get(k) for k in ('revision','step','status','error','created_at','updated_at')}
            if old and not changes and manifest.get('flow')==summary and manifest.get('deferred')==deferred:return manifest
            manifest['sequence']+=1;manifest.update(flow=summary,updated_at=time.time(),deferred=deferred,terminal=state.get('status') in ('COMPLETED','FAILED','REJECTED','OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED'),collection_complete=complete)
            observation={'sequence':manifest['sequence'],'at':time.time(),'origin':origin,'state':state,'changed_files':changes,'deferred':deferred}
            write_json(folder/'observations'/f"{manifest['sequence']:08d}.json",observation)
            write_json(manifest_path,manifest)
            return manifest

    def tick(self):
        pointer=self.queue/'workspace-flows/current.json'
        if not pointer.exists():return
        fid=json.loads(pointer.read_bytes())['flow_id'];self.folder(fid)
        path=self.queue/'workspace-flows'/fid/'state.json'
        if path.exists():self.capture(json.loads(path.read_bytes()))

    def run(self):
        # A single app process owns recording, independently of all model leases.
        import fcntl
        with (self.root/'recorder.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            while not self.stop.is_set():
                try:
                    self.tick();(self.root/'RECORDER_ERROR.json').unlink(missing_ok=True)
                except Exception as error:self.failure(error)
                self.stop.wait(2)

    def listing(self):
        with self.exclusive():
            items=[]
            for path in sorted(self.root.glob('flow_*/manifest.json'),reverse=True):
                m=json.loads(path.read_bytes());items.append({k:m.get(k) for k in ('flow_id','flow','first_observed_at','updated_at','coverage_from_start','collection_complete','retained_after_reset','deferred','exclusions')})
            items.sort(key=lambda x:x.get('updated_at',0),reverse=True)
            error=self.root/'RECORDER_ERROR.json'
            return {'archives':items,'recording_error':json.loads(error.read_bytes()) if error.exists() else None}

    def request_index(self,manifest):
        result=[]
        for name,record in manifest['files'].items():
            if not name.startswith('tasks/') or not name.endswith('.json') or record['bytes']>16*1024*1024:continue
            try:value=json.loads((self.root/'objects'/record['sha256']).read_bytes())
            except ValueError:continue
            payload=value
            if isinstance(value,dict):
                for key in ('payload','request'):
                    if isinstance(value.get(key),dict) and isinstance(value[key].get('messages'),list):payload=value[key];break
            if not isinstance(payload,dict):continue
            item={'path':'files/'+name,'sha256':record['sha256']}
            if isinstance(payload.get('messages'),list):
                item.update(kind='qwen_messages',model=payload.get('model'),sampling={k:payload[k] for k in ('temperature','top_p','top_k','repetition_penalty','seed','max_tokens') if k in payload})
            elif name.endswith('h3-request.json'):item['kind']='h3_workflow'
            elif isinstance(payload.get('images'),list) and any(isinstance(i,dict) and 'positive_prompt' in i for i in payload['images']):item['kind']='effective_image_prompts'
            else:continue
            result.append(item)
        return result

    def readable_report(self,manifest,index):
        def block(text):return ''.join('    '+line+'\n' for line in str(text).splitlines())
        state_path=manifest['files'].get('flow/state.json');state=json.loads((self.root/'objects'/state_path['sha256']).read_bytes()) if state_path else {}
        lines=['# 流程执行记录', '', '流程：'+manifest['flow_id'], '状态：'+str(manifest['flow']), '',
               '## 用户需求', '', block(state.get('brief_text','尚未提交')), '## 已确认方案', '', block(state.get('approved_brief','尚未确认')), '## Agent 发言', '']
        for i,turn in enumerate((state.get('discussion') or {}).get('turns',[]),1):
            lines.extend(['### '+str(i)+'. '+str(turn.get('role')), '', block(turn.get('text','')), '建议：', '', block(turn.get('suggestion',''))])
        lines.extend(['## 模型消息、提示词与工作流索引', ''])
        for item in index:lines.append('- '+item['kind']+'：'+item['path']+'；SHA256='+item['sha256'])
        lines.extend(['', '所有用户操作见 user_requests/，精确流程修订见 revisions/，文件检查点见 timeline/。',
                      '此记录不自动执行模型，也不将失败或未知结果标成成功。',
                      '记录覆盖：'+('从流程开始记录。' if manifest['coverage_from_start'] else '接入前已开始，未观察到的早期时间线无法补造。')])
        return '\n'.join(lines)

    def export(self,fid):
        with self.exclusive():
            folder=self.folder(fid);path=folder/'manifest.json'
            if not path.is_file():raise ValueError('流程记录尚未生成')
            m=json.loads(path.read_bytes());requests=sorted((folder/'requests').glob('*.json'))
            revisions=sorted((folder/'revisions').glob('*.json'))
            reset_seal=folder/'RESET_PRESERVATION.json'
            signature=hashlib.sha256(b'ogf-portable-flow-2|'+path.read_bytes()+b''.join(p.read_bytes() for p in requests+revisions)+(reset_seal.read_bytes() if reset_seal.exists() else b'')).hexdigest()
            dest=self.root/'exports'/fid/(signature+'.zip')
            if dest.is_file():
                receipt=dest.with_suffix('.sha256')
                if not receipt.exists() or file_sha(dest)!=receipt.read_text().strip():raise ValueError('Export ZIP SHA conflict')
                return dest
            dest.parent.mkdir(parents=True,exist_ok=True);tmp=dest.with_suffix('.zip.tmp');sums=[]
            def add(z,name,raw=None,source=None):
                if source is not None:z.write(source,name);sha=file_sha(source)
                else:z.writestr(name,raw);sha=hashlib.sha256(raw).hexdigest()
                sums.append(sha+'  '+name)
            try:
                with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
                    add(z,'manifest.json',path.read_bytes())
                    for p in sorted((folder/'observations').glob('*.json')):add(z,'timeline/'+p.name,p.read_bytes())
                    for p in requests:add(z,'user_requests/'+p.name,p.read_bytes())
                    for p in revisions:add(z,'revisions/'+p.name,p.read_bytes())
                    if (folder/'RESET_PRESERVATION.json').exists():add(z,'RESET_PRESERVATION.json',(folder/'RESET_PRESERVATION.json').read_bytes())
                    latest_shas={v['sha256'] for v in m['files'].values()};history=set()
                    for name,record in m['files'].items():
                        obj=self.root/'objects'/record['sha256']
                        if file_sha(obj)!=record['sha256']:raise ValueError('Archive SHA conflict')
                        add(z,'files/'+name,source=obj)
                        history.update(v['sha256'] for v in m['versions'].get(name,[]) if v['sha256'] not in latest_shas)
                    for sha in sorted(history):
                        obj=self.root/'objects'/sha
                        if file_sha(obj)!=sha:raise ValueError('Historical archive SHA conflict')
                        add(z,'history/'+sha,source=obj)
                    request_index=self.request_index(m)
                    plan={'model_requests':request_index,'schema':'ogf-reproduction-plan-1','flow_id':fid,'steps':STEPS,'state':m['flow'],'coverage_from_start':m['coverage_from_start'],'collection_complete':m['collection_complete'],'automatic_model_execution':False,'model_weights_included':False,'source_snapshot':'disk files; verify runtime/*STARTUP.json for actually loaded hashes','source_files':[k for k in m['files'] if k.startswith('source/')],'note':'Use frozen requests and workflows; remap local paths and provide identical model weights. Same seeds do not guarantee byte-identical GPU outputs.'}
                    add(z,'REPLAY_PLAN.json',encoded(plan))
                    add(z,'FLOW_REPORT.md',self.readable_report(m,request_index).encode('utf-8'))
                    text='# 完整流程复现记录\n\n流程：'+fid+'\n\n当前阶段：'+str(m['flow']['step'])+' / '+str(m['flow']['status'])+'\n\n'+('从流程开始持续记录。' if m['coverage_from_start'] else '接入时流程已开始：早期文件已收集，但未观察到的历史瞬时状态无法补造。')+'\n\n1. 先运行 python VERIFY.py 校验所有文件。\n2. 阅读 manifest.json、timeline/ 和 user_requests/，恢复用户需求、修改与审核顺序。\n3. files/tasks/ 保存讨论、模型消息、实际提示词、响应、Tokenizer、工作流、素材、编译与浏览器证据；files/source/ 保存接入时实现。\n4. 按 REPLAY_PLAN.json 顺序，在目标系统配置相同模型/权重、模板、依赖及采样参数，重新映射本地路径与服务地址。\n5. history/ 保存被后续版本替换的文件，通过 manifest.versions 的 SHA 查找。\n\n本包不自动执行模型、不携带模型权重、账号密码、Token或生产数据库。失败与未知结果原样保留，不等于可以自动重试。同种子与相同参数也不保证逐像素一致。重置当前流程不会删除此归档。\n'
                    add(z,'REPRODUCTION_GUIDE.md',text.encode('utf-8'))
                    verify="from pathlib import Path\nimport hashlib\nr=Path(__file__).resolve().parent\nfor line in (r/'SHA256SUMS').read_text(encoding='utf-8').splitlines():\n h,n=line.split('  ',1);p=(r/n).resolve()\n assert p.is_relative_to(r),n\n d=hashlib.sha256()\n with p.open('rb') as f:\n  for chunk in iter(lambda:f.read(1048576),b''):d.update(chunk)\n assert d.hexdigest()==h,n\nprint('SHA256 verification passed')\n"
                    add(z,'VERIFY.py',verify.encode('utf-8'))
                    z.writestr('SHA256SUMS','\n'.join(sums)+'\n')
                os.replace(tmp,dest);dest.with_suffix('.sha256').write_text(file_sha(dest),encoding='ascii')
            finally:tmp.unlink(missing_ok=True)
            return dest
