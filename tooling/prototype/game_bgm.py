"""Host-owned shared template music, selected once per isolated assembly."""
import json
from pathlib import Path
import secrets
import shutil
from app.prototype.registry import atomic,sha

LIBRARY=Path(__file__).resolve().parents[2]/'templates/shared/bgm'

def attach_bgm(candidate,*,library=None,choose=None):
    root=Path(candidate);library=Path(library or LIBRARY)
    receipt=root/'BGM_SELECTION.json';dest=root/'assets/bgm'
    if receipt.exists():
        old=json.loads(receipt.read_bytes())
        for name,value in old['files'].items():
            if sha(dest/name)!=value:raise ValueError('BGM candidate files changed')
        return old
    if not (library/'manifest.json').is_file():
        value={'schema':'ogf-template-bgm-selection-1','enabled':False,'reason':'No redistributable BGM supplied','files':{}}
        atomic(receipt,value);return value
    manifest=json.loads((library/'manifest.json').read_bytes())
    if manifest.get('schema')!='ogf-template-bgm-1' or not manifest.get('tracks'):raise ValueError('Invalid BGM library')
    names=set()
    for track in manifest['tracks']:
        name=track['file']
        if Path(name).name!=name or not name.endswith('.mp3') or name in names:raise ValueError('Invalid BGM track')
        names.add(name);p=library/name
        if p.stat().st_size!=track['bytes'] or sha(p)!=track['sha256']:raise ValueError('BGM source changed')
    selected=(choose or secrets.choice)(manifest['tracks'])
    if selected not in manifest['tracks']:raise ValueError('Unknown music selection')
    dest.mkdir(parents=True,exist_ok=False)
    shutil.copyfile(library/selected['file'],dest/'track.mp3')
    shutil.copyfile(library/'playback.js',dest/'playback.js')
    html=root/'public/index.html';text=html.read_text(encoding='utf8')
    if text.count('</body>')!=1:raise ValueError('Game HTML body changed')
    text=text.replace('</body>','<script src="./assets/bgm/playback.js" defer></script>\n</body>')
    html.write_text(text,encoding='utf8')
    value={'schema':'ogf-template-bgm-selection-1','track':selected,'selection_policy':'random_once_per_game_assembly',
           'volume':0.25,'loop':True,'start':'first_user_gesture',
           'files':{n:sha(dest/n) for n in ('track.mp3','playback.js')}}
    atomic(receipt,value);atomic(dest/'selection.json',value)
    return value
