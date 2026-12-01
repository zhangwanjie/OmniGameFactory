"""Run fixed browser tests in an ephemeral, networkless, non-root container."""
import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

from app.harness.evidence import EvidenceStore
from app.harness.browser_fixtures import fixture_suite
from app.harness.phaser import validate_phaser_build
from app.harness.protocol import HarnessError
from app.harness.tools import ToolRunner, ToolSpec
from app.harness.workspace import BuildSnapshot, canonical, digest, no_links, read_regular, write_new

FIXTURE_HASH = 'd745c6abdf881e98e7abef9b3c80540c6e3ed41ea4bb0985a9c826958c38d5cd'
NAME = re.compile(r'^ogf-browser-[a-f0-9]{32}$')


def image_lock(repository):
    value = json.loads(read_regular(Path(repository) / 'tooling/browser-test/image-lock.json', 4096))
    if value.get('playwright') != '1.64.1' or value.get('architecture') != 'arm64' or not re.fullmatch(r'mcr.microsoft.com/playwright@sha256:[a-f0-9]{64}', value.get('registry_reference', '')) or not re.fullmatch(r'sha256:[a-f0-9]{64}', value.get('image_id', '')) or value.get('reference') != value.get('image_id'):
        raise HarnessError('Invalid pinned browser image')
    return value


async def docker_command(docker, config, *args, allow_missing=False):
    process = await asyncio.create_subprocess_exec(docker, '-H', 'unix:///var/run/docker.sock', '--config', str(config), *args,
        env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(config), 'LANG': 'C.UTF-8'},
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        if allow_missing and b'No such' in stderr:
            return None
        raise HarnessError('Local browser container operation failed: ' + stderr.decode(errors='replace')[-1000:])
    if len(stdout) > 256 * 1024:
        raise HarnessError('Container metadata exceeds its budget')
    return stdout


def container_arguments(repository, run_dir, input_dir, name, image, *, uid, gid):
    if not NAME.fullmatch(name) or uid <= 0 or gid < 0 or not re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        raise HarnessError('A dedicated non-root browser container is required')
    for path in [repository, run_dir, input_dir]:
        no_links(Path(path))
        if any(c in str(path) for c in [',', '\n', '\x00']):
            raise HarnessError('Invalid browser mount path')
    tool = Path(repository) / 'tooling/browser-test'
    return ['create', '--pull=never', '--name', name, '--label', 'org.omnigamefactory.browser=' + name,
        '--network=none', '--read-only', '--user', f'{uid}:{gid}', '--cap-drop=ALL',
        '--security-opt', 'no-new-privileges', '--security-opt', 'seccomp=' + str(tool / 'seccomp-profile.json'),
        '--pids-limit=256', '--memory=2g', '--cpus=2', '--shm-size=256m', '--ipc=private', '--init',
        '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m,mode=1777',
        '--mount', f'type=bind,src={tool},dst=/tool,readonly',
        '--mount', f'type=bind,src={input_dir},dst=/input,readonly',
        '--mount', f'type=bind,src={run_dir},dst=/output',
        '--workdir', '/output', '--env', 'HOME=/tmp', '--env', 'PLAYWRIGHT_BROWSERS_PATH=/ms-playwright',
        '--env', 'LANG=C.UTF-8', image, 'node', '/tool/run.mjs']


