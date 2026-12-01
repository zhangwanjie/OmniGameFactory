"""Fresh host-owned M0.1 identity checks, separate from historical design resources."""
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from app.planning.catalog import PlanningError, canonical, digest

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = Path(__file__).parent / 'resources'
NORMALIZER = 'sss-normalization-v2'
CHECKER = 'sss-compatibility-v2'


def read(name):
    return json.loads((RESOURCES / name).read_text(encoding='utf-8'))


def schema(name):
    return Draft202012Validator(read(name))


def contract(template_version=None):
    registry, policy = read('genres.json'), read('policy.json')
    schema('genre_registry_schema.json').validate(registry)
    selected = [g for g in registry['genres'] if g['genre_id'] in policy['planning_enabled']]
    if len(selected) != 1 or selected[0]['genre_id'] != 'side_scroller_shooter' or policy['production_enabled']:
        raise PlanningError('template_unavailable：未登记可用射击模板', 409)
    # Exact host registration, never a model-supplied path or wildcard.
    version = template_version if template_version is not None else policy['template_version']
    rows = [r for r in read('m2_template_registration.json')['templates']
            if r['genre_id'] == selected[0]['genre_id'] and r.get('template_version', policy['template_version']) == version]
    if len(rows) != 1:
        raise PlanningError('template_unavailable：模板登记不唯一', 409)
    row = rows[0]
    root = (ROOT / row['relative_path']).resolve()
    if not root.is_relative_to(ROOT.resolve()) or root.is_symlink():
        raise PlanningError('tampered：模板路径非法', 409)
    if template_version is not None and version != policy['template_version']:
        policy = dict(policy, template_version=version, baseline_source_sha256=row['source_sha256'],
                      baseline_browser_run_id=row['browser_run_id'])
    actual = {}
    for name, expected in row['files'].items():
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise PlanningError('tampered：模板文件路径非法', 409)
        actual[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual[name] != expected:
            raise PlanningError('stale：模板文件摘要变化：' + name, 409)
    def load(name):
        return json.loads((root / name).read_text(encoding='utf-8'))
    manifest, capability = load('manifest.json'), load('capability_manifest.json')
    questionnaire = read('questionnaires/' + selected[0]['genre_id'] + '.json')
    schema('questionnaire_schema.json').validate(questionnaire)
    schema('template_capability_schema.json').validate(capability)
    if manifest['template_version'] != policy['template_version'] or capability['template_version'] != policy['template_version']:
        raise PlanningError('stale：模板版本与主机策略不一致', 409)
    if manifest['source_sha256'] != policy['baseline_source_sha256'] or manifest['genre_id'] != selected[0]['genre_id']:
        raise PlanningError('tampered：模板身份不匹配', 409)
    source = {name.removeprefix('game/'): {'sha256': actual[name], 'bytes': (root / name).stat().st_size}
              for name in actual if name.startswith('game/src/')}
    if digest(source) != manifest['source_sha256']:
        raise PlanningError('tampered：真实源码树不匹配', 409)
    config = load('game/config/game-config.json')
    config_schema = load('game/schemas/game-config.schema.json')
    Draft202012Validator(config_schema).validate(config)
    context = {'registry': digest(registry), 'policy': digest(policy), 'template_files': actual,
               'presets': digest(read('difficulty_presets.json')), 'normalizer': NORMALIZER,
               'checker': CHECKER, 'design_schema': digest(read('game_design_schema_1_1_0.json')),
               'questionnaire': digest(questionnaire),
               'frozen_schema': digest(read('frozen_game_design_schema_1.json')),
               'v2_schema': digest(read('game_design_input_v2_schema.json'))}
    return {'registry': registry, 'policy': policy, 'genre': selected[0], 'manifest': manifest,
            'capability': capability, 'capability_sha256': actual['capability_manifest.json'],
            'config': config, 'config_schema': config_schema, 'context_sha256': digest(context),
            'presets': read('difficulty_presets.json')['presets'], 'questionnaire': questionnaire}


def pointer(value, path):
    if not path.startswith('/') or any(t in path for t in ['~2', '__proto__']):
        raise PlanningError('非法 JSON Pointer')
    node = value
    for raw in path[1:].split('/'):
        token = raw.replace('~1', '/').replace('~0', '~')
        node = node[int(token)] if isinstance(node, list) else node[token]
    return node


def assign(value, path, item):
    parent, _, key = path.rpartition('/')
    node = pointer(value, parent) if parent else value
    if key not in node:
        raise PlanningError('配置指针不存在：' + path)
    node[key] = item
