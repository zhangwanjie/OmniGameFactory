import copy
from jsonschema import ValidationError

from sqlalchemy import select, update

from app.models.game_design import DesignSeries, DesignVersion, FrozenGameDesign
from app.models.questionnaire_session import QuestionnaireSession
from app.planning.catalog import PlanningError, digest
from app.planning.design_contract import contract, schema, CHECKER, NORMALIZER, read
from app.planning.design_normalizer import document, markdown, source_sha
from app.planning.design_checker import assess, receipt
from app.planning.engine import now
from app.planning.design_input_v2 import GameDesignInputV2


def template_contract(version):
    # Keep the legacy no-argument contract entry (including test/integration hooks).
    if version is None or version == read('policy.json')['template_version']:
        return contract()
    return contract(version)


async def session_row(db, session_id):
    row = await db.get(QuestionnaireSession, session_id)
    if row is None:
        raise PlanningError('问卷草稿不存在', 404)
    return row


async def lock_source(db, row, revision):
    result = await db.execute(update(QuestionnaireSession).where(
        QuestionnaireSession.id == row.id, QuestionnaireSession.revision == revision
    ).values(revision=revision).execution_options(synchronize_session=False))
    if result.rowcount != 1 or row.state['revision'] != revision:
        raise PlanningError('问卷修订已变化', 409)


def verify_saved(row):
    if digest(row.document) != row.document_sha256 or digest(row.document['content']) != row.document['content_sha256']:
        raise PlanningError('tampered：保存的设计书摘要不匹配', 409)
    if digest(row.source_snapshot) != row.document['source']['questionnaire_snapshot_sha256']:
        raise PlanningError('tampered：设计来源快照摘要不匹配', 409)
    if row.document['design_id'] != row.design_id or row.document['version'] != str(row.version):
        raise PlanningError('tampered：设计版本身份不匹配', 409)
    original = row.source_snapshot['state']
    source = row.document['source']
    if any(source[k] != original[v] for k, v in [('session_id', 'session_id'), ('revision', 'revision'),
           ('questionnaire_id', 'questionnaire_id'), ('questionnaire_version', 'questionnaire_version')]):
        raise PlanningError('tampered：问卷来源元数据不一致', 409)


async def load_version(db, design_id, version):
    row = await db.get(DesignVersion, design_id + ':' + str(version))
    if row is None:
        raise PlanningError('设计版本不存在', 404)
    verify_saved(row)
    return row


async def live_result(db, row):
    source = await session_row(db, row.document['source']['session_id'])
    series = await db.get(DesignSeries, row.design_id)
    try:
        host = template_contract(row.document['content']['template_ref']['template_version'])
        return assess(row.document, source.state, source.snapshot, host, row.layout_receipt,
                      series.latest_version if series else -1)
    except PlanningError as exc:
        status = str(exc).split('：')[0]
        return {'result': status if status in ['stale', 'tampered', 'template_unavailable'] else 'blocked',
                'blocking_issues': [{'issue_id': 'host_contract', 'issue_type': 'host_contract',
                    'severity': 'error', 'blocking': True, 'source_question_id': None,
                    'description': str(exc), 'resolution': '恢复登记模板并重新生成检查', 'raw_requirement': None}],
                'passed_checks': [], 'warnings': ['主机契约不可验证；当前能力和上下文摘要为 null，不沿用旧值冒充本次验证。'],
                'checker_version': CHECKER, 'template_identity': row.document['content']['template_ref'],
                'source_questionnaire_revision': source.state['revision'],
                'source_questionnaire_sha256': source_sha(source.state, source.snapshot),
                'capability_manifest_sha256': None, 'context_sha256': None,
                'content_sha256': row.document['content_sha256'],
                'design_id': row.design_id, 'design_version': str(row.version)}


