"""Host-only runtime identities and strict JSON; no Agent decisions or I/O."""
from dataclasses import dataclass
import hashlib
import json
import re

from app.harness.evidence_codec import calculate_canonical_sha256
from app.harness.protocol import HarnessError

MODEL = 'Qwen3-Coder-30B-A3B-Instruct-FP8'
CONTEXT = 8192
ORIGINAL_RESERVE = 256
SAFETY_RESERVE = 512
BUILDER_VERSION = 'skill-runtime-1'


class RuntimeBuildError(HarnessError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise RuntimeBuildError(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw):
    # Use the accepted codec's bounded parser to reject duplicate keys and NaN.
    calculate_canonical_sha256(raw, serialized=True)
    return json.loads(raw)


def checked_json(value):
    calculate_canonical_sha256(value)
    return strict_json(canonical(value))


def identifier(value):
    require(type(value) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', value),
        'INVALID_HOST_ID')
    return value


def hash_id(value):
    require(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value), 'INVALID_HOST_SHA')
    return value


@dataclass(frozen=True)
class RuntimeTask:
    task_id: str
    job_id: str | None
    agent_id: str
    task_types: tuple[str, ...]
    scope: str

    def __post_init__(self):
        identifier(self.task_id)
        if self.job_id is not None:
            identifier(self.job_id)
        require(type(self.agent_id) is str and type(self.scope) is str
            and type(self.task_types) is tuple and 1 <= len(self.task_types) <= 4
            and all(type(t) is str for t in self.task_types), 'INVALID_HOST_TASK_TYPES')

    @property
    def output_reserve(self):
        if self.agent_id == 'programmer' and self.task_types == ('function_body_repair',) and self.scope == 'function_body_v1':
            return 2048
        if (self.agent_id == 'reviewer' and self.scope == 'execution_text'
                and set(self.task_types) <= {'code_review', 'browser_evidence_review'}
                and len(set(self.task_types)) == len(self.task_types)):
            return 1536
        raise RuntimeBuildError('UNSUPPORTED_RUNTIME_SCOPE')

    def manifest(self):
        return {'task_id': self.task_id, 'job_id': self.job_id, 'agent_id': self.agent_id,
            'task_type': list(self.task_types), 'scope': self.scope}
