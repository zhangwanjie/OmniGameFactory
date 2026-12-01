"""Host-owned Phaser template, compiler registry and independently checked outputs."""
import json
from pathlib import Path, PurePosixPath
import shutil

from app.harness.protocol import HarnessError, Proposal
from app.harness.tools import ToolSpec, ToolRunner
from app.harness.workspace import digest, no_links, read_regular

EDITABLE_SCENE = 'src/scenes/GameScene.js'
SOURCE_FILES = ('src/main.js', EDITABLE_SCENE)
PHASER_VERSION = '3.90.0'
ESBUILD_VERSION = '0.25.12'


def seed_template(workspace, repository, *, lease):
    repository = Path(repository)
    sources = {name: read_regular(repository / 'templates/phaser' / name, 256 * 1024) for name in SOURCE_FILES}
    snapshot = workspace.snapshot()
    if not snapshot.files:
        proposal = Proposal.parse({'schema_version': '1', 'summary': 'Host-owned Phaser template seed',
            'changes': [{'operation': 'create', 'path': name, 'base_sha256': None, 'content': data.decode('utf-8')}
                        for name, data in sources.items()], 'requested_checks': [], 'acceptance_ids': []})
        _, snapshot = workspace.apply(proposal, lease=lease)
    if set(snapshot.files) != set(SOURCE_FILES) or workspace.read('src/main.js').encode() != sources['src/main.js']:
        raise HarnessError('Task does not match the trusted H2 template scope')
    return snapshot


def phaser_tools(repository):
    repository = Path(repository).absolute()
    node = shutil.which('node')
    tool_root = repository / 'tooling/game-build'
    for dependency in ['esbuild', 'phaser']:
        file = tool_root / 'node_modules' / dependency / 'package.json'
        if not file.is_file():
            raise HarnessError('Trusted game build dependencies are not installed')
        package = json.loads(read_regular(file.resolve(), 64 * 1024))
        expected = ESBUILD_VERSION if dependency == 'esbuild' else PHASER_VERSION
        if package.get('version') != expected:
            raise HarnessError('Trusted game build dependency version mismatch')
    if not node:
        raise HarnessError('Node.js is required for Phaser builds')
    return ToolRunner({'compile': ToolSpec((str(Path(node).absolute()), str(tool_root / 'compile.mjs')), timeout_seconds=60)})


def validate_phaser_build(build, repository):
    repository = Path(repository)
    dist = build.path / 'dist'
    no_links(dist)
    manifest = json.loads(read_regular(dist / 'build-manifest.json', 64 * 1024))
    if manifest.get('kind') != 'phaser-browser-bundle' or manifest.get('schema_version') != '1' or manifest.get('source_sha256') != build.source.tree_sha256:
        raise HarnessError('Build manifest does not refer to the checked source')
    if manifest.get('engine') != {'name': 'phaser', 'version': PHASER_VERSION} or manifest.get('builder') != {'name': 'esbuild', 'version': ESBUILD_VERSION}:
        raise HarnessError('Build tool identity mismatch')
    tool_root = repository / 'tooling/game-build'
    if manifest.get('dependency_lock_sha256') != digest(read_regular(tool_root / 'package-lock.json', 256 * 1024)):
        raise HarnessError('Dependency lock hash mismatch')
    trusted = {name: read_regular(repository / 'templates/phaser' / name, 256 * 1024)
               for name in ['src/main.js', 'index.html', 'styles.css']}
    if manifest.get('trusted_template') != {'entry_sha256': digest(trusted['src/main.js']),
                                           'index_sha256': digest(trusted['index.html']),
                                           'styles_sha256': digest(trusted['styles.css'])}:
        raise HarnessError('Trusted template hash mismatch')
    expected_names = {'index.html', 'styles.css', 'game.js', 'game.css', 'vendor/phaser.min.js', 'vendor/PHASER-LICENSE.txt'}
    expected_names.update(name for name in build.source.files if name.startswith('assets/'))
    files = manifest.get('files')
    if not isinstance(files, dict) or set(files) != expected_names:
        raise HarnessError('Unexpected build output inventory')
    actual = set()
    for path in dist.rglob('*'):
        no_links(path)
        if path.is_file():
            actual.add(path.relative_to(dist).as_posix())
    if actual != expected_names | {'build-manifest.json'}:
        raise HarnessError('Unexpected file in build output directory')
    total, artifacts = 0, []
    runtime = (tool_root / 'node_modules/phaser/dist/phaser.min.js').resolve(strict=True)
    host_outputs = {'index.html': trusted['index.html'], 'styles.css': trusted['styles.css'],
                    'vendor/phaser.min.js': read_regular(runtime, 8 * 1024 * 1024),
                    'vendor/PHASER-LICENSE.txt': read_regular((tool_root / 'node_modules/phaser/LICENSE.md').resolve(strict=True), 64 * 1024)}
    for name in sorted(files):
        # Names were matched against a host-owned set before reading any output.
        path = dist / PurePosixPath(name)
        data = read_regular(path, 8 * 1024 * 1024)
        total += len(data)
        if total > 16 * 1024 * 1024 or files[name] != {'sha256': digest(data), 'bytes': len(data)}:
            raise HarnessError('Build output hash or byte budget mismatch')
        if name in host_outputs and data != host_outputs[name]:
            raise HarnessError('A host-owned runtime or template output was changed')
        artifacts.append({'path': name, 'sha256': digest(data), 'bytes': len(data)})
    return artifacts