def verify_container(info, repository, run_dir, input_dir, name, lock, uid, gid):
    host = info['HostConfig']
    expected = {'/tool': (str(Path(repository) / 'tooling/browser-test'), False),
                '/input': (str(input_dir), False), '/output': (str(run_dir), True)}
    mounts = {m['Destination']: (m['Source'], m['RW']) for m in info['Mounts']}
    security = host.get('SecurityOpt', [])
    profiles = [item.removeprefix('seccomp=') for item in security if item.startswith('seccomp=')]
    expected_profile = json.loads(read_regular(Path(repository) / 'tooling/browser-test/seccomp-profile.json', 64 * 1024))
    if (info['Config'].get('User') != f'{uid}:{gid}' or uid <= 0
            or info['Image'] != lock['image_id'] or host.get('NetworkMode') != 'none'
            or host.get('Privileged') or not host.get('ReadonlyRootfs')
            or host.get('CapAdd') or 'ALL' not in host.get('CapDrop', [])
            or not any(item in {'no-new-privileges', 'no-new-privileges=true'} for item in security)
            or len(profiles) != 1 or json.loads(profiles[0]) != expected_profile
            or mounts != expected or len(info['Mounts']) != 3
            or host.get('Memory') != 2 * 1024**3 or host.get('PidsLimit') != 256
            or host.get('IpcMode') != 'private' or host.get('NanoCpus') != 2 * 10**9
            or info['Config'].get('Labels', {}).get('org.omnigamefactory.browser') != name):
        raise HarnessError('Created browser container does not match the host isolation policy')


async def remove_container(docker, config, name):
    if not NAME.fullmatch(name):
        raise HarnessError('Refusing cleanup of a non-task container')
    raw = await docker_command(docker, config, 'inspect', '--format', '{{json .Config.Labels}}', name, allow_missing=True)
    if raw is not None:
        labels = json.loads(raw)
        if labels.get('org.omnigamefactory.browser') != name:
            raise HarnessError('Container ownership label changed; cleanup refused')
        await docker_command(docker, config, 'rm', '--force', name)


def validate_result(run_dir, repository, contract, tool):
    value = json.loads(read_regular(run_dir / 'result.json', 256 * 1024))
    if value.get('schema_version') != '1' or value.get('playwright_version') != '1.64.1' or value.get('mode') != contract['mode'] or value.get('source_sha256') != contract.get('source_sha256') or value.get('deliverable') is not False:
        raise HarnessError('Browser report identity mismatch')
    sandbox = value.get('renderer_sandbox', [])
    outer = value.get('outer_process', {})
    outer_ok = (isinstance(outer.get('uid'),str) and outer['uid'].isdigit() and int(outer['uid']) > 0
        and outer.get('no_new_privs') == '1' and all(isinstance(outer.get(k),str) and re.fullmatch(r'0+',outer[k])
            for k in ['cap_eff','cap_prm','cap_bnd']))
    sandbox_ok = bool(sandbox) and all(isinstance(p.get('uid'), str) and p['uid'].isdigit() and int(p['uid']) > 0
        and p.get('seccomp') == '2' and p.get('no_new_privs') == '1' and p.get('no_sandbox') is False
        and isinstance(p.get('seccomp_filters'),str) and p['seccomp_filters'].isdigit()
        and isinstance(outer.get('seccomp_filters'),str) and outer['seccomp_filters'].isdigit()
        and int(p['seccomp_filters']) > int(outer['seccomp_filters']) for p in sandbox)
    artifacts = value.get('artifacts', [])
    names = set()
    for entry in artifacts:
        name = entry.get('path')
        if name not in {'startup.png', 'final.png', 'trace.zip'} or name in names:
            raise HarnessError('Unexpected browser evidence artifact')
        names.add(name)
        data = read_regular(run_dir / name, 32 * 1024 * 1024)
        if entry != {'path': name, 'sha256': digest(data), 'bytes': len(data)}:
            raise HarnessError('Browser artifact hash mismatch')
        if name.endswith('.png') and not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise HarnessError('Screenshot is not a PNG')
        if name.endswith('.zip') and not data.startswith(b'PK\x03\x04'):
            raise HarnessError('Trace is not a ZIP')
    if contract['mode'] == 'preflight':
        passed = tool['status'] == 'succeeded' and value.get('preflight_passed') is True and sandbox_ok and outer_ok
    else:
        suite = fixture_suite(repository, contract.get('frozen_plan_sha256', FIXTURE_HASH))
        if contract.get('suite', suite['name']) != suite['name']:
            raise HarnessError('Browser adapter does not match frozen requirements')
        catalog = Path(repository) / 'tooling/browser-test' / suite['catalog']
        cases = json.loads(read_regular(catalog, 64 * 1024))
        if value.get('suite_sha256') != digest(read_regular(catalog, 64 * 1024)):
            raise HarnessError('Browser test catalog hash mismatch')
        actual = value.get('cases', [])
        if [c.get('id') for c in actual] != [c['id'] for c in cases] or any(c.get('status') not in {'passed', 'failed', 'blocked'} for c in actual):
            raise HarnessError('Browser test inventory is incomplete or changed')
        if any(c.get('name') != spec['name'] or c.get('acceptance') != spec['acceptance'] for c, spec in zip(actual, cases)):
            raise HarnessError('Browser test meaning or acceptance mapping was changed')
        passed = (tool['status'] == 'succeeded' and value.get('browser_started') is True and sandbox_ok and outer_ok
                  and names == {'startup.png', 'final.png', 'trace.zip'} and not value.get('error')
                  and all(c['status'] == 'passed' for c in actual)
                  and not value.get('runtime_errors') and not value.get('console_errors')
                  and not value.get('network', {}).get('blocked') and not value.get('network', {}).get('failed'))
    # Host recomputes pass; a report's self-declared success is insufficient.
    if value.get('tests_passed') is True and not passed:
        raise HarnessError('Browser self-report contradicts host-required evidence')
    return value, passed


