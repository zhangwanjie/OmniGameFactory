"""Frozen character inputs, constrained prompts and immutable image checkpoints."""
import copy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import struct
from uuid import uuid4
import zlib

from jsonschema import Draft202012Validator
from app.planning.catalog import digest
from app.services.artifact_checkpoint import ArtifactCheckpoint, canonical, sha
from app.services.resident_workload import JobWorkloadBudget
from app.managers.stage_queue import StageConflict, now

ROOT = Path(__file__).resolve().parents[3]
PROMPT_VERSION = 'character-image-1.0.0'
KINDS = ('portrait', 'character_sheet')
ASSET_METHODS = {'player': 'qwen_image_video_sprite', 'enemy': 'video',
                 'background': 'image', 'ground': 'template', 'projectile': 'template'}


def strict_json(raw):
    def pairs(items):
        value = {}
        for k, v in items:
            if k in value:
                raise ValueError('Duplicate JSON key')
            value[k] = v
        return value
    def invalid(v):
        raise ValueError('Nonfinite JSON')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def validate_character(value):
    required = {'project_id', 'design_version', 'frozen_design_sha256', 'character_id',
        'character_description', 'visual_style', 'appearance_anchors', 'costume_anchors',
        'weapon_or_accessory', 'color_palette', 'required_character_assets', 'source'}
    if set(value) != required or value['required_character_assets'] != list(KINDS):
        raise ValueError('Incomplete character input')
    if not re.fullmatch('[0-9a-f]{64}', value['frozen_design_sha256']):
        raise ValueError('Frozen design SHA required')
    for k in ('project_id', 'character_id'):
        if not re.fullmatch('[A-Za-z0-9_-]{1,100}', value[k]):
            raise ValueError('Unsafe character identity')
    for k in ('appearance_anchors', 'costume_anchors', 'color_palette'):
        if not isinstance(value[k], list) or not value[k] or any(not isinstance(x, str) or not x.strip() for x in value[k]):
            raise ValueError('Explicit character anchors required')
    for k in ('character_description', 'visual_style', 'weapon_or_accessory'):
        if not isinstance(value[k], str) or not value[k].strip() or len(value[k]) > 4000:
            raise ValueError('Invalid character text')
    if value['source'].get('scope') != 'm3r1_internal_candidate':
        raise ValueError('Pilot is not a global production permission')
    return copy.deepcopy(value)


async def from_m2(db, design_id, version, project_id, anchors):
    """Read the host DB through the existing full M2 gates, never trust pasted v2."""
    from app.planning import design_service
    row = await design_service.load_version(db, design_id, version)
    v2 = await design_service.input_v2(db, row)
    from app.models.game_design import FrozenGameDesign
    saved = await db.get(FrozenGameDesign, row.id)
    brief = v2['asset_requirements']['playerRun']['visual_brief']
    return validate_character({**anchors, 'project_id': project_id,
        'design_version': version, 'frozen_design_sha256': saved.payload_sha256,
        'character_description': brief['subject'], 'visual_style': brief['style'],
        'required_character_assets': list(KINDS),
        'source': {'scope': 'm3r1_internal_candidate', 'kind': 'M2_FrozenGameDesign',
                   'design_id': design_id, 'input_v2_sha256': digest(v2)}})


def from_pilot_frozen(frozen, expected_sha):
    """Explicitly delegated test character, distinct from a formally approved M2 game."""
    if digest(frozen) != expected_sha or frozen.get('schema_version') != 'frozen-character-pilot-1':
        raise ValueError('Frozen character SHA/version mismatch')
    if frozen.get('authorization') != {'kind': 'user_delegated_character_design',
            'text': '你可以先随便设计一个吗', 'scope': 'M3-R1 internal image trial only'}:
        raise ValueError('Explicit scoped user input required')
    return validate_character({**frozen['character'], 'frozen_design_sha256': expected_sha,
        'source': {'kind': 'delegated_pilot_character', 'scope': 'm3r1_internal_candidate',
                   'formal_game_approved': False}})


