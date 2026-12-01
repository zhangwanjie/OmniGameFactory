from app import deployment
"""Restore Qwen READY and the empty Z executor through existing Manager APIs."""
import json
from pathlib import Path
import sys
import time
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'tooling/model-lifecycle')]
from serial_backend import SerialBackend
from live_backend import LiveBackend
from app.prototype.registry import atomic
from uuid import uuid4
from app.managers.model_manager import ModelManager
from app.managers.model_lifecycle import FileHostLock,LeaseManager
from app.services.model_registry import candidate_registry
from app.services.resource_monitor import ResourceMonitor
from app.services.lifecycle_adapters import QwenLifecycleAdapter,ZImageLifecycleAdapter,H3LifecycleAdapter,DiagnosticPermit


class RestoreBackend(SerialBackend):
    def capture(self):return LiveBackend.capture(self)
    def identify(self,target):
        raw=super().identify(target)
        if raw is None:return None
        return {'pid':raw['pid'],'start_ticks':raw['start_ticks'],'processes':[{k:p[k] for k in ('pid','start_ticks','ppid','comm')} for p in raw['processes']]}
    def inflight(self,target):
        n=super().inflight(target)
        if n<0 or not float(n).is_integer():raise ValueError('Invalid counters')
        return int(n)
    def wait_ready(self,target,pulse):
        began=self.clock()
        while self.clock()-began<600:
            pulse();self.check_memory()
            if self.healthy(target):return True
            if self.clock()-began>3:
                if target.kind=='docker':
                    exited=self.docker()['state']['Running'] is False
                else:
                    unit=self.unit(target.model_key)
                    exited=unit.get('MainPID')=='0' and unit.get('ActiveState') in ('failed','inactive')
                if exited and self.port_closed(target.port):raise RuntimeError('Service exited before health; no repeated start')
            time.sleep(1)
        raise TimeoutError('Model service readiness timeout')


def run(root,*,verify_zimage=True):
    root=Path(root);out=root/'reports'/('service-restoration-'+uuid4().hex);b=RestoreBackend(out/'evidence');m=None;result={'generation_calls':0,'passed':False}
    try:
        targets=b.capture();b.start_sampling();shared=deployment.lifecycle_dir();Q,Z,H='qwen_coder_16k','zimage_turbo','h3_ref2va_int8'
        m=ModelManager(candidate_registry(),LeaseManager(FileHostLock(shared/'host.lock'),shared/'epochs.json'),ResourceMonitor(psi_policy='observe'),
          {Q:QwenLifecycleAdapter(targets[Q],b),Z:ZImageLifecycleAdapter(targets[Z],b),H:H3LifecycleAdapter(targets[H],b)})
        if m.reconcile().status!='reconciled':raise RuntimeError('Not all previous models released; no forced reconcile')
        # A second CUDA context failed during a previous co-resident empty-server
        # restoration despite ample system RAM. Prove Z independently, unload it,
        # then restore Q. No model or launch parameter changes are made.
        if verify_zimage:
            zstage='prototype_e2e_verify_zimage_executor'
            zready=m.acquire_model(Z,stage_id=zstage,lease_owner='prototype-restore',memory=b.resources(),diagnostic=DiagnosticPermit(targets[Z],zstage,out/'attempts'))
            if zready.status!='ready':raise RuntimeError('Z executor verification failed: '+zready.reason)
            import urllib.request
            with urllib.request.urlopen('http://127.0.0.1:8188/history',timeout=10) as f:history=json.load(f)
            z=b.identify(targets[Z]);rss=sum(b.resources_reader.process(p['pid'])['rss_bytes'] for p in z['processes'])
            if history or rss>3*1024**3:raise RuntimeError('Z executor is not empty')
            zlease=m.current_operation(zready.lease);zrelease=m.release_model(zlease)
            if zrelease.status!='released':raise RuntimeError('Z executor release failed: '+zrelease.reason)
            result.update(restoration_policy='strict_serial_processes',zimage_demand_start_verified=True,zimage_final_state='UNLOADED',
                zimage_rss=rss,empty_history=True,zimage_release=zrelease.__dict__)
            if m.reconcile().status!='reconciled':raise RuntimeError('Z release reconciliation failed')
        stage='prototype_e2e_restore_qwen';a=m.acquire_model(Q,stage_id=stage,lease_owner='prototype-restore',memory=b.resources(),diagnostic=DiagnosticPermit(targets[Q],stage,out/'attempts'))
        if a.status!='ready':raise RuntimeError('Restore failed: '+a.reason)
        lease=m.current_operation(a.lease)
        result.update(qwen_health=b.healthy(targets[Q]),h3_released=b.identify(targets[H]) is None and b.port_closed(8189),
            zimage_released=b.identify(targets[Z]) is None and b.port_closed(8188),services=b.status_all())
        if not result['qwen_health'] or not result['h3_released'] or not result['zimage_released']:raise RuntimeError('Final serial health/release failed')
        result['restoration_lease']=lease.__dict__;m.preserve_running(lease);result['passed']=True
    except Exception as e:
        result['error']=type(e).__name__+': '+str(e)
        if m and m._active:
            try:result['cleanup']=m.release_model(m.current_operation(m._active,cleanup=True)).__dict__
            except Exception as other:result['cleanup_error']=str(other)
    finally:
        if m:result['final_lease']=m.leases._read();m.close()
        b.close();atomic(out/'result.json',result)
    print(json.dumps(result),flush=True)
    return result['passed']


if __name__=='__main__':raise SystemExit(0 if run(sys.argv[1]) else 1)
