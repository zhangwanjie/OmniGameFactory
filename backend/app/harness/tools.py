"""Run host-registered argv on DGX Linux with bounded output and process cleanup.

This is a process supervisor, not an OS security sandbox. Only host-owned
commands may be registered. Generated game code is not executed as Python/Node.
"""
import asyncio
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import signal
import time

from app.harness.evidence import utc_now
from app.harness.protocol import CHECKS, HarnessError
from app.harness.workspace import no_links


@dataclass(frozen=True)
class ToolSpec:
    argv: tuple[str, ...]
    timeout_seconds: float = 30
    max_output_bytes: int = 8 * 1024
    termination_grace: float = 0.5

    def __post_init__(self):
        if not isinstance(self.argv, tuple) or not self.argv or any(not isinstance(v, str) or '\x00' in v for v in self.argv):
            raise HarnessError('Tool argv must be a fixed tuple of strings')
        if not Path(self.argv[0]).is_absolute():
            raise HarnessError('Tool executable must be chosen by its absolute path')
        if sum(len(value.encode('utf-8')) for value in self.argv) > 8192:
            raise HarnessError('Tool argv exceeds host limits')
        if type(self.max_output_bytes) is not int or not 1 <= self.max_output_bytes <= 8192:
            raise HarnessError('Output capture exceeds host limits')
        if not 0 < self.timeout_seconds <= 300 or not 0 < self.termination_grace <= 5:
            raise HarnessError('Tool budget exceeds host limits')


class Capture:
    def __init__(self, limit):
        self.limit = limit
        self.buffer = bytearray()
        self.total = 0
        self.hash = hashlib.sha256()

    async def drain(self, stream):
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            self.hash.update(chunk)
            self.total += len(chunk)
            self.buffer.extend(chunk[:max(0, self.limit - len(self.buffer))])

    def result(self):
        return {'text': bytes(self.buffer).decode('utf-8', errors='replace'),
                'bytes': self.total, 'truncated': self.total > self.limit,
                'sha256': self.hash.hexdigest()}


async def stop_group(process, grace):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.wait()


class ToolRunner:
    def __init__(self, registry):
        if not isinstance(registry, dict) or any(name not in CHECKS or not isinstance(spec, ToolSpec) for name, spec in registry.items()):
            raise HarnessError('Only named host ToolSpecs may be registered')
        self.registry = dict(registry)

    def require(self, names):
        if any(name not in self.registry for name in names):
            raise HarnessError('Requested tool is not registered; source was not changed')

    async def run(self, name, cwd, *, record):
        self.require([name])
        if os.name != 'posix':
            raise HarnessError('Tool process supervision runs on the DGX Linux node')
        spec = self.registry[name]
        cwd = Path(cwd).absolute()
        no_links(cwd)
        if not cwd.is_dir():
            raise HarnessError('Tool workspace does not exist')
        scratch = cwd / '.tool-home'
        no_links(scratch)
        scratch.mkdir(exist_ok=True)
        env = {'PATH': os.pathsep.join([str(Path(spec.argv[0]).parent), '/usr/local/bin', '/usr/bin', '/bin']),
               'HOME': str(scratch), 'TMPDIR': str(scratch), 'LANG': 'C.UTF-8',
               'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
        stdout, stderr = Capture(spec.max_output_bytes), Capture(spec.max_output_bytes)
        started, clock = utc_now(), time.monotonic()
        process = None
        capture = None
        status, error = 'failed', None
        record('tool.started', {'tool': name, 'argv': list(spec.argv), 'started_at': started})
        spawning = asyncio.create_task(asyncio.create_subprocess_exec(
            *spec.argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True))
        try:
            try:
                process = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                # Obtain the spawned PID before propagating cancellation, preventing orphans.
                try:
                    process = await spawning
                except Exception:
                    pass
                raise
            capture = asyncio.gather(process.wait(), stdout.drain(process.stdout), stderr.drain(process.stderr))
            try:
                await asyncio.wait_for(asyncio.shield(capture), spec.timeout_seconds)
                status = 'succeeded' if process.returncode == 0 else 'failed'
            except asyncio.TimeoutError:
                status = 'timed_out'
        except asyncio.CancelledError:
            status = 'cancelled'
            raise
        except OSError as exception:
            error = type(exception).__name__
        finally:
            if process is not None:
                await stop_group(process, spec.termination_grace)
                if capture is not None:
                    try:
                        await asyncio.wait_for(asyncio.shield(capture), 2)
                    except asyncio.TimeoutError:
                        capture.cancel()
                        await asyncio.gather(capture, return_exceptions=True)
            result = {'tool': name, 'status': status,
                      'returncode': process.returncode if process is not None else None,
                      'started_at': started, 'finished_at': utc_now(),
                      'duration_seconds': round(time.monotonic() - clock, 4),
                      'stdout': stdout.result(), 'stderr': stderr.result(), 'error': error}
            record('tool.finished', result)
        return result


def javascript_syntax_tools():
    node = shutil.which('node')
    if node is None:
        raise HarnessError('Node.js is required for the syntax tool')
    # --check parses JavaScript. It does not run generated game code or bundle Phaser.
    return {'syntax': ToolSpec((str(Path(node).absolute()), '--check', 'src/main.js'), timeout_seconds=20)}
