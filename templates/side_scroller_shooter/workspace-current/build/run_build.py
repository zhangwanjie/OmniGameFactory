"""Build a frozen candidate into a new output. No historical result is overwritten."""
import argparse,hashlib,json,shutil,subprocess
from pathlib import Path

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);p.add_argument('--toolchain',required=True);a=p.parse_args()
    t=Path(__file__).resolve().parents[1];out=Path(a.output).resolve();tools=Path(a.toolchain).resolve()
    sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    canonical=lambda x:json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
    m=json.loads((t/'manifest.json').read_bytes())
    assert (t/'build/tooling/game-build/package-lock.json').read_bytes()==(tools/'tooling/game-build/package-lock.json').read_bytes(),'Toolchain lock drift'
    files={p.relative_to(t/'game').as_posix():{'bytes':p.stat().st_size,'sha256':sha(p)} for p in (t/'game/src').rglob('*.js')}
    source=hashlib.sha256(canonical(files)).hexdigest();assert source==m['source_sha256'],'Source drift'
    for name,key in [('game-config.json','config_sha256'),('asset-manifest.json','asset_manifest_sha256')]:assert sha(t/'game/config'/name)==m[key],'Config drift'
    out.mkdir(parents=True,exist_ok=False);shutil.copytree(t/'game/src',out/'src')
    (out/'harness-source.json').write_bytes(canonical({'files':files,'tree_sha256':source,'version':m['template_version']}))
    subprocess.run(['node',str(t/'build/compile.mjs'),str(tools),str(t/'game')],cwd=out,check=True,timeout=75)
    print(json.dumps({'built':True,'source_sha256':source,'formal_assets_bound':False}))

if __name__=='__main__':main()
