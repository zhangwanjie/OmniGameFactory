"""Durable HTTP completeness and semantic outcome, independent of resource cleanup."""
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import urllib.error
from app.planning.catalog import digest
from app.services.artifact_checkpoint import canonical, sha
from app.services.resident_workload import JobWorkloadBudget
from app.pilot.character import strict_json


class ResponseOutcome(str, Enum):
    ACCEPTED = 'RESPONSE_RECEIVED_ACCEPTED'
    REJECTED = 'RESPONSE_RECEIVED_REJECTED'
    UNKNOWN = 'OUTCOME_UNKNOWN'
    CANCELLED = 'CANCELLED'


class ResponseRejected(ValueError):
    pass


def binding_of(claim, lease):
    return {'job_id': claim.job_id, 'stage_id': claim.stage_id, 'execution_id': claim.execution_id,
        **{k: getattr(lease, k) for k in ('model_key', 'lease_owner', 'lease_epoch', 'operation_id')}}


def statement(binding, outcome, *, request_sha256, response_sha256=None, response_id=None,
              reason='', evidence=None):
    value = {'schema_version': 'response-outcome-1', 'binding': binding,
        'response_outcome': ResponseOutcome(outcome).value, 'request_sha256': request_sha256,
        'response_sha256': response_sha256, 'response_id': response_id,
        'reason': reason, 'evidence': evidence or {}}
    value['receipt_sha256'] = digest(value)
    return value


def validate_statement(value, expected_binding):
    core = {k: v for k, v in value.items() if k != 'receipt_sha256'}
    if (value.get('schema_version') != 'response-outcome-1' or digest(core) != value.get('receipt_sha256')
            or value.get('binding') != expected_binding):
        raise ValueError('Response receipt binding/SHA mismatch')
    outcome = ResponseOutcome(value['response_outcome'])
    if outcome in (ResponseOutcome.ACCEPTED, ResponseOutcome.REJECTED):
        if not value['response_sha256'] or value['evidence'].get('complete_http_response') is not True:
            raise ValueError('Complete received response evidence required')
    return value


class OutcomeJournal:
    def __init__(self, root, binding, request):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.binding, self.request = binding, request
        self.transport = None
        self.response = None

    def write(self, name, raw):
        path = self.root/name
        if path.exists():
            if path.is_symlink() or path.read_bytes() != raw:
                raise ValueError('Immutable response journal collision')
        else:
            JobWorkloadBudget._exclusive(path, raw)

    def received(self, raw, status, headers=None):
        self.write('http-response.bin', raw)
        self.transport = {'complete_http_response': True, 'http_status': status,
            'response_sha256': sha(raw), 'bytes': len(raw), 'headers': headers or {}}
        self.write('transport.json', canonical(self.transport))
        try:
            self.response = strict_json(raw.decode('utf-8'))
        except (UnicodeError, ValueError):
            self.response = None

    def decide(self, outcome, reason=''):
        outcome = ResponseOutcome(outcome)
        evidence = self.transport or {'complete_http_response': False}
        value = statement(self.binding, outcome, request_sha256=digest(self.request),
            response_sha256=evidence.get('response_sha256'),
            response_id=self.response.get('id') if isinstance(self.response, dict) else None,
            reason=reason, evidence=evidence)
        validate_statement(value, self.binding)
        self.write('outcome.json', canonical(value))
        return value

    def load(self):
        path = self.root/'outcome.json'
        return validate_statement(strict_json(path.read_text(encoding='utf-8')), self.binding) if path.exists() else None


def receive_http(journal, open_response, *, max_bytes=16*1024**2):
    """No retry. Injected transport in tests; only backend supplies the local opener."""
    try:
        try:
            response = open_response()
        except urllib.error.HTTPError as error:
            response = error  # A complete error body is a known rejected response.
        with response:
            raw = response.read(max_bytes+1)
            if len(raw) > max_bytes:
                raise IOError('Bounded read did not capture complete response')
            size = response.headers.get('Content-Length')
            if size is not None and (not str(size).isdigit() or int(size) != len(raw)):
                raise IOError('HTTP body incomplete or conflicting Content-Length')
            journal.received(raw, response.status, {'content_type': response.headers.get('Content-Type')})
    except Exception as error:
        # Never turn a fully received but invalid JSON body into unknown.
        if journal.transport is None:
            journal.decide(ResponseOutcome.UNKNOWN, type(error).__name__+': '+str(error))
        raise
    if not 200 <= response.status < 300 or journal.response is None or not isinstance(journal.response, dict):
        journal.decide(ResponseOutcome.REJECTED, 'HTTP status or JSON envelope rejected')
        raise ResponseRejected('Complete response rejected by HTTP/JSON contract')
    return journal.response
