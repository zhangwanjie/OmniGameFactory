import copy
import json
import re

from jsonschema import Draft202012Validator, ValidationError

from app.planning.catalog import digest, canonical
from app.planning.design_contract import NORMALIZER, assign, pointer
from app.planning.engine import path_for, validate_answer, view


def issue(kind, qid, raw, description, resolution='返回问卷修改或澄清该要求'):
    return {'issue_id': 'issue_' + digest([kind, qid, raw])[:16], 'issue_type': kind,
            'severity': 'error', 'source_question_id': qid, 'description': description,
            'resolution': resolution, 'blocking': True, 'raw_requirement': copy.deepcopy(raw)}


RULES = {
    'boss': r'boss|首领战|首领机制',
    'spread_weapon': r'散射|霰弹|shotgun|spread.fire',
    'multi_weapon': r'多武器|切换武器|multiple.weapons|weapon.switch',
    'multi_level': r'多关卡|第二关|多个关卡|multiple.levels',
    'special_skills': r'特殊技能|释放技能|施放技能|special.skill|补给系统|道具系统|无敌帧|瞬移',
    'new_animation_state': r'攻击动画|受击动画|跳跃动画|attack.animation|hit.animation|jump.animation',
    'editable_sprint_multiplier': r'(?:冲刺|sprint).{0,16}(?:[2-9](?:\.\d+)?\s*[倍x]|两倍|三倍|修改倍率|自定义|体力|冷却)',
    'core_architecture': r'修改物理|改变重力|重写游戏循环|改碰撞|重新映射按键|修改控制系统|rewrite.physics',
    'unregistered_behavior': r'独立皮肤|每个敌人.{0,5}(?:皮肤|行为)|飞行能力|可以飞行|能够飞行|使用魔法|拥有超能力|自定义机制|全新玩法|智能敌人|可破坏地形',
}


def text_issues(answers):
    problems = []
    for qid, value in answers.items():
        if not isinstance(value, str):
            continue
        for clause in re.split(r'[，,。；;\n]|但是|但|\bbut\b', value, flags=re.I):
            # Do not silently treat explicit negative requirements as positive requests.
            if re.match(r'^\s*(?:不要|不需要|不包含|无需|无\s*Boss|no\b|without\b)', clause, re.I):
                continue
            for kind, pattern in RULES.items():
                if re.search(pattern, clause, re.I):
                    problems.append(issue(kind, qid, value, '当前模板不支持该机制或无法确定其仅为视觉描述：' + kind))
    return problems


def source_sha(state, snapshot):
    return digest({'state': state, 'snapshot': snapshot})


def layout_proposal(state, snapshot, host):
    answers = state['answers']
    if answers.get('sh_level_mode') != 'bounded_custom':
        return None, []
    raw = answers.get('sh_platforms', '')
    try:
        def unique(pairs):
            data = {}
            for key, value in pairs:
                if key in data:
                    raise ValueError('duplicate key')
                data[key] = value
            return data
        def invalid(value):
            raise ValueError('nonfinite')
        platforms = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
        properties = host['config_schema']['properties']
        Draft202012Validator(properties['level']['properties']['platforms']).validate(platforms)
        exit_x = answers['sh_exit']
        Draft202012Validator(properties['world']['properties']['exitX']).validate(exit_x)
        world = host['config']['world']
        if not host['config']['player']['spawnX'] + 200 < exit_x < world['width'] - 20:
            raise ValueError('exit outside current world')
        if len({p['id'] for p in platforms}) != len(platforms):
            raise ValueError('duplicate platform id')
        if any(not p['width'] / 2 <= p['x'] <= world['width'] - p['width'] / 2
               or p['y'] + p['height'] / 2 > world['groundY'] for p in platforms):
            raise ValueError('platform outside world')
        data = {'platforms': platforms, 'exitX': exit_x}
        return {'data': data, 'proposal_sha256': digest(data), 'source_revision': state['revision'],
                'source_sha256': source_sha(state, snapshot)}, []
    except (ValueError, KeyError, TypeError, ValidationError):
        # ValidationError is intentionally converted to a blocking clarification, never guessed.
        return None, [issue('layout_clarification', 'sh_platforms', raw,
                             '布局必须是符合模板 Schema 的平台 JSON 数组；自然语言不会写入配置。',
                             '将平台描述改为 [{"id":"p1","x":900,"y":365,"width":170,"height":20}]，并填写合法出口；随后预览并确认提案')]