async def run_browser(workspace, repository, *, preflight=False, lease=None):
    if os.name != 'posix' or os.getuid() == 0:
        raise HarnessError('Browser execution requires the non-root DGX Linux account')
    repository = Path(repository).absolute()
    lock = image_lock(repository)
    docker = shutil.which('docker')
    if not docker:
        raise HarnessError('The local Docker runtime is unavailable')
    evidence = EvidenceStore(workspace)
    with (workspace.exclusive() if lease is None else nullcontext(lease)) as held_lease:
        workspace._require_lease(held_lease)
        run_id = uuid4().hex
        run_dir = workspace.meta / 'browser' / run_id
        no_links(run_dir)
        parent = run_dir.parent
        if parent.exists() and sum(1 for _ in parent.iterdir()) >= 16:
            raise HarnessError('Browser evidence quota reached; no automatic cleanup')
        run_dir.mkdir(parents=True)
        config = run_dir / 'docker-config'
        config.mkdir()
        build = None
        if preflight:
            input_dir = run_dir / 'empty-input'
            input_dir.mkdir()
            contract = {'mode': 'preflight', 'files': {}}
        else:
            report = json.loads(read_regular(workspace.root / 'report.json', 256 * 1024))
            source = workspace.snapshot()
            if report.get('source_sha256') != source.tree_sha256 or report.get('source_version') != source.version or report.get('game_built') is not True:
                raise HarnessError('Browser needs a successful build of the current exact source')
            matches = [item['payload'] for item in evidence.records() if item['event'] == 'attempt.finished' and item['payload'].get('attempt_id') == report.get('attempt_id')]
            if len(matches) != 1 or any(matches[0].get(key) != report.get(key) for key in ['source_sha256', 'source_version', 'build_directory', 'build_artifacts', 'tools']):
                raise HarnessError('Build report differs from the actual execution receipt')
            if not re.fullmatch(r'\.harness/builds/[a-f0-9]{32}', report.get('build_directory', '')):
                raise HarnessError('Unexpected browser build location')
            frozen = read_regular(workspace.root / 'frozen-plan.json', 128 * 1024)
            frozen_sha = digest(frozen)
            suite = fixture_suite(repository, frozen_sha)
            if report.get('frozen_plan_sha256') != frozen_sha:
                raise HarnessError('Build does not match the frozen requirements')
            build = BuildSnapshot(workspace.root / report['build_directory'], source,
                {'harness-source.json': digest(canonical(asdict(source)))})
            workspace.verify_build(build)
            files = validate_phaser_build(build, repository)
            input_dir = build.path / 'dist'
            contract = {'mode': 'gameplay', 'suite': suite['name'], 'files': {
                item['path']: {'sha256': item['sha256'], 'bytes': item['bytes']} for item in files},
                'source_sha256': source.tree_sha256, 'frozen_plan_sha256': frozen_sha}
        sealed = canonical(contract)
        write_new(run_dir / 'input-contract.json', sealed)
        name = 'ogf-browser-' + run_id
        record = lambda event, payload: evidence.append(event, {'browser_run_id': run_id,
            'source_sha256': contract.get('source_sha256'), **payload})
        record('browser.started', {'mode': contract['mode'], 'image': lock['reference'],
            'input_contract_sha256': digest(sealed), 'preview_transport': 'in_memory_route_fulfill',
            'network': 'none', 'chromium_sandbox_required': True,
            'trusted_tools': {name: digest(read_regular(repository / 'tooling/browser-test' / name, 128 * 1024))
                for name in ['run.mjs', 'observe.mjs', 'suite.mjs', 'cases.json', 'api-suite.mjs', 'api-cases.json', 'body-suite.mjs', 'body-cases.json', 'review-suite.mjs', 'review-cases.json', 'air-suite.mjs', 'air-cases.json', 'air-observation.json', 'package-lock.json', 'seccomp-profile.json']}})
        try:
            info = json.loads(await docker_command(docker, config, 'image', 'inspect', lock['reference']))[0]
            if info['Architecture'] != lock['architecture'] or info['Id'] != lock['image_id']:
                raise HarnessError('Pinned local browser image is missing or changed')
            args = container_arguments(repository, run_dir, input_dir, name, lock['reference'], uid=os.getuid(), gid=os.getgid())
            await docker_command(docker, config, *args)
            created = json.loads(await docker_command(docker, config, 'inspect', name))[0]
            verify_container(created, repository, run_dir, input_dir, name, lock, os.getuid(), os.getgid())
            runner = ToolRunner({'browser': ToolSpec((docker, '-H', 'unix:///var/run/docker.sock', '--config', str(config), 'start', '--attach', name), timeout_seconds=150, termination_grace=1)})
            tool = await runner.run('browser', run_dir, record=record)
            state = json.loads(await docker_command(docker, config, 'inspect', '--format', '{{json .State}}', name))
            if state['Running'] or state['ExitCode'] != 0:
                tool = {**tool, 'status': 'failed', 'container_exitcode': state['ExitCode']}
            if read_regular(run_dir / 'input-contract.json', 128 * 1024) != sealed:
                raise HarnessError('Browser input contract was changed')
            if build:
                workspace.verify_build(build)
                validate_phaser_build(build, repository)
            value, passed = validate_result(run_dir, repository, contract, tool)
            summary = {'browser_run_id': run_id, 'source_sha256': contract.get('source_sha256'),
                'browser_test_executed': bool(value.get('browser_started')), 'browser_played': value.get('browser_played', False),
                'tests_passed': passed, 'deliverable': False, 'mode': contract['mode'],
                'counts': {status: sum(c['status'] == status for c in value['cases']) for status in ['passed','failed','blocked']},
                'cases': [{'id': c['id'], 'status': c['status'], 'error': c.get('error')} for c in value['cases']],
                'runtime_errors': value.get('runtime_errors', []), 'error': value.get('error'),
                'result': (run_dir / 'result.json').relative_to(workspace.root).as_posix(),
                'result_sha256': digest(read_regular(run_dir / 'result.json', 256 * 1024)),
                'artifacts': value.get('artifacts', []), 'tool_status': tool['status']}
            record('browser.finished', summary)
            write_new(run_dir / 'summary.json', canonical(summary))
            return summary
        except asyncio.CancelledError:
            record('browser.cancelled', {'deliverable': False})
            raise
        except Exception as error:
            record('browser.rejected', {'error_type': type(error).__name__, 'deliverable': False})
            raise
        finally:
            # The Docker daemon outlives a killed client. Clean only this UUID and label.
            cleanup = asyncio.create_task(remove_container(docker, config, name))
            await asyncio.shield(cleanup)
            record('browser.cleaned', {'container': name, 'removed': True})