async def generate(db, session_id, expected_revision, layout_receipt=None):
    source = await session_row(db, session_id)
    await lock_source(db, source, expected_revision)
    if source.state['completion_status'] != 'completed':
        raise PlanningError('请先完成问卷', 409)
    host = template_contract(source.snapshot.get('runtime_policy', {}).get('template_version'))
    if source.state['genre_id'] != host['genre']['genre_id']:
        raise PlanningError('template_unavailable：该类型未开放设计', 403)
    try:
        schema('questionnaire_schema.json').validate(source.snapshot['definition'])
    except (ValidationError, KeyError) as exc:
        raise PlanningError('tampered：问卷来源快照不完整', 409) from exc
    design_id = 'design_' + session_id.replace('-', '')
    series = await db.get(DesignSeries, design_id)
    if series is None:
        series = DesignSeries(id=design_id, session_id=session_id, latest_version=0)
        db.add(series)
        await db.flush()
    version = series.latest_version + 1
    doc = document(source.state, source.snapshot, host, design_id, version, layout_receipt)
    row = DesignVersion(id=design_id + ':' + str(version), design_id=design_id, version=version,
                        document=doc, document_sha256=digest(doc),
                        source_snapshot=copy.deepcopy({'state': source.state, 'snapshot': source.snapshot}),
                        layout_receipt=copy.deepcopy(layout_receipt), compatibility_receipt=None, preview_binding=None)
    db.add(row)
    series.latest_version = version
    row.compatibility_receipt = receipt(assess(doc, source.state, source.snapshot, host, layout_receipt, version))
    await db.commit()
    return row


async def get_view(db, row):
    verify_saved(row)
    frozen = await db.get(FrozenGameDesign, row.id)
    if frozen:
        verify_frozen(frozen, row)
    return {'design': copy.deepcopy(row.document), 'markdown': markdown(row.document),
            'validity': await live_result(db, row), 'compatibility_receipt': row.compatibility_receipt,
            'frozen': copy.deepcopy(frozen.payload) if frozen else None,
            'questionnaire_url': '#/draft/' + row.document['source']['session_id'],
            'production_enabled': False}


async def run_check(db, row):
    if await db.get(FrozenGameDesign, row.id):
        raise PlanningError('冻结版本不能重写检查；请生成新版本', 409)
    row.compatibility_receipt = receipt(await live_result(db, row))
    row.preview_binding = None
    await db.commit()
    return row.compatibility_receipt


async def gate(db, row, expected_sha, check_id):
    verify_saved(row)
    if row.document['content_sha256'] != expected_sha:
        raise PlanningError('确认的内容 SHA 已过期', 409)
    live = await live_result(db, row)
    if live['result'] != 'passed':
        raise PlanningError('设计当前不可确认：' + live['result'], 409)
    old = row.compatibility_receipt
    if not old or old.get('result') != 'passed' or old.get('check_id') != check_id:
        raise PlanningError('需要当前版本的 passed Checker 收据', 409)
    for key in ['content_sha256', 'context_sha256', 'source_questionnaire_sha256', 'design_id', 'design_version']:
        if old.get(key) != live.get(key):
            raise PlanningError('Checker 收据与当前来源不一致', 409)
    return {'design_version': row.version, 'content_sha256': expected_sha,
            'check_receipt_sha256': digest(old), 'questionnaire_revision': row.document['source']['revision']}


async def mark_preview(db, row, expected_sha, check_id):
    row.preview_binding = await gate(db, row, expected_sha, check_id)
    await db.commit()
    return {'previewed': True, **row.preview_binding}


