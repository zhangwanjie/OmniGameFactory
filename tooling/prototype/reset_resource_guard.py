from app import deployment
"""Read-only resource verification while holding the existing host model lock."""
from contextlib import contextmanager
from pathlib import Path
import json
from restore import RestoreBackend
from app.managers.model_lifecycle import FileHostLock
from app.prototype.registry import sha

@contextmanager
def recovered_reset_guard(lab, flow):
    shared=deployment.lifecycle_dir()
    lock=FileHostLock(shared/'host.lock')
    if not lock.try_acquire():raise RuntimeError('模型仍被执行器占用，请等待清理结束')
    backend=None
    try:
        if getattr(lab,'active_ticket',None):raise RuntimeError('Worker仍有执行任务')
        roots=set(flow['owned_roots'])
        for p in lab.root.rglob('ticket.json'):
            t=json.loads(p.read_bytes())
            if t.get('status')=='RUNNING':raise RuntimeError('仍有运行任务')
            if (p.relative_to(lab.root).parts[0] not in roots
                    and t.get('status') in ('OUTCOME_UNKNOWN','RESOURCE_RECOVERY_FAILED')):
                raise RuntimeError('其他轮次仍有待核对任务')
        halt=lab.root/'HALTED.json';expected=flow['reset_recovery']['halt_sha256']
        if (sha(halt) if halt.exists() else None)!=expected:raise RuntimeError('队列暂停原因已变化')
        before=sha(shared/'epochs.json')
        out=deployment.path('data')/'recovery-checks'/flow['flow_id']
        backend=RestoreBackend(out)
        targets=backend.capture()
        q,z,h='qwen_coder_16k','zimage_turbo','h3_ref2va_int8'
        for key in (z,h):
            if backend.identify(targets[key]) is not None or not backend.port_closed(targets[key].port):
                raise RuntimeError('Z-Image/H3尚未释放')
        marker=json.loads((shared/'resident-pair.json').read_bytes())
        state=json.loads((shared/'epochs.json').read_bytes())
        identity=backend.identify(targets[q])
        if (not identity or marker.get('qwen_identity')!=identity
                or marker.get('state')!='QWEN_ONLY'
                or state.get('active')!=marker.get('lease')
                or not backend.healthy(targets[q]) or backend.inflight(targets[q])!=0):
            raise RuntimeError('Qwen驻留身份、健康或空闲状态未确认')
        if sha(shared/'epochs.json')!=before:raise RuntimeError('核验期间租约发生变化')
        yield
        if sha(shared/'epochs.json')!=before:raise RuntimeError('重置期间租约发生变化')
    finally:
        if backend is not None:backend.close()
        lock.release()
