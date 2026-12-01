"""V2: host owns identity; the model selects bounded presentation choices only."""
import copy
import json
from dataclasses import dataclass
from jsonschema import Draft202012Validator
from app.pilot.character import ROOT, strict_json, validate_character, ASSET_METHODS
from app.planning.catalog import digest

VERSION = 'character-image-1.1.0'
CHOICES = {
    'composition': {'full_body_centered': 'one complete full-body character centered with space around head and feet',
                    'full_body_balanced': 'one complete full-body character with balanced negative space'},
    'pose': {'neutral_relaxed': 'neutral relaxed standing pose, hands and equipment visible',
             'neutral_confident': 'confident neutral standing pose, hands and equipment visible'},
    'camera': {'eye_level': 'eye-level full-body camera', 'orthographic': 'orthographic full-body reference camera'},
    'background': {'light_gray_studio': 'plain light gray studio background', 'white_studio': 'plain white studio background'},
    'rendering_style': {'frozen_style': 'render exactly in the frozen visual style'},
    'view_layout': {'front_side_back': 'three equal full-body views of the same character: front, side, back; same height, proportions, costume and equipment'},
    'negative': {'cropped_body': 'cropped head or feet', 'extra_limbs': 'extra limbs or malformed hands',
                 'text_watermark': 'text, captions, watermark or logo', 'identity_drift': 'character identity drift',
                 'inconsistent_views': 'inconsistent character proportions or costume between views'},
}


@dataclass(frozen=True)
class Anchor:
    id: str
    type: str
    text: str


def anchor_contract(character):
    c = validate_character(character)
    groups = {'appearance': c['appearance_anchors'], 'costume': c['costume_anchors'],
        'palette': c['color_palette'], 'equipment': [c['weapon_or_accessory']],
        'identity_constraint': [c['character_description']], 'visual_style': [c['visual_style']]}
    anchors = []
    for kind, values in groups.items():
        for text in values:
            identity = kind+'.'+digest({'type': kind, 'text': text})[:20]
            anchors.append(Anchor(identity, kind, text))
    if len({a.id for a in anchors}) != len(anchors):
        raise ValueError('Duplicate frozen anchor')
    contract = {'schema_version': 'character-anchors-2', 'character_id': c['character_id'],
        'frozen_design_sha256': c['frozen_design_sha256'], 'character_sha256': digest(c),
        'appearance_anchors': [a.__dict__ for a in anchors if a.type == 'appearance'],
        'costume_anchors': [a.__dict__ for a in anchors if a.type == 'costume'],
        'color_palette': [a.__dict__ for a in anchors if a.type == 'palette'],
        'equipment_anchors': [a.__dict__ for a in anchors if a.type == 'equipment'],
        'identity_constraints': [a.__dict__ for a in anchors if a.type == 'identity_constraint'],
        'visual_style': [a.__dict__ for a in anchors if a.type == 'visual_style']}
    contract['contract_sha256'] = digest(contract)
    return contract


def schema():
    return json.loads((ROOT/'skills/character-image-prompt/prompt.schema.json').read_text(encoding='utf-8'))


def parse_creative(raw, character):
    anchor_contract(character)  # Missing/invalid source must fail even with valid JSON.
    value = strict_json(raw)
    Draft202012Validator(schema()).validate(value)
    if value['character_id'] != character['character_id']:
        raise ValueError('Character binding mismatch')
    return value


def compose_prompts(character, creative, *, expected_contract=None):
    contract = anchor_contract(character)
    if expected_contract is not None and expected_contract != contract:
        raise ValueError('Frozen anchor contract changed')
    value = parse_creative(json.dumps(creative, ensure_ascii=False), character)
    anchors = [a for k in ('appearance_anchors', 'costume_anchors', 'color_palette',
                           'equipment_anchors', 'identity_constraints', 'visual_style') for a in contract[k]]
    identity = '\n'.join(a['id']+': '+a['text'] for a in anchors)
    constraints = [a['text'] for a in anchors]
    prefix = 'Frozen character identity (all constraints apply):\n'+identity+'\n'
    portrait = value['portrait']
    sheet = value['character_sheet']
    def presentation(items):
        return '; '.join(CHOICES[k][v] for k, v in items.items())
    result = {'character_id': character['character_id'], 'identity_anchor': identity,
        'visual_style': character['visual_style'],
        'portrait_prompt': prefix+presentation(portrait),
        'character_sheet_prompt': prefix+presentation(sheet),
        'portrait_negative_prompt': ', '.join(CHOICES['negative'][x] for x in value['portrait_negative_prompt']),
        'character_sheet_negative_prompt': ', '.join(CHOICES['negative'][x] for x in value['character_sheet_negative_prompt']),
        'consistency_constraints': constraints, 'generation_notes': ['Host-composed immutable identity; human pixel review required'],
        'prompt_template_version': VERSION, 'anchor_contract': contract,
        'creative_sha256': digest(value)}
    if any(a['text'] not in result[k] for a in anchors for k in ('portrait_prompt', 'character_sheet_prompt')):
        raise ValueError('Composer lost a frozen anchor')
    result['composed_sha256'] = digest(result)
    return result


def creative_messages(character, revision=None):
    contract = anchor_contract(character)
    if revision is not None:
        # Free feedback cannot silently override frozen identity. A host-confirmed
        # design revision is required before the bounded presentation task.
        raise ValueError('NEEDS_HUMAN_CONFIRMATION: bind feedback to a new frozen design/presentation selection')
    task = {'template_version': VERSION, 'character_id': character['character_id'],
        'frozen_anchor_contract': contract, 'output_schema': schema(),
        'presentation_catalog': copy.deepcopy(CHOICES), 'asset_methods': ASSET_METHODS,
        'rules': 'Choose only schema enum values. Do not repeat or alter identity, palette or equipment. Unknown/conflicting presentation requires human confirmation.'}
    return [{'role': 'system', 'content': (ROOT/'skills/character-image-prompt/SKILL.md').read_text(encoding='utf-8')},
            {'role': 'user', 'content': json.dumps(task, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}]