def verify_frozen(frozen, version):
    if digest(frozen.payload) != frozen.payload_sha256:
        raise PlanningError('tampered：冻结对象摘要不匹配', 409)
    try:
        schema('frozen_game_design_schema_1.json').validate(frozen.payload)
    except ValidationError as exc:
        raise PlanningError('tampered：冻结对象 Schema 不合法', 409) from exc
    payload = frozen.payload
    if payload['content_sha256'] != digest(payload['content']) or payload['content_sha256'] != version.document['content_sha256']:
        raise PlanningError('tampered：冻结内容与原版本不一致', 409)
    c, source = version.document['content'], version.document['source']
    expected = {'design_id': version.design_id, 'design_version': version.version, 'genre_id': c['genre_id'],
        'template_id': c['template_ref']['template_id'], 'template_version': c['template_ref']['template_version'],
        'questionnaire_session_id': source['session_id'], 'questionnaire_revision': source['revision'],
        'questionnaire_version': source['questionnaire_version'],
        'questionnaire_snapshot_sha256': source['questionnaire_snapshot_sha256'],
        'capability_manifest_sha256': c['template_ref']['capability_sha256'], 'context_sha256': source['context_sha256'],
        'compatibility_receipt': version.compatibility_receipt,
        'value_origin_confirmations': {o['pointer']: True for o in c['value_origins']}}
    if any(payload[k] != value for k, value in expected.items()):
        raise PlanningError('tampered：冻结版本、来源、字段确认或检查收据不匹配', 409)
    confirmation = payload['confirmation_receipt']
    if confirmation != {'method': 'explicit_user_action', 'design_id': version.design_id, 'design_version': version.version,
                        'content_sha256': payload['content_sha256'], 'confirmed_at': payload['confirmed_at']}:
        raise PlanningError('tampered：确认收据绑定不一致', 409)


async def freeze(db, row, expected_sha, check_id):
    source = await session_row(db, row.document['source']['session_id'])
    await lock_source(db, source, row.document['source']['revision'])
    binding = await gate(db, row, expected_sha, check_id)
    if row.preview_binding != binding:
        raise PlanningError('请先预览完整设计书并确认已阅读', 409)
    if await db.get(FrozenGameDesign, row.id):
        raise PlanningError('该版本已冻结，不能原地修改', 409)
    c = row.document['content']
    stamp = now()
    payload = {'design_id': row.design_id, 'design_version': row.version, 'genre_id': c['genre_id'],
        'template_id': c['template_ref']['template_id'], 'template_version': c['template_ref']['template_version'],
        'questionnaire_session_id': source.id, 'questionnaire_revision': source.state['revision'],
        'questionnaire_version': source.state['questionnaire_version'], 'schema_version': 'frozen-game-design-1',
        'normalizer_version': NORMALIZER, 'checker_version': CHECKER, 'content': copy.deepcopy(c),
        'content_sha256': expected_sha, 'questionnaire_snapshot_sha256': row.document['source']['questionnaire_snapshot_sha256'],
        'capability_manifest_sha256': c['template_ref']['capability_sha256'],
        'context_sha256': row.document['source']['context_sha256'],
        'compatibility_receipt': copy.deepcopy(row.compatibility_receipt), 'confirmed_at': stamp,
        'confirmation_status': 'confirmed', 'confirmation_receipt': {'method': 'explicit_user_action',
            'design_id': row.design_id, 'design_version': row.version, 'content_sha256': expected_sha, 'confirmed_at': stamp},
        'value_origin_confirmations': {o['pointer']: True for o in c['value_origins']}, 'production_enabled': False}
    schema('frozen_game_design_schema_1.json').validate(payload)
    db.add(FrozenGameDesign(id=row.id, payload=payload, payload_sha256=digest(payload)))
    await db.commit()
    return payload


async def input_v2(db, row):
    saved = await db.get(FrozenGameDesign, row.id)
    if not saved:
        raise PlanningError('只有冻结版本可转换 v2', 409)
    verify_frozen(saved, row)
    result = await live_result(db, row)
    if result['result'] != 'passed':
        raise PlanningError('冻结版本不可用于后续流程：' + result['result'], 409)
    source = await session_row(db, row.document['source']['session_id'])
    series = await db.get(DesignSeries, row.design_id)
    return GameDesignInputV2.adapt(saved.payload, saved.payload_sha256, row.document, source.state,
                                 source.snapshot, template_contract(row.document['content']['template_ref']['template_version']), series.latest_version, row.layout_receipt)
