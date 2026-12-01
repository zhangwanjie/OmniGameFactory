"""C2.6 opt-in, one request per Job; no default runtime permission or retries."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def payload_for(label):
    if label not in {'A', 'B'}:
        raise ValueError('Only frozen C2.6 workloads are authorized')
    from app.core.config import QWEN_SAMPLING
    return {'model': 'Qwen3-Coder-30B-A3B-Instruct-FP8',
            'messages': [{'role': 'user', 'content': 'Reply exactly with: C26_JOB_' + label + '_OK'}],
            **QWEN_SAMPLING, 'max_tokens': 16, 'stream': False}


class JobWorkloadBudget:
    """Durable consumption precedes transport, including failure/worker crash.

    The StageQueue must validate its database claim/binding before construction;
    ModelManager revalidates successor authority and live identity before arming.
    Files are host-owned receipts, not model-authored input or approval documents.
    """
    def __init__(self, directory, *, binding, lease, label, request_id, process_identity):
        for name in ('job_id', 'stage_id', 'execution_id', 'claim_token', 'claim_owner'):
            if not re.fullmatch('[A-Za-z0-9_-]{1,100}', binding.get(name, '')):
                raise ValueError('Invalid bound Stage identity')
        if not re.fullmatch('[A-Za-z0-9_-]{1,100}', request_id):
            raise ValueError('Invalid request identity')
        self.directory = Path(directory).absolute() / binding['job_id']
        # No symlinked parent may redirect a budget away from its host directory.
        for parent in (self.directory, *self.directory.parents):
            if parent.is_symlink():
                raise ValueError('Symlink budget path')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'authorization.json'
        self.used = self.directory / 'consumed.json'
        payload = payload_for(label)
        self._raw = canonical({'version': 1, 'purpose': 'c26_resident_job_once',
            'binding': binding, 'lease': asdict(lease), 'label': label, 'request_id': request_id,
            'process_identity': process_identity, 'max_requests': 1, 'max_output_tokens': 32,
            'automatic_retries': 0, 'payload': payload,
            'payload_sha256': hashlib.sha256(canonical(payload)).hexdigest()})
        if self.path.exists():
            if self.path.is_symlink() or self.path.read_bytes() != self._raw:
                raise ValueError('Job budget already bound to a different request/execution')
        else:
            self._exclusive(self.path, self._raw)

    @staticmethod
    def _exclusive(path, raw):
        with path.open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != 'nt':
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def record(self):
        if self.path.is_symlink() or self.path.read_bytes() != self._raw:
            raise RuntimeError('Budget authorization changed')
        return json.loads(self._raw)

    def check(self, lease, payload=None):
        data = self.record()
        if any(data['lease'].get(k) != getattr(lease, k) for k in
               ('model_key', 'stage_id', 'lease_owner', 'lease_epoch', 'operation_id', 'exclusive_group')):
            raise RuntimeError('Budget operation/epoch/owner mismatch')
        b = data['binding']
        if (b['stage_id'] != lease.stage_id or b['claim_owner'] != lease.lease_owner
                or b['model_operation_id'] != lease.operation_id or b['lease_epoch'] != lease.lease_epoch):
            raise RuntimeError('Budget Stage binding mismatch')
        if payload is not None and canonical(payload) != canonical(data['payload']):
            raise RuntimeError('Unfrozen Job workload')
        if self.used.exists() or self.used.is_symlink():
            raise RuntimeError('Job inference budget exhausted; no retry')
        return data

    def consume(self, lease, payload):
        data = self.check(lease, payload)
        self._exclusive(self.used, canonical({'request_id': data['request_id'],
            'binding': data['binding'], 'operation_id': lease.operation_id, 'lease_epoch': lease.lease_epoch,
            'authorization_sha256': hashlib.sha256(self._raw).hexdigest(),
            'consumed_at': datetime.now(timezone.utc).isoformat(),
            'outcome': 'attempt_consumed_before_transport_not_proof_of_success'}))
        return data
