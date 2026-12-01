"""Strict, bounded model-to-host file change protocol (no side effects)."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re
import unicodedata


class HarnessError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    max_changes: int = 16
    max_file_bytes: int = 256 * 1024
    max_change_bytes: int = 1024 * 1024
    max_source_bytes: int = 2 * 1024 * 1024
    max_source_files: int = 128
    max_versions: int = 32
    max_builds: int = 32

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in vars(self).values()):
            raise HarnessError('Limits must be positive integers')


HASH = re.compile(r'^[0-9a-f]{64}$')
CHECKS = frozenset({'syntax', 'compile', 'unit', 'browser', 'static'})
DEVICE = re.compile(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$', re.I)


def source_path(value):
    if not isinstance(value, str) or not value or len(value) > 240:
        raise HarnessError('Invalid source path')
    if unicodedata.normalize('NFC', value) != value or any(ord(c) < 32 for c in value):
        raise HarnessError('Non-canonical source path')
    if any(character in value for character in '\\:*?"<>|'):
        raise HarnessError('Only workspace-relative POSIX paths are accepted')
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or len(path.parts) < 2:
        raise HarnessError('Source path must be canonical and workspace-relative')
    for part in path.parts:
        if part in {'.', '..'} or part.startswith('.') or part.strip() != part or part.endswith('.') or DEVICE.fullmatch(part):
            raise HarnessError('Reserved source path')
    allowed = {'src': {'.js', '.ts', '.css', '.json'}, 'assets': {'.json', '.svg', '.txt'}}
    if path.parts[0] not in allowed or path.suffix.lower() not in allowed[path.parts[0]]:
        raise HarnessError('Path is outside the editable source allowlist')
    if path.name.lower() == 'package.json' or path.name.lower().startswith(('tsconfig', 'vite.config', 'webpack.config')):
        raise HarnessError('Build and dependency configuration is host-owned')
    return value


@dataclass(frozen=True)
class FileChange:
    operation: str
    path: str
    content: str
    base_sha256: str | None


@dataclass(frozen=True)
class Proposal:
    summary: str
    changes: tuple[FileChange, ...]
    requested_checks: tuple[str, ...]
    acceptance_ids: tuple[str, ...]

    @classmethod
    def parse(cls, data, limits=None):
        limits = limits or Limits()
        required = {'schema_version', 'summary', 'changes', 'requested_checks', 'acceptance_ids'}
        if not isinstance(data, dict) or set(data) != required or data['schema_version'] != '1':
            raise HarnessError('Unsupported or malformed change protocol')
        summary = data['summary']
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 1000:
            raise HarnessError('Invalid proposal summary')
        if not isinstance(data['changes'], list) or not 1 <= len(data['changes']) <= limits.max_changes:
            raise HarnessError('Change count exceeds limits')
        changes, seen, total = [], set(), 0
        for item in data['changes']:
            if not isinstance(item, dict) or set(item) != {'operation', 'path', 'base_sha256', 'content'}:
                raise HarnessError('Malformed file change')
            name = source_path(item['path'])
            if name.casefold() in seen:
                raise HarnessError('Duplicate or case-colliding paths')
            seen.add(name.casefold())
            operation, base, content = item['operation'], item['base_sha256'], item['content']
            if not isinstance(operation, str) or operation not in {'create', 'replace'} or not isinstance(content, str):
                raise HarnessError('Only text create/replace operations are supported')
            if operation == 'create' and base is not None:
                raise HarnessError('Create requires a null base hash')
            if operation == 'replace' and (not isinstance(base, str) or not HASH.fullmatch(base)):
                raise HarnessError('Replace requires the exact base SHA256')
            try:
                size = len(content.encode('utf-8'))
            except UnicodeError as error:
                raise HarnessError('Source must be valid UTF-8') from error
            total += size
            if size > limits.max_file_bytes or total > limits.max_change_bytes:
                raise HarnessError('Proposed content exceeds byte limits')
            changes.append(FileChange(operation, name, content, base))
        checks = data['requested_checks']
        if not isinstance(checks, list) or len(checks) > len(CHECKS) or any(not isinstance(v, str) or v not in CHECKS for v in checks):
            raise HarnessError('Unknown check name; commands are not accepted')
        if len(set(checks)) != len(checks):
            raise HarnessError('Duplicate check name')
        ids = data['acceptance_ids']
        if not isinstance(ids, list) or len(ids) > 64 or any(not isinstance(v, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', v) for v in ids):
            raise HarnessError('Invalid acceptance IDs')
        if len(set(ids)) != len(ids):
            raise HarnessError('Duplicate acceptance ID')
        return cls(summary, tuple(changes), tuple(checks), tuple(ids))
