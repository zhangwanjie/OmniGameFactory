"""Standalone C2 evidence codec. No files, model calls or workflow integration.

Native JSON values are accepted by default. Use serialized=True to parse raw
UTF-8 JSON without losing duplicate-key information. decode_evidence accepts
either a native envelope or serialized JSON. All returned trees are detached.
This module's canonical digests never replace the host evidence_sha256 rule.
"""
from collections import Counter
from dataclasses import dataclass
import copy
import hashlib
import json
import math

from app.harness.protocol import HarnessError

VERSION = 'evidence-tables-shared-v1'
C2_ENCODING_NOTE = (
    'Decode actual_execution recursively: {"$s":i}=strings[i]; '
    '{"$o":[i,values]} pairs schemas[i] keys with values; {"$v":i}=shared[i]. '
    'Shared definitions have no $v links. Indices are serialization metadata, '
    'never test IDs. Every original evidence value and the output contract are preserved.')
_TAGS = frozenset({'$s', '$o', '$v'})
_FIELDS = frozenset({'encoding', 'strings', 'schemas', 'shared', 'data'})


class EvidenceCodecError(HarnessError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(f'{code}: {message}')


def _invalid(message):
    raise EvidenceCodecError('EVIDENCE_CODEC_INVALID', message)


def _limit(message):
    raise EvidenceCodecError('EVIDENCE_CODEC_LIMIT', message)


@dataclass(frozen=True)
class CodecLimits:
    """Host-only limits; depths count root as zero, nodes include object keys.

    Limits apply to both the envelope and the expanded tree. Shared templates
    also have an aggregate decoded byte/node cap. max_work_bytes bounds cached
    canonical subtree texts per encoding pass, not model context tokens.
    """
    max_depth: int = 64
    max_nodes: int = 50_000
    max_string_bytes: int = 128 * 1024
    max_encoded_bytes: int = 256 * 1024
    max_decoded_bytes: int = 256 * 1024
    max_work_bytes: int = 16 * 1024 * 1024
    max_integer_digits: int = 1024

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in vars(self).values()):
            _invalid('Limits must be positive host integers')
        if self.max_depth > 128 or self.max_integer_digits > 4096:
            _invalid('Depth or integer limit exceeds the implementation ceiling')


DEFAULT_LIMITS = CodecLimits()


def _limits(value):
    if type(value) is not CodecLimits:
        _invalid('An explicit host CodecLimits is required')
    return value


def _text_size(value, limits):
    if type(value) is not str:
        _invalid('Object keys and text must be plain strings')
    if len(value) > limits.max_string_bytes:
        _limit('String exceeds UTF-8 byte limit')
    try:
        size = len(value.encode('utf-8', errors='strict'))
    except UnicodeError as error:
        raise EvidenceCodecError('EVIDENCE_CODEC_INVALID', 'Invalid Unicode scalar') from error
    if size > limits.max_string_bytes:
        _limit('String exceeds UTF-8 byte limit')


def _integer(value, limits):
    if value.bit_length() > limits.max_integer_digits * 4:
        _limit('Integer digit limit exceeded')
    if len(str(value).lstrip('-')) > limits.max_integer_digits:
        _limit('Integer digit limit exceeded')


def _walk(value, limits, *, source=False):
    """Validate before recursive JSON serialization, including cyclic/DAG input."""
    active = set()
    count = 0
    stack = [(value, 0, False)]
    while stack:
        item, depth, leaving = stack.pop()
        if leaving:
            active.remove(id(item))
            continue
        count += 1
        if count > limits.max_nodes or depth > limits.max_depth:
            _limit('JSON node or depth limit exceeded')
        kind = type(item)
        if kind in (dict, list):
            if id(item) in active:
                _invalid('Cyclic native JSON value')
            active.add(id(item))
            stack.append((item, depth, True))
            if kind is dict:
                for key in item:
                    _text_size(key, limits)
                if source and _TAGS.intersection(item):
                    _invalid('Original evidence collides with reserved codec markers')
                count += len(item)
                if count > limits.max_nodes:
                    _limit('JSON node limit exceeded')
                children = item.values()
            else:
                children = item
            # Bound the pending stack as well as the visited node count.
            if len(item) + len(stack) > 2 * limits.max_nodes:
                _limit('JSON container exceeds node limit')
            stack.extend((child, depth + 1, False) for child in children)
        elif kind is str:
            _text_size(item, limits)
        elif kind is int:
            _integer(item, limits)
        elif kind is float:
            if not math.isfinite(item):
                _invalid('Non-finite numbers are not JSON evidence')
        elif item is not None and kind is not bool:
            _invalid('Only plain JSON types are supported')