def prompt_messages(character, revision=None):
    c = validate_character(character)
    # Historical v1 only. Active pilot workers use prompt_composer.creative_messages.
    skill = (ROOT / 'skills/character-image-prompt/legacy/SKILL-v1.md').read_text(encoding='utf-8')
    schema = json.loads((ROOT / 'skills/character-image-prompt/legacy/prompt-v1.schema.json').read_text(encoding='utf-8'))
    task = {'template_version': PROMPT_VERSION, 'character': c,
        'output_schema': schema, 'asset_methods': ASSET_METHODS,
        'portrait_layout': 'one full body character, neutral light gray studio, all limbs and equipment visible',
        'sheet_layout': 'three equal full body views in one image: front, side, back; same character, same scale; no text',
        'rules': 'Return JSON only. Copy anchor strings verbatim into identity_anchor and consistency_constraints. Describe the requested 2D cartoon art. Do not output code/workflow. Do not claim visual inspection.'}
    if revision:
        if set(revision) != {'original_prompts', 'identity_anchor', 'feedback_text', 'asset_type', 'review_id'}:
            raise ValueError('Incomplete persisted revision context')
        task['revision'] = copy.deepcopy(revision)
        task['rules'] += ' Revise only requested asset. Preserve all unmentioned characteristics; do not claim to see pixels.'
    return [{'role': 'system', 'content': skill},
            {'role': 'user', 'content': json.dumps(task, ensure_ascii=False, sort_keys=True)}]


def parse_prompts(raw, character):
    # Keep the frozen v1 rejection semantics; never rejudge an archived response.
    schema = json.loads((ROOT / 'skills/character-image-prompt/legacy/prompt-v1.schema.json').read_text(encoding='utf-8'))
    value = strict_json(raw)
    Draft202012Validator(schema).validate(value)
    if value['character_id'] != character['character_id'] or value['visual_style'] != character['visual_style']:
        raise ValueError('Character identity/style changed')
    anchors = character['appearance_anchors'] + character['costume_anchors'] + character['color_palette'] + [character['weapon_or_accessory']]
    if any(a not in value['identity_anchor'] or a not in value['consistency_constraints'] for a in anchors):
        raise ValueError('Character anchors omitted or modified')
    return value