def normalize(state, snapshot, host, layout_receipt=None):
    d, answers = snapshot['definition'], state['answers']
    problems = text_issues(answers)
    path = path_for(d, answers)
    for q in d['questions']:
        key = q['question_id']
        if key in path and q['required'] and key not in answers:
            problems.append(issue('missing_answer', key, None, '缺少必填回答'))
        if key in answers:
            try:
                validate_answer(q, answers[key], answers, snapshot['runtime_policy'])
            except ValueError as exc:
                problems.append(issue('invalid_answer', key, answers[key], str(exc)))
    for key in answers.keys() - set(path):
        problems.append(issue('inactive_answer', key, answers[key], '存在已失效或未知分支答案'))
    config = copy.deepcopy(host['config'])
    assets = {}
    for slot in host['capability']['asset_slots']:
        sid = slot['slot_id']
        assets[sid] = {'slot_id': sid, 'brief': {}, 'visual_brief': {}, 'asset_id': None,
                       'required': True, 'expected_type': 'spritesheet' if (sid == 'playerRun' or slot['render_contract'].get('production_method') == 'Video → Sprite Sheet → Game Runtime') else 'image',
                       'confirmed': False, 'source_description': '未来美术需求；尚未生产任何图片',
                       'render_requirements': copy.deepcopy(slot['render_contract']),
                       'template_slot_reference': {'slot_id': sid,
                           'binding_file': slot['render_contract']['binding_file'],
                           'binding_pointer': slot['render_contract']['binding_pointer']},
                       'generation_status': 'not_started'}
    config_mapping, asset_mapping, origin_overrides = [], [], {}
    allowed = {p['pointer'] for p in host['capability']['configurable_parameters']}
    for q in d['questions']:
        key = q['question_id']
        if key not in answers or key not in path:
            continue
        for mapping in q['template_config_mapping']:
            target, transform = mapping['target'], mapping['transform']
            applied = False
            if transform == 'identity' and target == '/title':
                assign(config, target, answers[key]); applied = True
                origin_overrides[target] = ('user', key)
            elif transform == 'difficulty_preset_v1':
                preset = host['presets'].get(answers[key])
                if preset and target in preset and target in allowed:
                    assign(config, target, preset[target]); applied = True
                    origin_overrides[target] = ('host_preset', key)
                else:
                    problems.append(issue('difficulty_invalid', key, answers[key], '难度预设不存在'))
            config_mapping.append({'source_question_id': key, **{k: mapping[k] for k in ['capability_id', 'target', 'transform']}, 'applied': applied})
        for mapping in q['asset_mapping']:
            # Historical pointers explicitly start with /asset_requirements; remove only that namespace.
            original = mapping['target']
            target = original.removeprefix('/asset_requirements')
            try:
                parent, _, leaf = target.rpartition('/')
                container = pointer(assets, parent)
                container[leaf] = copy.deepcopy(answers[key])
                asset_mapping.append({'source_question_id': key, **{k: mapping[k] for k in ['capability_id', 'transform']}, 'target': target, 'applied': True})
            except (KeyError, TypeError, ValueError):
                problems.append(issue('asset_pointer_invalid', key, original, '资产映射指针无法解析'))
    proposal, errors = layout_proposal(state, snapshot, host)
    problems += errors
    if proposal:
        approved = layout_receipt and all(layout_receipt.get(k) == proposal[k] for k in ['proposal_sha256', 'source_revision', 'source_sha256'])
        proposal['status'] = 'confirmed' if approved else 'awaiting_confirmation'
        if approved:
            for target, value, key in [('/level/platforms', proposal['data']['platforms'], 'sh_platforms'), ('/world/exitX', proposal['data']['exitX'], 'sh_exit')]:
                assign(config, target, copy.deepcopy(value)); origin_overrides[target] = ('user', key)
                for mapping in config_mapping:
                    if mapping['source_question_id'] == key:
                        mapping['applied'] = True
        else:
            problems.append(issue('layout_confirmation_required', 'sh_platforms', answers.get('sh_platforms'), '结构化布局提案尚未明确确认', '预览提案并点击“确认此布局提案”，再重新生成设计'))
    for value in assets.values():
        value['visual_brief'] = copy.deepcopy(value['brief'])
    origins = []
    def leaves(value, base=''):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from leaves(item, base + '/' + key.replace('~', '~0').replace('/', '~1'))
        elif isinstance(value, list):
            yield base, value
        else:
            yield base, value
    for path_, value in leaves(config):
        origin, qid = origin_overrides.get(path_, ('template_default', None))
        origins.append({'pointer': '/normalized_config' + path_, 'value': copy.deepcopy(value),
                        'origin': origin, 'source_question_id': qid, 'confirmed': False})
    for mapping in asset_mapping:
        origins.append({'pointer': '/asset_requirements' + mapping['target'], 'value': copy.deepcopy(pointer(assets, mapping['target'])),
                        'origin': 'user', 'source_question_id': mapping['source_question_id'], 'confirmed': False})
    summary = {'hero': answers.get('sh_hero', ''), 'clothing': answers.get('sh_clothing', ''),
               'scene': answers.get('sh_scene', ''), 'enemies': answers.get('sh_enemy', ''),
               'weapons': answers.get('sh_weapon', ''), 'items': '无道具和补给系统',
               'level': '单关卡；' + ('已确认结构化布局' if proposal and proposal['status'] == 'confirmed' else '模板基线布局'),
               'rules': '到达出口胜利；生命耗尽失败；固定 Sprint 280→420（1.5倍）；walker 共用一套外观；武器绘制在主角中；仅 run 动画',
               'difficulty': answers.get('sh_difficulty', ''), 'art_style': answers.get('sh_style', '')}
    return {'genre_id': state['genre_id'], 'title': config['title'],
            'template_ref': {'template_id': host['manifest']['template_id'], 'template_version': host['policy']['template_version'],
                             'source_tree_sha256': host['manifest']['source_sha256'], 'capability_sha256': host['capability_sha256'],
                             'questionnaire_sha256': snapshot['definition_sha256']},
            'raw_inputs': [{'question_id': key, 'value': copy.deepcopy(value), 'source': 'user', 'answer_revision': max(1, state['revision'])} for key, value in sorted(answers.items())],
            'normalized_config': config, 'value_origins': sorted(origins, key=lambda o: o['pointer']),
            'asset_requirements': assets, 'requested_features': sorted(f['feature_id'] for f in host['capability']['features']),
            'unresolved_items': sorted(problems, key=lambda p: p['issue_id']), 'setting_summary': summary,
            'template_defaults_sha256': host['manifest']['config_sha256'], 'normalization_version': NORMALIZER,
            'template_config_mapping': config_mapping, 'asset_mapping': asset_mapping, 'layout_proposal': proposal}