def _canonical(value, maximum):
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False)
    chunks = []
    size = 0
    for text in encoder.iterencode(value):
        if len(text) > maximum - size:
            _limit('Canonical JSON byte limit exceeded')
        chunk = text.encode('utf-8', errors='strict')
        size += len(chunk)
        if size > maximum:
            _limit('Canonical JSON byte limit exceeded')
        chunks.append(chunk)
    return b''.join(chunks)


def _validated(value, limits, maximum, *, source=False):
    _walk(value, limits, source=source)
    return _canonical(value, maximum)


def _parse(text, limits, maximum):
    if type(text) not in (str, bytes):
        _invalid('Serialized input must be UTF-8 bytes or text')
    if len(text) > maximum:
        _limit('Serialized JSON byte limit exceeded')
    try:
        raw = text.encode('utf-8', errors='strict') if type(text) is str else text
        if len(raw) > maximum:
            _limit('Serialized JSON byte limit exceeded')
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError as error:
        raise EvidenceCodecError('EVIDENCE_CODEC_INVALID', 'Invalid UTF-8 JSON') from error
    # Reject deep serialized structures before invoking the recursive parser.
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            if depth > limits.max_depth + 1:
                _limit('Serialized JSON depth limit exceeded')
        elif char in ']}':
            depth -= 1

    def pairs(items):
        result = {}
        for key, val in items:
            if key in result:
                _invalid('Duplicate JSON key')
            result[key] = val
        return result

    def integer(token):
        if len(token.lstrip('-')) > limits.max_integer_digits:
            _limit('Integer digit limit exceeded')
        return int(token)

    def constant(token):
        _invalid('Non-finite JSON constant')

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_int=integer,
            parse_constant=constant)
    except EvidenceCodecError:
        raise
    except (ValueError, RecursionError) as error:
        raise EvidenceCodecError('EVIDENCE_CODEC_INVALID', 'Malformed JSON') from error


def _input(value, serialized, limits, maximum, *, source=False):
    if type(serialized) is not bool:
        _invalid('serialized must be a host boolean')
    value = _parse(value, limits, maximum) if serialized else value
    raw = _validated(value, limits, maximum, source=source)
    return value, raw


def _encode(value, limits):
    strings = Counter()
    shapes = Counter()
    subtrees = Counter()
    objects = {}
    texts = {}
    work = 0

    def text(item):
        nonlocal work
        identity = id(item)
        if identity not in texts:
            raw = _canonical(item, limits.max_decoded_bytes)
            work += len(raw)
            if work > limits.max_work_bytes:
                _limit('Canonical subtree work limit exceeded')
            texts[identity] = raw.decode('utf-8')
        return texts[identity]

    def visit(item):
        if type(item) is str:
            strings[item] += 1
        elif type(item) in (dict, list):
            key = text(item)
            if len(key) >= 120:
                subtrees[key] += 1
                objects[key] = item
            if type(item) is dict:
                shapes[tuple(sorted(item))] += 1
            for child in item.values() if type(item) is dict else item:
                visit(child)

    visit(value)
    string_table = sorted(s for s, n in strings.items() if n >= 2 and len(s) >= 40)
    schema_table = sorted(k for k, n in shapes.items() if n >= 2 and len(k) >= 3)
    blocked = set()

    def block_children(item):
        for child in item.values() if type(item) is dict else item:
            if type(child) in (dict, list):
                blocked.add(text(child))
                block_children(child)

    selected = []
    for key in sorted((k for k, n in subtrees.items() if n >= 2), key=lambda k: (-len(k), k)):
        if key not in blocked:
            selected.append(key)
            block_children(objects[key])
    selected.sort()
    si = {s: i for i, s in enumerate(string_table)}
    oi = {k: i for i, k in enumerate(schema_table)}
    vi = {k: i for i, k in enumerate(selected)}

    def encode(item, sharing=True):
        if type(item) in (dict, list) and sharing and text(item) in vi:
            return {'$v': vi[text(item)]}
        if type(item) is str and item in si:
            return {'$s': si[item]}
        if type(item) is list:
            return [encode(x, sharing) for x in item]
        if type(item) is dict:
            keys = tuple(sorted(item))
            if keys in oi:
                return {'$o': [oi[keys], [encode(item[k], sharing) for k in keys]]}
            return {k: encode(item[k], sharing) for k in keys}
        return item

    return {'encoding': VERSION, 'strings': string_table,
        'schemas': [list(k) for k in schema_table],
        'shared': [encode(objects[k], False) for k in selected], 'data': encode(value)}