def inspect_png(raw, expected_size=None):
    if not isinstance(raw, bytes) or not 40 < len(raw) <= 16 * 1024**2 or raw[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Invalid PNG signature/size')
    pos, idat, dimensions, ended = 8, [], None, False
    while pos < len(raw):
        if pos + 12 > len(raw):
            raise ValueError('Truncated PNG')
        size = struct.unpack('>I', raw[pos:pos+4])[0]
        kind = raw[pos+4:pos+8]
        data = raw[pos+8:pos+8+size]
        if pos+12+size > len(raw) or zlib.crc32(kind+data) != struct.unpack('>I', raw[pos+8+size:pos+12+size])[0]:
            raise ValueError('PNG chunk CRC/truncation')
        if dimensions is None and kind != b'IHDR':
            raise ValueError('PNG missing header')
        if kind == b'IHDR':
            if dimensions is not None or size != 13:
                raise ValueError('PNG header invalid')
            w, h, bits, color, comp, filt, interlace = struct.unpack('>IIBBBBB', data)
            if not 1 <= w <= 4096 or not 1 <= h <= 4096 or bits != 8 or color not in (2, 6) or any((comp, filt, interlace)):
                raise ValueError('Unsupported/bounded PNG format')
            dimensions = (w, h)
            expected_bytes = h * (1 + w * (3 if color == 2 else 4))
        elif kind == b'IDAT':
            idat.append(data)
        elif kind == b'IEND':
            if size or pos+12 != len(raw):
                raise ValueError('PNG trailing data')
            ended = True
        pos += size + 12
    if not ended or not idat:
        raise ValueError('PNG incomplete')
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(b''.join(idat), expected_bytes + 1)
    if len(pixels) != expected_bytes or not decoder.eof or decoder.unused_data:
        raise ValueError('PNG pixel stream incomplete/oversized')
    stride = expected_bytes // dimensions[1]
    if any(pixels[i] > 4 for i in range(0, len(pixels), stride)):
        raise ValueError('PNG invalid scanline filter')
    if expected_size is not None and dimensions != tuple(expected_size):
        raise ValueError('PNG dimensions mismatch')
    return {'width': dimensions[0], 'height': dimensions[1], 'sha256': sha(raw), 'size_bytes': len(raw)}


class CharacterCheckpoint(ArtifactCheckpoint):
    """PNG extension of existing StageArtifact/checkpoint manager; no parallel catalog."""
    def verify(self, row, manifest):
        if all(a.get('mime_type') == 'application/json' for a in manifest.get('artifacts', [])):
            return super().verify(row, manifest)
        core = {k: v for k, v in manifest.items() if k != 'manifest_sha256'}
        if manifest.get('schema_version') != 1 or sha(canonical(core)) != manifest.get('manifest_sha256'):
            raise StageConflict('Image manifest SHA mismatch')
        self.queue._manifest_binding(row, manifest)
        seen = set()
        for record in manifest['artifacts']:
            path = self._safe(self.root / record['path'])
            if (path.parent != self._directory(row) or record['artifact_id'] in seen or record['job_id'] != row.job_id
                    or record['stage_id'] != row.stage_id or record['execution_id'] != row.execution_id
                    or record['validation_status'] != self.queue.evidence_level or record['mime_type'] != 'image/png'):
                raise StageConflict('Image artifact binding invalid')
            seen.add(record['artifact_id'])
            if not path.is_file() or path.stat().st_size > self.max_bytes:
                raise StageConflict('Image file missing/oversized')
            info = inspect_png(path.read_bytes(), record['generation_parameters']['size'])
            if info['sha256'] != record['sha256'] or info['size_bytes'] != record['size_bytes']:
                raise StageConflict('Image artifact SHA/size mismatch')
        return manifest

    async def save_images(self, claim, images, *, lease=None, release_confirmation=None):
        async def authority():
            return await self.queue.assert_released_claim(claim, release_confirmation) if release_confirmation else await self.queue.assert_claim(claim, lease=lease)
        row = await authority()
        directory = self._directory(row)
        manifest_path = directory / 'manifest.json'
        if manifest_path.exists():
            saved = self.load(row)
            if [a['sha256'] for a in saved['artifacts']] != [sha(i['raw']) for i in images]:
                raise StageConflict('Immutable image checkpoint collision')
            return saved
        records = []
        for image in images:
            info = inspect_png(image['raw'], image['metadata']['size'])
            identity = str(uuid4())
            path = directory / (identity + '.png')
            self._atomic(path, image['raw'])
            records.append({'artifact_id': identity, 'job_id': row.job_id, 'stage_id': row.stage_id,
                'artifact_type': image['metadata']['asset_type'], 'path': path.relative_to(self.root).as_posix(),
                'sha256': info['sha256'], 'size_bytes': info['size_bytes'], 'mime_type': 'image/png',
                'generated_at': now().isoformat(), 'validation_status': self.queue.evidence_level,
                'generation_parameters': image['metadata'], 'execution_id': row.execution_id})
        manifest = {'schema_version': 1, 'evidence_level': self.queue.evidence_level,
            'binding': {k: getattr(row, k) for k in ('job_id', 'stage_id', 'execution_id', 'attempt',
                'claim_token', 'input_artifacts', 'lease_epoch', 'model_operation_id')}, 'artifacts': records}
        manifest['manifest_sha256'] = sha(canonical(manifest))
        await authority()
        self._atomic(manifest_path, canonical(manifest))
        return self.verify(row, manifest)


class PilotBudget(JobWorkloadBudget):
    """M3 scoped one-shot budget using the accepted C2.6 consumption/fencing code."""
    def __init__(self, directory, *, binding, lease, payload, process_identity, request_id):
        if lease.model_key != 'qwen_coder_16k' or payload.get('max_tokens') != 2048:
            raise ValueError('Pilot Qwen budget mismatch')
        self.directory = Path(directory).absolute() / binding['job_id']
        for parent in (self.directory, *self.directory.parents):
            if parent.is_symlink():
                raise ValueError('Symlink budget path')
        for key in ('job_id', 'stage_id', 'execution_id', 'claim_token', 'claim_owner'):
            if not re.fullmatch('[A-Za-z0-9_-]{1,100}', binding[key]):
                raise ValueError('Invalid pilot binding')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path, self.used = self.directory/'authorization.json', self.directory/'consumed.json'
        self._raw = canonical({'version': 1, 'purpose': 'm3r1_prompt_once', 'binding': binding,
            'lease': asdict(lease), 'request_id': request_id, 'process_identity': process_identity,
            'max_requests': 1, 'max_output_tokens': 2048, 'automatic_retries': 0,
            'payload': payload, 'payload_sha256': hashlib.sha256(canonical(payload)).hexdigest()})
        if self.path.exists():
            if self.path.read_bytes() != self._raw:
                raise ValueError('Pilot budget already bound')
        else:
            self._exclusive(self.path, self._raw)
