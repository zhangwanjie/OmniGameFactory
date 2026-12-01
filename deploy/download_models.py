"""User-invoked model downloads; never called automatically by OGF."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app import deployment as d

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model',choices=['qwen','zimage','h3'])
    parser.add_argument('--revision',required=True,help='Repository revision selected by the installer, not a per-file revision')
    args=parser.parse_args()
    from modelscope.hub.snapshot_download import snapshot_download
    if args.model=='qwen':
        repository='Qwen/Qwen3-Coder-30B-A3B-Instruct-FP8';destination=d.path('models')/'qwen-coder-16k';patterns=None
    else:
        key='zimage_turbo' if args.model=='zimage' else 'h3_ref2va_int8'
        rows=[x for x in json.loads((ROOT/'configs/model-files.json').read_text())['files'] if x['model_key']==key]
        repository=rows[0]['repository'];destination=d.service_roots()[key]/'modelscope-repo'
        patterns=[x['relative_path'] for x in rows]
    destination.mkdir(parents=True,exist_ok=True)
    disk=shutil.disk_usage(destination)
    if disk.free/disk.total<0.2:raise RuntimeError('Less than 20% free disk space before download')
    snapshot_download(repository,revision=args.revision,local_dir=str(destination),allow_patterns=patterns)
    receipt={'repository':repository,'revision':args.revision,'allow_patterns':patterns,
             'note':'Download only; setup.py register independently hashes files before use.'}
    (destination/'OGF_DOWNLOAD_SOURCE.json').write_text(json.dumps(receipt,indent=2)+'\n')
