"""Pure future-stage adapter. It validates bindings but starts no Agent or job."""
import copy

from app.planning.catalog import PlanningError, digest
from app.planning.design_contract import schema
from app.planning.design_checker import assess


class GameDesignInputV2:
    @staticmethod
    def adapt(payload, expected_payload_sha256, document, state, snapshot, host, latest_version, layout_receipt=None):
        if digest(payload) != expected_payload_sha256:
            raise PlanningError('tampered：冻结对象摘要不匹配', 409)
        schema('frozen_game_design_schema_1.json').validate(payload)
        c, source = payload['content'], document['source']
        result = assess(document, state, snapshot, host, layout_receipt, latest_version)
        if result['result'] != 'passed':
            raise PlanningError('冻结设计不可转换：' + result['result'], 409)
        expected = {'design_id': document['design_id'], 'design_version': int(document['version']),
            'genre_id': c['genre_id'], 'content_sha256': digest(document['content']), 'content': document['content'],
            'questionnaire_session_id': source['session_id'], 'questionnaire_revision': source['revision'],
            'questionnaire_version': source['questionnaire_version'],
            'questionnaire_snapshot_sha256': source['questionnaire_snapshot_sha256'],
            'capability_manifest_sha256': c['template_ref']['capability_sha256'],
            'context_sha256': source['context_sha256'], 'template_id': c['template_ref']['template_id'],
            'template_version': c['template_ref']['template_version'],
            'value_origin_confirmations': {o['pointer']: True for o in c['value_origins']}}
        if any(payload[key] != value for key, value in expected.items()):
            raise PlanningError('tampered：冻结来源与设计版本不匹配', 409)
        confirmation = payload['confirmation_receipt']
        if confirmation != {'method': 'explicit_user_action', 'design_id': payload['design_id'],
                            'design_version': payload['design_version'], 'content_sha256': payload['content_sha256'],
                            'confirmed_at': payload['confirmed_at']}:
            raise PlanningError('tampered：确认收据不匹配', 409)
        for key in ['content_sha256', 'context_sha256', 'source_questionnaire_sha256', 'design_id', 'design_version']:
            if payload['compatibility_receipt'].get(key) != result.get(key):
                raise PlanningError('tampered：兼容性收据不匹配', 409)
        if payload['compatibility_receipt'].get('result') != 'passed':
            raise PlanningError('缺少通过的兼容性收据', 409)
        value = {'input_version': 'GameDesignInputV2', 'design_id': payload['design_id'],
            'design_version': payload['design_version'], 'content_sha256': payload['content_sha256'],
            'genre_id': payload['genre_id'], 'template_reference': c['template_ref'],
            'normalized_content': c, 'raw_inputs': c['raw_inputs'], 'value_origins': c['value_origins'],
            'value_origin_confirmations': payload['value_origin_confirmations'],
            'asset_requirements': c['asset_requirements'], 'template_config_mapping': c['template_config_mapping'],
            'asset_mapping': c['asset_mapping'], 'questionnaire_source': source,
            'compatibility_receipt': payload['compatibility_receipt'], 'confirmation_receipt': confirmation,
            'production_enabled': False}
        schema('game_design_input_v2_schema.json').validate(value)
        return copy.deepcopy(value)
