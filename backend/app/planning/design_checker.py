"""No model verdicts: exact reconstruction and fresh identity checks are authoritative."""
import copy
from uuid import uuid4

from jsonschema import Draft202012Validator

from app.planning.catalog import digest
from app.planning.design_contract import CHECKER, schema, pointer
from app.planning.design_normalizer import normalize, source_sha, issue
from app.planning.engine import now, path_for, validate_answer, view


def assess(doc, state, snapshot, host, layout_receipt=None, latest_version=None):
    base = {'checker_version': CHECKER, 'passed_checks': [], 'warnings': [], 'blocking_issues': [],
            'template_identity': doc['content']['template_ref'],
            'source_questionnaire_revision': state.get('revision'),
            'source_questionnaire_sha256': source_sha(state, snapshot),
            'capability_manifest_sha256': host['capability_sha256'],
            'content_sha256': doc.get('content_sha256'), 'design_id': doc['design_id'],
            'design_version': doc['version'], 'context_sha256': host['context_sha256'], 'result': 'blocked'}
    def fail(result, kind, message):
        base['result'] = result
        base['blocking_issues'].append(issue(kind, None, None, message))
        return base
    if digest(doc['content']) != doc.get('content_sha256'):
        return fail('tampered', 'content_sha_mismatch', '设计内容摘要不匹配')
    if state.get('genre_id') != host['genre']['genre_id']:
        return fail('template_unavailable', 'template_unavailable', '该类型没有已开放模板')
    if doc['source']['context_sha256'] != host['context_sha256']:
        return fail('stale', 'template_changed', '模板、能力、Registry、规则或 Schema 已改变')
    if doc['source']['revision'] != state['revision'] or doc['source']['questionnaire_snapshot_sha256'] != source_sha(state, snapshot):
        return fail('stale', 'questionnaire_changed', '问卷修订或快照已经改变，请重新完成并生成新版本')
    if doc['source']['session_id'] != state['session_id'] or doc['source']['questionnaire_id'] != state['questionnaire_id']:
        return fail('tampered', 'source_identity', '问卷来源身份不匹配')
    if latest_version is not None and str(latest_version) != doc['version']:
        return fail('stale', 'superseded', '此版本已被新的设计版本替代')
    base['passed_checks'].append('identity_and_source_binding')
    if state.get('completion_status') != 'completed':
        return fail('blocked', 'incomplete', '问卷尚未完成')
    if state['definition_sha256'] != digest(snapshot['definition']) or snapshot['definition_sha256'] != state['definition_sha256']:
        return fail('tampered', 'snapshot_changed', '问卷定义摘要不匹配')
    if digest(snapshot['definition']) != digest(host['questionnaire']) or digest(snapshot['runtime_policy']) != digest(host['policy']):
        return fail('stale', 'questionnaire_snapshot_version', '问卷快照与当前登记版本或主机策略不一致，不能静默升级')
    if state['questionnaire_version'] != snapshot['questionnaire_version'] or state['questionnaire_version'] != host['policy']['questionnaire_version']:
        return fail('stale', 'questionnaire_version', '问卷版本需要重新对齐')
    if state['genre_id'] != snapshot['definition']['genre_id'] or state['questionnaire_id'] != snapshot['definition']['questionnaire_id']:
        return fail('tampered', 'questionnaire_identity', '问卷来源身份不一致')
    if view(state, snapshot['definition'])['missing_required'] or set(state['answers']) - set(path_for(snapshot['definition'], state['answers'])):
        return fail('blocked', 'missing_or_inactive_answers', '存在必填缺失或非活动分支答案')
    if state['answered_questions'] != view(state, snapshot['definition'])['answered_questions']:
        return fail('tampered', 'answered_questions', '已答问题清单与有效答案不一致')
    base['passed_checks'].append('completed_questionnaire_and_active_branch')
    errors = list(schema('game_design_schema_1_1_0.json').iter_errors(doc))
    errors += list(Draft202012Validator(host['config_schema']).iter_errors(doc['content']['normalized_config']))
    if errors:
        return fail('blocked', 'schema_invalid', '设计或模板配置 Schema 不合法：' + str(errors[0].path))
    expected = normalize(state, snapshot, host, layout_receipt)
    if digest(expected) != digest(doc['content']):
        return fail('tampered', 'normalization_mismatch', '内容与主机根据冻结来源独立重建的结果不一致')
    base['passed_checks'].append('schema_config_and_deterministic_reconstruction')
    for m in doc['content']['template_config_mapping']:
        try:
            pointer(doc['content']['normalized_config'], m['target'])
        except (KeyError, ValueError, TypeError, IndexError):
            return fail('blocked', 'config_pointer', '配置映射 Pointer 无效')
    for m in doc['content']['asset_mapping']:
        try:
            pointer(doc['content']['asset_requirements'], m['target'])
        except (KeyError, ValueError, TypeError, IndexError):
            return fail('blocked', 'asset_pointer', '资产映射 Pointer 无效')
    base['passed_checks'] += ['fixed_sprint_and_architecture', 'five_asset_slots_and_animation_contract', 'mapping_pointer_namespaces']
    base['blocking_issues'] = copy.deepcopy(expected['unresolved_items'])
    if base['blocking_issues']:
        return base
    base['warnings'] = ['兼容仅说明设计需求符合模板合同；不代表新配置或未来资产已通过真实玩法测试。',
                        '自由文本仅作为对应视觉说明；规则匹配不能代替通用自然语言语义理解。']
    base['result'] = 'passed'
    return base


def receipt(result):
    return {'check_id': str(uuid4()), 'checked_at': now(), **copy.deepcopy(result)}