def encode_evidence(evidence, *, serialized=False, limits=DEFAULT_LIMITS):
    """Encode host-frozen JSON, rejecting source tags; never mutate evidence."""
    limits = _limits(limits)
    value, _ = _input(evidence, serialized, limits, limits.max_decoded_bytes, source=True)
    encoded = _encode(value, limits)
    _validated(encoded, limits, limits.max_encoded_bytes)
    return encoded


class _Expansion:
    """Charge expanded costs before allocating/cloning a referenced subtree."""
    def __init__(self, limits):
        self.limits = limits
        self.nodes = self.bytes = 0

    def reserve(self, nodes, size, depth):
        if (self.nodes + nodes > self.limits.max_nodes
                or self.bytes + size > self.limits.max_decoded_bytes
                or depth > self.limits.max_depth):
            _limit('Decoded expansion exceeds node, byte or depth limit')
        self.nodes += nodes
        self.bytes += size


def _metrics(value, limits):
    nodes = depth = 0
    stack = [(value, 0)]
    while stack:
        item, level = stack.pop()
        depth = max(depth, level)
        nodes += 1
        if type(item) is dict:
            nodes += len(item)
            stack.extend((v, level + 1) for v in item.values())
        elif type(item) is list:
            stack.extend((v, level + 1) for v in item)
    return nodes, len(_canonical(value, limits.max_decoded_bytes)), depth