def document(state, snapshot, host, design_id, version, layout_receipt=None):
    content = normalize(state, snapshot, host, layout_receipt)
    return {'schema_version': '1.1.0', 'design_id': design_id, 'version': str(version), 'status': 'draft',
            'content': content, 'content_sha256': digest(content), 'confirmation': None,
            'source': {'session_id': state['session_id'], 'revision': state['revision'],
                       'questionnaire_id': state['questionnaire_id'], 'questionnaire_version': state['questionnaire_version'],
                       'questionnaire_snapshot_sha256': source_sha(state, snapshot), 'context_sha256': host['context_sha256']}}


def markdown(doc):
    c = doc['content']
    sections = ['# ' + c['title'], '', '类型：' + c['genre_id'], '版本：' + doc['version'], '内容 SHA256：' + doc['content_sha256'],
                '', '## 游戏设定']
    labels = {'hero': '主角', 'clothing': '服装', 'scene': '世界场景', 'enemies': '普通敌人', 'weapons': '武器', 'items': '道具', 'level': '单关布局', 'rules': '固定规则', 'difficulty': '难度', 'art_style': '美术风格'}
    for key, value in c['setting_summary'].items():
        sections += ['### ' + labels[key], value, '']
    # Every canonical field is included, not a second independently authored design.
    sections += ['## 五槽需求、来源、映射与未解决问题', '以下为同一 canonical content 的完整无损视图。尚未生成资产。',
                 '```json', json.dumps(c, ensure_ascii=False, sort_keys=True, indent=2), '```', '']
    return '\n'.join(sections)
