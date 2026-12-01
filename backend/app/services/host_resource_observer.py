"""Read-only Linux observations. Missing/denied values remain unknown, never zero."""
import asyncio
import json
import os
from pathlib import Path
import time


class HostResourceObserver:
    def __init__(self, proc='/proc', *, cgroup='/sys/fs/cgroup', clock=time.time):
        self.proc, self.cgroup, self.clock = Path(proc), Path(cgroup), clock
        self.previous = None

    @staticmethod
    def fields(text):
        result = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                try:
                    result[parts[0].rstrip(':')] = int(parts[1]) * (1024 if len(parts) > 2 and parts[2] == 'kB' else 1)
                except ValueError:
                    pass
        return result

    def process(self, pid):
        p = self.proc / str(int(pid))
        errors = {}
        def read(name):
            try:
                return (p / name).read_text()
            except OSError as error:
                errors[name] = type(error).__name__
                return None
        stat = read('stat')
        status = read('status')
        if stat is None or status is None:
            return {'pid': int(pid), 'status': 'UNKNOWN', 'error': errors}
        # comm can contain spaces and parentheses; fields after final ')' begin at state.
        parts = stat[stat.rfind(')') + 2:].split()
        if len(parts) < 20 or not parts[1].isdigit() or not parts[19].isdigit():
            return {'pid':int(pid),'status':'UNKNOWN','error':'malformed_process_stat'}
        info = self.fields(status)
        raw_cmd = read('cmdline')
        argv = raw_cmd.split('\x00') if raw_cmd is not None else None
        if argv:
            for i,value in enumerate(argv):
                if value in {'--api-key','--token','--password','--access-token'} and i+1<len(argv):
                    argv[i+1]='<redacted>'
        row = {'pid': int(pid), 'ppid': int(parts[1]), 'start_ticks': int(parts[19]),
               'comm': stat[stat.find('(') + 1:stat.rfind(')')],
               'argv': argv,
               'cgroup': read('cgroup'), 'rss_bytes': info.get('VmRSS'),
               'swap_bytes': info.get('VmSwap'), 'pss_bytes': None, 'uss_bytes': None}
        rollup = read('smaps_rollup')
        if rollup is not None:
            smaps = self.fields(rollup)
            row['pss_bytes'] = smaps.get('Pss')
            if 'Private_Clean' in smaps and 'Private_Dirty' in smaps:
                row['uss_bytes'] = smaps['Private_Clean'] + smaps['Private_Dirty'] + smaps.get('Private_Hugetlb', 0)
        for field in ('exe', 'cwd'):
            try:
                row[field] = os.readlink(p / field)
            except OSError as error:
                errors[field] = type(error).__name__
                row[field] = None
        final = read('stat')
        if final is None or final[final.rfind(')') + 2:].split()[19] != str(row['start_ticks']):
            return {'pid': int(pid), 'status': 'UNKNOWN', 'error': 'process_disappeared_or_pid_reused'}
        row.update(status='PARTIAL' if errors else 'VERIFIED', error=errors)
        return row

    def container(self, process):
        # cgroup v2 only. No Docker socket/CLI, no inference from missing files.
        text = process.get('cgroup') or ''
        paths = [line[3:] for line in text.splitlines() if line.startswith('0::')]
        if len(paths) != 1:
            return {'status': 'UNKNOWN', 'reason': 'cgroup_v2_path_unavailable'}
        root = self.cgroup.resolve()
        path = (root / paths[0].lstrip('/')).resolve()
        if not path.is_relative_to(root):
            return {'status': 'UNKNOWN', 'reason': 'unsafe_cgroup_path'}
        try:
            limit = (path / 'memory.max').read_text().strip()
            return {'status': 'VERIFIED', 'container_pid': process['pid'],
                    'cgroup': paths[0], 'memory_usage': int((path / 'memory.current').read_text()),
                    'memory_limit': None if limit == 'max' else int(limit),
                    'memory_stats': self.fields((path / 'memory.stat').read_text()),
                    'source': 'cgroup_v2; not Docker Engine stats'}
        except (OSError, ValueError) as error:
            return {'status': 'UNKNOWN', 'reason': type(error).__name__}

    def sample(self, pids=()):
        row = {'observed_at': self.clock(), 'source': 'read_only_proc', 'errors': {}}
        def read(name):
            try:
                return (self.proc / name).read_text()
            except OSError as error:
                row['errors'][name] = type(error).__name__
                return None
        text = read('meminfo')
        fields = self.fields(text or '')
        row['memory'] = {k: fields.get(k) for k in ('MemTotal', 'MemAvailable', 'MemFree', 'Cached', 'Buffers', 'SwapTotal', 'SwapFree')}
        row['memory']['SwapUsed'] = fields['SwapTotal'] - fields['SwapFree'] if {'SwapTotal', 'SwapFree'} <= fields.keys() else None
        row['load_average'] = read('loadavg')
        row['pressure_memory'], row['pressure_cpu'] = read('pressure/memory'), read('pressure/cpu')
        vm = self.fields(read('vmstat') or '')
        row['oom_kill'] = vm.get('oom_kill')
        row['oom_delta'] = None
        cpu = read('stat')
        ticks = [int(v) for v in cpu.splitlines()[0].split()[1:9]] if cpu else None
        row['cpu_percent'] = None
        if self.previous:
            prior, prior_ticks = self.previous
            if row['oom_kill'] is not None and prior.get('oom_kill') is not None:
                row['oom_delta'] = row['oom_kill'] - prior['oom_kill']
            if ticks and prior_ticks:
                delta = sum(ticks) - sum(prior_ticks)
                idle = ticks[3] + ticks[4] - prior_ticks[3] - prior_ticks[4]
                if delta > 0:
                    row['cpu_percent'] = 100 * (delta - idle) / delta
        row['processes'] = [self.process(pid) for pid in pids]
        row['containers'] = [self.container(p) for p in row['processes'] if 'docker-' in (p.get('cgroup') or '')]
        row['status'] = 'UNKNOWN' if row['memory']['MemAvailable'] is None else ('PARTIAL' if row['errors'] else 'VERIFIED')
        self.previous = (row, ticks)
        return row

    @staticmethod
    def is_fresh(sample, now, max_age=5):
        return 0 <= now - sample['observed_at'] <= max_age

    async def collect(self, pids=(), *, samples=3, interval=1, output=None):
        if type(samples) is not int or samples < 1 or interval <= 0:
            raise ValueError('Bounded positive sampling parameters required')
        rows = []
        for i in range(samples):
            row = self.sample(pids)
            rows.append(row)
            if output is not None:
                with Path(output).open('a', encoding='utf-8') as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            if i + 1 < samples:
                await asyncio.sleep(interval)
        available = [r['memory']['MemAvailable'] for r in rows if r['memory']['MemAvailable'] is not None]
        peaks = {pid: max((p['rss_bytes'] for r in rows for p in r['processes'] if p['pid'] == pid and p.get('rss_bytes') is not None), default=None) for pid in pids}
        return {'samples': rows, 'min_mem_available': min(available, default=None), 'peak_rss': peaks}
