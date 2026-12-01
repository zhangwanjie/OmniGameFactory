"""Immutable, bounded source snapshots with an atomic current-version pointer.

The application chooses the task root. The model can name only allowlisted
source files. Failed writes leave an unpromoted version, never half a batch.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from app.harness.protocol import HASH, HarnessError, Limits, Proposal, source_path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def no_links(path):
    """Reject symbolic links and Windows reparse points, including ancestors."""
    for part in reversed([path, *path.parents]):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise HarnessError('Links and reparse points are not allowed in task paths')


def read_regular(path, limit):
    no_links(path)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise HarnessError('Expected a bounded regular file without hard links')
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise HarnessError('File grew beyond its read limit')
        return data


def write_new(path, content):
    no_links(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    no_links(path.parent)
    with path.open('xb') as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def atomic_json(path, value):
    no_links(path)
    temporary = path.parent / ('.write-' + uuid4().hex + '.tmp')
    write_new(temporary, canonical(value))
    os.replace(temporary, path)
    if os.name == 'posix':
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@dataclass(frozen=True)
class Snapshot:
    version: str
    tree_sha256: str
    files: dict


@dataclass(frozen=True)
class BuildSnapshot:
    path: Path
    source: Snapshot
    host_files: dict = field(default_factory=dict)


class Workspace:
    def __init__(self, root, limits=None):
        self.root = Path(root).absolute()
        self.limits = limits or Limits()
        if '..' in self.root.parts:
            raise HarnessError('Task root must be canonical')
        no_links(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta = self.root / '.harness'
        for folder in ['', 'versions', 'builds', 'evidence']:
            path = self.meta / folder
            no_links(path)
            path.mkdir(exist_ok=True)
        self._lease = None
        with self.exclusive():
            pointer = self.meta / 'current.json'
            if not pointer.exists():
                snapshot = self._save({})
                atomic_json(pointer, asdict(snapshot))
            self.snapshot()

    @contextmanager
    def exclusive(self):
        lock = self.meta / 'writer.lock'
        no_links(lock)
        try:
            descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as error:
            raise HarnessError('Task already has an executor; stale locks require inspection') from error
        token = uuid4().hex
        info = os.fstat(descriptor)
        os.write(descriptor, token.encode('ascii'))
        os.close(descriptor)
        self._lease = token
        try:
            yield token
        finally:
            self._lease = None
            no_links(lock)
            current = lock.stat()
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or read_regular(lock, 128) != token.encode('ascii'):
                raise HarnessError('Executor lock was changed; refusing to remove it')
            lock.unlink()

    def _require_lease(self, lease):
        if not lease or lease != self._lease or read_regular(self.meta / 'writer.lock', 128).decode() != lease:
            raise HarnessError('A live task lease is required')

    def _allocate(self, kind, limit):
        directory = self.meta / kind
        no_links(directory)
        if sum(1 for _ in directory.iterdir()) >= limit:
            raise HarnessError('Task snapshot quota reached; retain or archive explicitly')
        version = uuid4().hex
        path = directory / version
        path.mkdir()
        return version, path

    def _save(self, contents):
        if len(contents) > self.limits.max_source_files or sum(map(len, contents.values())) > self.limits.max_source_bytes:
            raise HarnessError('Source snapshot exceeds project limits')
        version, directory = self._allocate('versions', self.limits.max_versions)
        files = {}
        for name, content in sorted(contents.items()):
            source_path(name)
            files[name] = {'sha256': digest(content), 'bytes': len(content)}
        snapshot = Snapshot(version, digest(canonical(files)), files)
        self._validated(asdict(snapshot))
        for name, content in sorted(contents.items()):
            write_new(directory / name, content)
        write_new(directory / 'manifest.json', canonical(asdict(snapshot)))
        return snapshot

    def _validated(self, data):
        if not isinstance(data, dict) or set(data) != {'version', 'tree_sha256', 'files'} or not isinstance(data['version'], str) or len(data['version']) != 32 or any(c not in '0123456789abcdef' for c in data['version']):
            raise HarnessError('Invalid current source pointer')
        if len(canonical(data)) > 128 * 1024:
            raise HarnessError('Source manifest exceeds its metadata budget')
        if not isinstance(data['files'], dict) or digest(canonical(data['files'])) != data['tree_sha256']:
            raise HarnessError('Source manifest integrity check failed')
        if len(data['files']) > self.limits.max_source_files:
            raise HarnessError('Too many files in source manifest')
        total, names = 0, set()
        for name, entry in data['files'].items():
            source_path(name)
            if name.casefold() in names or not isinstance(entry, dict) or set(entry) != {'sha256', 'bytes'}:
                raise HarnessError('Invalid source manifest entry')
            names.add(name.casefold())
            if not isinstance(entry['sha256'], str) or not HASH.fullmatch(entry['sha256']) or type(entry['bytes']) is not int or not 0 <= entry['bytes'] <= self.limits.max_file_bytes:
                raise HarnessError('Invalid source file metadata')
            total += entry['bytes']
        if total > self.limits.max_source_bytes:
            raise HarnessError('Source snapshot exceeds project budget')
        return Snapshot(**data)

    def snapshot(self):
        data = json.loads(read_regular(self.meta / 'current.json', 128 * 1024))
        snapshot = self._validated(data)
        manifest = json.loads(read_regular(self.meta / 'versions' / snapshot.version / 'manifest.json', 128 * 1024))
        if data != manifest:
            raise HarnessError('Current pointer differs from its source manifest')
        return snapshot

    def _contents(self, snapshot):
        snapshot = self._validated(asdict(snapshot))
        contents = {}
        for name, entry in snapshot.files.items():
            content = read_regular(self.meta / 'versions' / snapshot.version / name, self.limits.max_file_bytes)
            if digest(content) != entry['sha256'] or len(content) != entry['bytes']:
                raise HarnessError('Source content differs from its recorded SHA256')
            contents[name] = content
        return contents

    def read(self, name):
        source_path(name)
        current = self.snapshot()
        if name not in current.files:
            raise HarnessError('File is not part of the current source version')
        return self._contents(current)[name].decode('utf-8')

    def stage(self, proposal, *, lease, expected_tree_sha256=None):
        """Persist a candidate without changing the current source pointer."""
        self._require_lease(lease)
        # Revalidate even typed instances; trusted callers cannot bypass limits accidentally.
        proposal = Proposal.parse({'schema_version': '1', 'summary': proposal.summary,
                                   'changes': [asdict(c) for c in proposal.changes],
                                   'requested_checks': list(proposal.requested_checks),
                                   'acceptance_ids': list(proposal.acceptance_ids)}, self.limits)
        before = self.snapshot()
        if expected_tree_sha256 is not None and before.tree_sha256 != expected_tree_sha256:
            raise HarnessError('Stale source tree; regenerate the change request')
        contents = self._contents(before)
        for change in proposal.changes:
            collision = next((name for name in contents if name.casefold() == change.path.casefold()), None)
            if change.operation == 'create' and collision is not None:
                raise HarnessError('Create would overwrite an existing file')
            if change.operation == 'replace' and (collision != change.path or digest(contents[change.path]) != change.base_sha256):
                raise HarnessError('Replacement base hash does not match the current source')
            contents[change.path] = change.content.encode('utf-8')
        # Validate directory/file prefix collisions before writing anything.
        names = set(name.casefold() for name in contents)
        if any(any('/'.join(name.split('/')[:i]) in names for i in range(1, len(name.split('/')))) for name in names):
            raise HarnessError('File/directory source path collision')
        after = self._save(contents)
        return before, after

    def promote(self, candidate, *, lease, expected_tree_sha256):
        self._require_lease(lease)
        if self.snapshot().tree_sha256 != expected_tree_sha256:
            raise HarnessError('Current source changed before candidate promotion')
        manifest = json.loads(read_regular(self.meta / 'versions' / candidate.version / 'manifest.json', 128 * 1024))
        if manifest != asdict(candidate):
            raise HarnessError('Candidate manifest changed before promotion')
        self._contents(candidate)
        atomic_json(self.meta / 'current.json', asdict(candidate))

    def apply(self, proposal, *, lease, expected_tree_sha256=None):
        before, after = self.stage(proposal, lease=lease, expected_tree_sha256=expected_tree_sha256)
        self.promote(after, lease=lease, expected_tree_sha256=before.tree_sha256)
        return before, after

    def prepare_build(self, *, lease, source=None):
        self._require_lease(lease)
        source = source or self.snapshot()
        manifest = json.loads(read_regular(self.meta / 'versions' / source.version / 'manifest.json', 128 * 1024))
        if manifest != asdict(source):
            raise HarnessError('Build source manifest mismatch')
        contents = self._contents(source)
        _, destination = self._allocate('builds', self.limits.max_builds)
        for name, data in contents.items():
            write_new(destination / name, data)
        contract = canonical(asdict(source))
        write_new(destination / 'harness-source.json', contract)
        return BuildSnapshot(destination, source, {'harness-source.json': digest(contract)})

    def verify_build(self, build):
        no_links(build.path)
        if build.path.parent != self.meta / 'builds':
            raise HarnessError('Unexpected build directory')
        for name, expected_hash in build.host_files.items():
            if name != 'harness-source.json' or digest(read_regular(build.path / name, 128 * 1024)) != expected_hash:
                raise HarnessError('A tool changed a host-owned build contract')
        snapshot = self._validated(asdict(build.source))
        actual = set()
        for folder in ['src', 'assets']:
            no_links(build.path / folder)
            if (build.path / folder).exists():
                for path in (build.path / folder).rglob('*'):
                    no_links(path)
                    if path.is_file():
                        actual.add(path.relative_to(build.path).as_posix())
        if actual != set(snapshot.files):
            raise HarnessError('A tool added or removed source files under test')
        for name, entry in snapshot.files.items():
            content = read_regular(build.path / name, self.limits.max_file_bytes)
            if digest(content) != entry['sha256']:
                raise HarnessError('A tool changed the source under test')

    def restore(self, version, *, lease):
        self._require_lease(lease)
        if not isinstance(version, str) or len(version) != 32 or any(c not in '0123456789abcdef' for c in version):
            raise HarnessError('Invalid source version')
        path = self.meta / 'versions' / version / 'manifest.json'
        data = json.loads(read_regular(path, 128 * 1024))
        target = self._validated(data)
        if target.version != version:
            raise HarnessError('Invalid restore manifest')
        self._contents(target)
        atomic_json(self.meta / 'current.json', asdict(target))
        return target