def decode_evidence(encoded, *, limits=DEFAULT_LIMITS):
    """Strictly decode a canonical C2 envelope. No model-supplied trust mapping.

    This verifies serialization, not authenticity. Use verify_roundtrip with
    the separately held frozen original before treating decoded data as evidence.
    """
    limits = _limits(limits)
    env, envelope_raw = _input(encoded, type(encoded) in (str, bytes), limits, limits.max_encoded_bytes)
    if type(env) is not dict or set(env) != _FIELDS or env['encoding'] != VERSION:
        _invalid('Invalid C2 envelope fields or version')
    strings, schemas, shared = env['strings'], env['schemas'], env['shared']
    if (type(strings) is not list or any(type(s) is not str or len(s) < 40 for s in strings)
            or strings != sorted(set(strings))):
        _invalid('Invalid or noncanonical string table')
    if (type(schemas) is not list or any(type(k) is not list or len(k) < 3
            or any(type(s) is not str for s in k) or k != sorted(set(k)) for k in schemas)):
        _invalid('Invalid schema columns')
    if schemas != [list(k) for k in sorted(set(tuple(k) for k in schemas))] or type(shared) is not list:
        _invalid('Invalid schema or shared table')
    used_s, used_o, used_v = set(), set(), Counter()
    templates, metrics = [], []

    def index(value, table):
        if type(value) is not int or not 0 <= value < len(table):
            _invalid('Invalid codec index')
        return value

    def scalar(item):
        return len(_canonical(item, limits.max_decoded_bytes))

    def decode(item, budget, depth=0, sharing=True):
        if type(item) is dict and _TAGS.intersection(item):
            if len(item) != 1:
                _invalid('Reserved marker contains extra fields')
            if '$v' in item:
                if not sharing:
                    _invalid('Shared definitions cannot contain shared links')
                i = index(item['$v'], shared)
                n, size, height = metrics[i]
                budget.reserve(n, size, depth + height)
                used_v[i] += 1
                return copy.deepcopy(templates[i])
            if '$s' in item:
                i = index(item['$s'], strings)
                used_s.add(i)
                budget.reserve(1, scalar(strings[i]), depth)
                return strings[i]
            row = item['$o']
            if type(row) is not list or len(row) != 2:
                _invalid('Invalid schema row')
            i = index(row[0], schemas)
            values = row[1]
            if type(values) is not list or len(values) != len(schemas[i]):
                _invalid('Schema row width mismatch')
            used_o.add(i)
            keys = schemas[i]
            size = 2 + max(0, len(keys) - 1) + sum(scalar(k) + 1 for k in keys)
            budget.reserve(1 + len(keys), size, depth)
            return {k: decode(v, budget, depth + 1, sharing) for k, v in zip(keys, values)}
        if type(item) is dict:
            size = 2 + max(0, len(item) - 1) + sum(scalar(k) + 1 for k in item)
            budget.reserve(1 + len(item), size, depth)
            return {k: decode(v, budget, depth + 1, sharing) for k, v in item.items()}
        if type(item) is list:
            budget.reserve(1, 2 + max(0, len(item) - 1), depth)
            return [decode(v, budget, depth + 1, sharing) for v in item]
        budget.reserve(1, scalar(item), depth)
        return item

    template_budget = _Expansion(limits)
    for definition in shared:
        value = decode(definition, template_budget, sharing=False)
        if type(value) not in (dict, list):
            _invalid('Shared definition must restore a JSON container')
        templates.append(value)
        metrics.append(_metrics(value, limits))
    template_texts = [_canonical(v, limits.max_decoded_bytes).decode('utf-8') for v in templates]
    if (any(len(t) < 120 for t in template_texts)
            or template_texts != sorted(set(template_texts))):
        _invalid('Noncanonical or duplicate shared definitions')
    result = decode(env['data'], _Expansion(limits))
    if (used_s != set(range(len(strings))) or used_o != set(range(len(schemas)))
            or set(used_v) != set(range(len(shared))) or any(n < 2 for n in used_v.values())):
        _invalid('Unused or invalid table definition')
    _validated(result, limits, limits.max_decoded_bytes, source=True)
    canonical_env = encode_evidence(result, limits=limits)
    if _canonical(canonical_env, limits.max_encoded_bytes) != envelope_raw:
        _invalid('Encoding is not the deterministic C2 representation')
    return result


def calculate_canonical_sha256(value, *, serialized=False, limits=DEFAULT_LIMITS):
    """Digest strict canonical JSON; does not inspect or replace evidence_sha256."""
    limits = _limits(limits)
    _, raw = _input(value, serialized, limits, max(limits.max_encoded_bytes, limits.max_decoded_bytes))
    return hashlib.sha256(raw).hexdigest()


def verify_roundtrip(original, encoded, *, original_serialized=False, limits=DEFAULT_LIMITS):
    """Require exact canonical equality with a separately held host original.

    Returns a receipt of canonical digests, not a Reviewer/approval decision.
    Native Python equality is insufficient (True == 1 and 1 == 1.0).
    """
    limits = _limits(limits)
    _, before = _input(original, original_serialized, limits, limits.max_decoded_bytes, source=True)
    restored = decode_evidence(encoded, limits=limits)
    after = _validated(restored, limits, limits.max_decoded_bytes, source=True)
    if before != after:
        raise EvidenceCodecError('EVIDENCE_CODEC_MISMATCH', 'Decoded evidence differs from frozen original')
    return {'equal': True, 'original_canonical_sha256': hashlib.sha256(before).hexdigest(),
        'decoded_canonical_sha256': hashlib.sha256(after).hexdigest(),
        'encoded_canonical_sha256': calculate_canonical_sha256(encoded,
            serialized=type(encoded) in (str, bytes), limits=limits)}
