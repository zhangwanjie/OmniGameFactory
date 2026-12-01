"""Explicit provisioning operations. Never executed by the application launcher."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app import deployment as d


def command(*argv,**kwargs):
    return subprocess.run([str(x) for x in argv],check=True,**kwargs)


def read_command(*argv):
    return subprocess.check_output([str(x) for x in argv],text=True).strip()


def save(p,v):
    p.parent.mkdir(parents=True,exist_ok=True)
    temporary=p.with_name(p.name+'.tmp')
    temporary.write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n')
    os.replace(temporary,p)


def digest(v):
    return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def launch(key):
    root=d.service_roots()[key]
    port=8188 if key=='zimage_turbo' else 8189
    argv=['systemd-run','--user','--unit='+d.units()[key],'--collect','--property=Restart=no',
          '--property=WorkingDirectory='+str(root/'ComfyUI'),'--setenv=PYTHONUNBUFFERED=1',
          '--setenv=HF_HUB_OFFLINE=1','--setenv=TRANSFORMERS_OFFLINE=1',
          str(root/'venv/bin/python'),str(root/'ComfyUI/main.py'),'--listen','127.0.0.1',
          '--port',str(port),'--disable-auto-launch','--disable-all-custom-nodes','--disable-api-nodes',
          '--input-directory',str(root/'input'),'--output-directory',str(root/'generated'),
          '--user-directory',str(root/'user')]
    if key=='h3_ref2va_int8':
        argv+=['--disable-pinned-memory','--database-url','sqlite:///'+str(root/'user/comfyui.db')]
    return argv


def prepare_services():
    """Fetch code/dependencies, not weights. Start no model services."""
    commit=d.configuration()['comfy_commit']
    for key,root in d.service_roots().items():
        if root.exists():raise RuntimeError('Service directory already exists: '+str(root))
        root.mkdir(parents=True)
        command('git','clone','https://github.com/Comfy-Org/ComfyUI.git',root/'ComfyUI')
        command('git','-C',root/'ComfyUI','checkout','--detach',commit)
        if read_command('git','-C',root/'ComfyUI','rev-parse','HEAD')!=commit:raise RuntimeError('ComfyUI commit mismatch')
        command(sys.executable,'-m','venv',root/'venv')
        pip=root/'venv/bin/python'
        command(pip,'-m','pip','install','torch==2.11.0+cu130','torchvision==0.26.0+cu130','torchaudio==2.11.0+cu130',
                '--index-url','https://download.pytorch.org/whl/cu130')
        command(pip,'-m','pip','install','-r',ROOT/'deploy/requirements'/f'{key}.comfy.txt',
                '-c',ROOT/'deploy/requirements'/f'{key}.observed.txt')
        for n in ('input','generated','user','modelscope-repo'):(root/n).mkdir()
        argv=launch(key)
        start=argv.index(str(root/'venv/bin/python'))
        unit=Path.home()/'.config/systemd/user'/d.units()[key]
        if unit.exists():raise RuntimeError('Refuse to replace an existing user unit: '+str(unit))
        unit.parent.mkdir(parents=True,exist_ok=True)
        unit.write_text('[Unit]\nDescription=OGF dedicated '+key+' executor\n\n[Service]\nType=simple\nRestart=no\nWorkingDirectory='+str(root/'ComfyUI')+
                        '\nEnvironment=PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1\nExecStart='+shlex.join(argv[start:])+'\n')
    command('systemctl','--user','daemon-reload')


def link_models():
    manifest=json.loads((ROOT/'configs/model-files.json').read_text())
    for f in manifest['files']:
        root=d.service_roots()[f['model_key']]
        source=root/'modelscope-repo'/f['relative_path']
        if not source.is_file():raise FileNotFoundError(source)
        # ComfyUI discovers files by leaf filename under a standard model type.
        parts=Path(f['relative_path']).parts
        category=parts[1] if parts[0]=='split_files' else parts[0]
        target=root/'ComfyUI/models'/category/source.name
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.resolve()!=source.resolve():raise RuntimeError('Existing model link differs')
        else:target.symlink_to(source.resolve())


def create_qwen():
    conf=d.configuration()
    model=d.path('models')/'qwen-coder-16k'
    if not (model/'config.json').is_file():raise RuntimeError('Download Qwen repository including tokenizer files first')
    launch_config=json.loads((ROOT/'configs/qwen-launch.json').read_text())
    command('docker','pull',conf['qwen_image'])
    # Creates a new stopped container only. No replacement/removal of an existing name.
    command('docker','create','--name',conf['qwen_container_name'],'--gpus','all','--ipc=host',
            '--restart=no','-p','127.0.0.1:8001:8000',
            '--mount',f'type=bind,src={model},dst=/model,readonly',conf['qwen_image'],*launch_config['command'])


def browser_image():
    source=json.loads((ROOT/'configs/browser-image-source.json').read_text())
    reference=source['registry_reference']
    command('docker','pull','--platform','linux/arm64',reference)
    image_id=read_command('docker','image','inspect','--format','{{.Id}}',reference)
    arch=read_command('docker','image','inspect','--format','{{.Architecture}}',reference)
    if arch!='arm64' or not image_id.startswith('sha256:'):raise RuntimeError('Wrong browser image identity')
    save(ROOT/'tooling/browser-test/image-lock.json',{**source,'reference':image_id,'image_id':image_id})


def register():
    """Bind this machine's actual files and frozen launch configuration. No inference."""
    data=d.path('data');dest=data/'deployment-lock.json'
    if dest.exists():raise RuntimeError('Already registered. Do not overwrite a live model identity lock')
    info=json.loads(read_command('docker','inspect','--type','container',d.configuration()['qwen_container_name']))[0]
    if info['State']['Running']:raise RuntimeError('Registration requires the new Qwen container stopped')
    cmd=info['Config']['Cmd']
    if cmd[cmd.index('--max-model-len')+1]!='16384':raise RuntimeError('Qwen context must be 16384')
    if info['HostConfig']['PortBindings']!={'8000/tcp':[{'HostIp':'127.0.0.1','HostPort':'8001'}]}:raise RuntimeError('Qwen port binding differs')
    q={'id':info['Id'],'name':info['Name'],'image':info['Image'],'image_ref':info['Config']['Image'],
       'cmd':cmd,'entrypoint':info['Config']['Entrypoint'],'ports':info['HostConfig']['PortBindings'],
       'mounts':info['Mounts'],'restart':info['HostConfig']['RestartPolicy']}
    records={'schema':'ogf-local-deployment-lock-1','qwen':q,'services':{},'weights':{},
             'evidence_level':'local_file_and_config_registration','component_execution_verified':False,
             'real_inference_verified':False}
    for key,root in d.service_roots().items():
        if read_command('git','-C',root/'ComfyUI','rev-parse','HEAD')!=d.configuration()['comfy_commit']:raise RuntimeError('ComfyUI source drift')
        if not (root/'venv/bin/python').is_file():raise FileNotFoundError(root/'venv/bin/python')
        unit=json.loads(json.dumps({'launch':launch(key),'workflow_sha256':digest(json.loads((ROOT/'configs/workflows'/f'{key}.json').read_text()))}))
        records['services'][key]=unit;records['weights'][key]=[]
        for row in json.loads((ROOT/'configs/model-files.json').read_text())['files']:
            if row['model_key']!=key:continue
            p=root/'modelscope-repo'/row['relative_path']
            if p.is_symlink() or not p.is_file() or p.stat().st_size!=row['bytes']:raise RuntimeError('Missing/wrong-size weight: '+str(p))
            with p.open('rb') as f:actual=hashlib.file_digest(f,'sha256').hexdigest()
            if actual!=row['sha256']:raise RuntimeError('Weight SHA256 mismatch: '+str(p))
            records['weights'][key].append({'path':str(p),'sha256':actual,'bytes':row['bytes']})
    qdir=d.path('models')/'qwen-coder-16k'
    qweights=sorted(qdir.glob('*.safetensors'))
    if not qweights or not list(qdir.glob('*tokenizer*')):raise RuntimeError('Qwen weights/tokenizer missing')
    records['qwen_weights']=[]
    for p in sorted(qdir.rglob('*')):
        if p.is_file():
            with p.open('rb') as f:h=hashlib.file_digest(f,'sha256').hexdigest()
            stat=p.stat()
            records['qwen_weights'].append({'path':str(p),'sha256':h,'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,'inode':stat.st_ino})
    save(dest,records)
    print('Registered local identities and SHA256; this is not a model execution test.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['prepare-services','link-models','create-qwen','browser-image','register'])
    args=parser.parse_args()
    {'prepare-services':prepare_services,'link-models':link_models,'create-qwen':create_qwen,
     'browser-image':browser_image,'register':register}[args.operation]()
