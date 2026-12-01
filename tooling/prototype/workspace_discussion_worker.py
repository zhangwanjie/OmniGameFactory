from app import deployment
"""Local Qwen discussion using existing lifecycle, tokenizer and resident lane."""
from pathlib import Path
import json

from app.prototype.registry import atomic
from app.prototype.workspace_discussion import run_turns, save_discussion_files
from app.prototype.workspace_flows import reset_requested


def run(lab, ticket):
    from video import VideoBackend, Q, Z, H
    from resident_pair import ResidentPair, ResidentQAdapter
    from app.managers.model_manager import ModelManager
    from app.managers.model_lifecycle import FileHostLock, LeaseManager
    from app.services.model_registry import candidate_registry
    from app.services.resource_monitor import ResourceMonitor
    from app.services.lifecycle_adapters import ZImageLifecycleAdapter, H3LifecycleAdapter
    from app.core.config import QWEN_SAMPLING
    from app.prototype.workspace_activity import observe
    folder = lab.root/ticket['discussion_id']
    class DiscussionBackend(VideoBackend):
        def infer(self, target, payload, pulse, *, context):
            import inspect
            from worker import PrototypeBackend
            return inspect.unwrap(PrototypeBackend.infer)(self, target, payload, pulse, context=context)

        def inference_key(self, key, context):
            if key != Q or not 0 <= self.turn_index < 5:
                raise RuntimeError('Only registered discussion turns may execute')
            return (key, context.stage_id, self.turn_index)
    backend = DiscussionBackend(folder/'evidence', ticket['source_brief'])
    manager = pair = None
    def invoke(messages, budget, label):
        backend.turn_index = int(label)
        backend.out = folder/'evidence'/('turn-'+label)
        backend.out.mkdir(parents=True, exist_ok=True)
        payload = {'model': 'Qwen3-Coder-30B-A3B-Instruct-FP8', 'messages': messages,
                   **QWEN_SAMPLING, 'max_tokens': budget, 'stream': False}
        atomic(folder/(label+'-request.json'), payload)
        with observe(folder/'evidence', ticket['active_role'], '讨论游戏方案'):
            value = pair.submit(Q, payload, 'discussion-'+label)
        raw_paths = list(backend.out.glob('response-'+Q+'-*.json'))
        if len(raw_paths) != 1: raise ValueError('Missing unique raw Qwen response')
        raw = json.loads(raw_paths[0].read_bytes())
        value['finish_reason'] = raw['choices'][0]['finish_reason']
        atomic(folder/(label+'-tokenizer.json'), {'receipt': backend.token_receipt.manifest(),
                                               'output': budget, 'reserve': 256, 'safety': 512})
        return value
    try:
        targets = backend.capture(); backend.start_sampling(); backend.verify_weights()
        shared = deployment.lifecycle_dir()
        manager = ModelManager(candidate_registry(), LeaseManager(FileHostLock(shared/'host.lock'), shared/'epochs.json'),
            ResourceMonitor(psi_policy='observe'), {Q: ResidentQAdapter(targets[Q], backend),
            Z: ZImageLifecycleAdapter(targets[Z], backend), H: H3LifecycleAdapter(targets[H], backend)})
        pair = ResidentPair(manager, backend, folder, ticket['discussion_id']); pair.open()
        run_turns(ticket, lab.root, invoke, lambda: reset_requested(lab.root, ticket['workspace_flow_id']))
    except Exception as error:
        # Conservative: a consumed request without a persisted response is unknown.
        unknown = any(x['method']=='POST' and x['path']=='/v1/chat/completions' for x in backend.http) and any(
            not (folder/(p.name.split('-')[0]+'-response.json')).exists() and
            not list((folder/'evidence'/('turn-'+p.name.split('-')[0])).glob('response-'+Q+'-*.json'))
            for p in folder.glob('*-consumed.json'))
        ticket.update(status='OUTCOME_UNKNOWN' if unknown else 'FAILED', error=type(error).__name__+': '+str(error), active_role=None)
    finally:
        try:
            if pair is not None:
                receipt = pair.close(ticket['status']=='COMPLETED')
                ticket['services_restored'] = receipt is not None
            else: ticket['services_restored'] = manager is None
        except Exception as error:
            ticket.update(status='RESOURCE_RECOVERY_FAILED', error=str(error), services_restored=False)
        if manager: manager.close()
        backend.close()
        ticket['http_audit'] = backend.http
        atomic(folder/'ticket.json', ticket)
        save_discussion_files(ticket,folder)
        if ticket['status'] in ('OUTCOME_UNKNOWN', 'RESOURCE_RECOVERY_FAILED'):
            lab.halt('Discussion needs reconciliation: '+ticket['discussion_id'])
