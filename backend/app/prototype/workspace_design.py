"""Internal workspace adapter over the existing questionnaire/design contracts.

No formal freeze, database writes or model calls. The legacy template registration
and the current lab execution overlay are independently identified, never conflated.
"""
import copy
import json
from pathlib import Path

from app.planning.catalog import definition_for, digest
from app.planning.design_contract import contract
from app.planning.design_normalizer import document, markdown
from app.planning.design_checker import assess
from app.planning.engine import new_session, transition, view
from .registry import sha


def questionnaire():
    envelope = definition_for('side_scroller_shooter')
    # Existing host validation supports disabled options without changing original
    # questionnaires. Layout/source extensions have no workspace execution route.
    policy = envelope['runtime_policy']
    policy.setdefault('disabled_options', {}).setdefault('sh_level_mode', {})['bounded_custom'] = '工作台首版仅使用模板布局'
    return envelope


def session():
    envelope = questionnaire()
    return envelope, new_session(envelope)


def execution_identity(lab):
    root = lab.source/'runtime/template'
    names = ['manifest.json', 'capability_manifest.json', 'game/config/game-config.json',
             'game/schemas/game-config.schema.json']
    names += [p.relative_to(root).as_posix() for p in sorted((root/'game/src').rglob('*.js'))]
    if len(names) < 5:
        raise ValueError('Missing current execution template')
    files = {n: sha(root/n) for n in names}
    config = json.loads((root/'game/config/game-config.json').read_bytes())
    if config['templateId'] != 'side_scroller_shooter' or config['player']['speed'] != 280:
        raise ValueError('Unsupported execution template identity')
    return {'files': files, 'sha256': digest(files), 'scope': 'internal_lab_overlay',
            'rules': '当前内部试玩沿用无出口、持续敌人的实验规则；不是正式V5交付。',
            'actions': ['run', 'idle', 'airborne', 'shoot'], 'sprint_multiplier': 1.5}


def make_design(lab, flow):
    envelope, state = flow['questionnaire'], flow['answers']
    if state['completion_status'] != 'completed':
        raise ValueError('请先完成问卷')
    # Reuse the verified registered host unchanged. Option filtering is a UI
    # restriction; the source snapshot for the legacy checker stays byte exact.
    base = definition_for('side_scroller_shooter')
    host = contract()
    doc = document(state, base, host, 'design_'+flow['flow_id'][5:], len(flow['designs'])+1)
    check = assess(doc, state, base, host, latest_version=int(doc['version']))
    if check['result'] != 'passed':
        raise ValueError('设计不兼容：'+json.dumps(check['blocking_issues'], ensure_ascii=False))
    actual = json.loads((lab.source/'runtime/template/game/config/game-config.json').read_bytes())
    expected = doc['content']['normalized_config']
    allowed = copy.deepcopy(actual)
    allowed['title'] = expected['title']
    allowed['player']['maxHealth'] = expected['player']['maxHealth']
    allowed['player']['fireCooldownMs'] = expected['player']['fireCooldownMs']
    # Reject implicit transfer of other old-template configuration to today's lab.
    if actual['player']['speed'] != expected['player']['speed']:
        raise ValueError('Registered movement configuration differs from execution')
    result={'document': doc, 'document_sha256': digest(doc), 'markdown': markdown(doc),
            'compatibility': check, 'execution': execution_identity(lab),
            'execution_config': allowed, 'execution_config_sha256': digest(allowed),
            'confirmation_scope': 'INTERNAL_WORKSPACE_DESIGN_ONLY', 'formal_frozen': False}
    if flow.get('approved_brief'):
        result.update(approved_brief=flow['approved_brief'],brief_provenance=flow['brief_provenance'])
        style=flow['brief_provenance'].get('parsed_selections',{}).get('style',{})
        if style.get('original'):
            result['visual_style']=style['original']
            result['legacy_style_choice']={'value':state['answers']['sh_style'],'compatibility_only':True}
            result['markdown']='实际美术风格：'+style['original']+'\n\n旧问卷画风枚举仅用于兼容，不是生图画风要求。\n\n'+result['markdown']
    return result


def briefs(design):
    s = design['document']['content']['setting_summary']
    common = '画风：'+design.get('visual_style',s['art_style'])+'。\n'
    # The complete approved plan remains in the design audit record, never in
    # every subject's positive identity anchors. Ambiguous fields need correction.
    for key in ('hero','clothing','weapons','enemies','scene'):
        if not isinstance(s.get(key),str) or not s[key].strip() or s[key].startswith(('按整体需求','只使用整体需求')):
            raise ValueError('素材需求不明确，请在方案确认中填写对应字段：'+key)
    result = {
        'character_sheet': common+'素材对象：主角角色设定图。\n主角外观：'+s['hero']+
            '\n服装与配色：'+s['clothing']+'\n随身装备：'+s['weapons']+
            '\n画面要求：同一个角色的正、侧、背三视图，等高等比例，纯色摄影棚背景，完整全身。',
        'enemy': common+'素材对象：普通敌人单体参考图。\n敌人外观：'+s['enemies']+
            '\n画面要求：仅一个完整敌人，全身、独立纯色摄影棚背景，外观以该敌人描述为准。',
        'background': common+'素材对象：空场景背景图。\n场景外观：'+s['scene']+
            '\n画面要求：只描绘环境，宽幅分层构图，低对比、清晰可辨认的游戏背景，空场景，不绘制人物或角色。'}
    if any(len(v) > 4000 for v in result.values()):
        raise ValueError('组合后的素材需求超过4000字符，请精简对应回答；不会截断')
    return result
