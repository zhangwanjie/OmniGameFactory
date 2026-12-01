"""Observational progress for the existing browser gate; never changes its assertions."""
import ast
import copy
import json
import os
from pathlib import Path
import re

from .registry import atomic, now
from .workspace_activity import identity

SCHEMA = 'ogf-gameplay-progress-1'
CASE_NAMES = {
    'SSS-BOOT-001': '游戏启动与素材加载',
    'SSS-INPUT-002': '左右移动、松键停止与对向按键',
    'SSS-JUMP-003': '跳跃与动作显示',
    'SSS-SHOOT-004': '左右射击、子弹速度与重力',
    'SSS-COMBAT-005': '敌人命中、击杀与得分',
    'SSS-DAMAGE-006': '玩家受伤、生命与碰撞',
    'SSS-EXIT-007': '到达出口并胜利',
    'SSS-LOSS-008': '生命耗尽与游戏失败',
    'SSS-RESTART-009': '重新开始',
    'P334-SPRINT-010': '固定冲刺与玩法回归',
}


def instrument_script(script):
    """Decorate the generated runner only. Original template and all checks stay intact."""
    matches = list(re.finditer(r'const ids=(\[[^\n]+\]);', script))
    if len(matches) != 1:
        raise ValueError('Gameplay progress case declaration changed')
    case_ids = ast.literal_eval(matches[0].group(1))
    if (not isinstance(case_ids, list) or len(case_ids) != 10
            or len(set(case_ids)) != len(case_ids) or set(case_ids) != set(CASE_NAMES)):
        raise ValueError('Gameplay progress case profile changed')
    helper = r'''
// Display-only observation. Write failures do not change gameplay assertions/results.
const ogfProgress={schema:'ogf-gameplay-progress-1',browser_run_id:contract.browser_run_id,
  source_sha256:contract.source_sha256,status:'RUNNING',created_at:new Date().toISOString(),
  cases:ids.map(id=>({case_id:id,name:OGF_CASE_NAMES[id],status:'PENDING',started_at:null,finished_at:null,error:null}))};
async function ogfWriteProgress(){
  try{
    ogfProgress.updated_at=new Date().toISOString();
    const temp=output+'/.gameplay-progress.tmp';
    await fs.writeFile(temp,JSON.stringify(ogfProgress));
    await fs.rename(temp,output+'/gameplay-progress.json');
  }catch(error){process.stderr.write('OGF_PROGRESS_WRITE_ERROR: '+String(error.message)+'\n');}
}
async function ogfCaseProgress(id,status,item){
  const row=ogfProgress.cases.find(x=>x.case_id===id);
  row.status=status;
  if(status==='RUNNING')row.started_at=new Date().toISOString();
  else{row.finished_at=item.finished_at;row.error=item.error??null;}
  await ogfWriteProgress();
}
async function ogfFinishProgress(){
  ogfProgress.status=result.tests_passed?'COMPLETED':'FAILED';
  ogfProgress.error=result.error??null;
  for(const row of ogfProgress.cases){
    if(row.status==='PENDING')row.status='NOT_RUN';
    else if(row.status==='RUNNING')row.status='INTERRUPTED';
  }
  await ogfWriteProgress();
}
await ogfWriteProgress();
'''.replace('OGF_CASE_NAMES', json.dumps(CASE_NAMES, ensure_ascii=False))
    script = script[:matches[0].end()]+helper+script[matches[0].end():]
    edits = [
        ('for(const id of ids){', "for(const id of ids){\n    await ogfCaseProgress(id,'RUNNING');"),
        ('finally{item.finished_at=new Date().toISOString();result.cases.push(item);}',
         "finally{item.finished_at=new Date().toISOString();result.cases.push(item);"
         "await ogfCaseProgress(id,item.status==='passed'?'COMPLETED':'FAILED',item);}"),
        ('result.finished_at=new Date().toISOString();result.artifacts=[];',
         'await ogfFinishProgress();\n  result.finished_at=new Date().toISOString();result.artifacts=[];'),
    ]
    for old, new in edits:
        if script.count(old) != 1:
            raise ValueError('Gameplay progress observation anchor changed')
        script = script.replace(old, new)
    return script, case_ids


def initialize_progress(report, case_ids, contract):
    """Each report is a new candidate directory, never a historical report."""
    owner = {'browser_run_id': contract['browser_run_id'], 'pid': os.getpid(),
             'start_ticks': identity(os.getpid())}
    atomic(report/'progress-owner.json', owner)
    atomic(report/'gameplay-progress.json', {
        'schema': SCHEMA, 'browser_run_id': contract['browser_run_id'],
        'source_sha256': contract['source_sha256'], 'status': 'QUEUED',
        'created_at': now(), 'updated_at': now(),
        'cases': [{'case_id': cid, 'name': CASE_NAMES[cid], 'status': 'PENDING',
                   'started_at': None, 'finished_at': None, 'error': None} for cid in case_ids]})


def read_progress(report, ticket):
    """Read-only projection. Never infer a historical pass from a task's overall status."""
    report = Path(report)
    path = report/'gameplay-progress.json'
    if not path.is_file():
        return None
    try:
        if path.is_symlink() or path.stat().st_size > 256*1024:
            raise ValueError('Invalid progress file')
        value = json.loads(path.read_bytes())
        contract = json.loads((report/'input-contract.json').read_bytes())
        owner = json.loads((report/'progress-owner.json').read_bytes())
        if (value.get('schema') != SCHEMA or value['browser_run_id'] != contract['browser_run_id']
                or owner['browser_run_id'] != contract['browser_run_id']
                or value['source_sha256'] != contract['source_sha256']
                or len(value['cases']) != 10
                or {row['case_id'] for row in value['cases']} != set(CASE_NAMES)):
            raise ValueError('Progress source binding mismatch')
        result = copy.deepcopy(value)
        valid_states = {'PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'NOT_RUN', 'INTERRUPTED'}
        for row in result['cases']:
            if row['status'] not in valid_states:
                raise ValueError('Invalid case status')
            row['name'] = CASE_NAMES[row['case_id']]
        alive = owner.get('start_ticks') is not None and identity(owner['pid']) == owner['start_ticks']
        stopped = ticket.get('status') not in ('RUNNING', 'QUEUED') or not alive
        if stopped:
            for row in result['cases']:
                if row['status'] == 'RUNNING':
                    row.update(status='INTERRUPTED', error=ticket.get('error') or '测试执行已中断')
                elif row['status'] == 'PENDING':
                    row['status'] = 'NOT_RUN'
            if result['status'] in ('RUNNING', 'QUEUED'):
                result.update(status='INTERRUPTED', error=ticket.get('error') or '测试执行已结束，未取得完整结果')
        return result
    except (OSError, ValueError, KeyError, TypeError):
        return {'schema': SCHEMA, 'status': 'UNAVAILABLE', 'cases': [],
                'error': '逐项测试进度证据缺失或来源不一致；未推测测试结果'}
