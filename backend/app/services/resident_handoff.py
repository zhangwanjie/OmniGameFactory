"""Host-owned resource disposition metadata; never a release confirmation.

Kept alongside (not inside) the immutable artifact manifest in Stage.checkpoint.
Old rows are interpreted conservatively; no backfill or schema migration occurs.
"""
from dataclasses import dataclass
from datetime import datetime
import json


KEY = 'resource_disposition'


@dataclass(frozen=True)
class ResidentHandoff:
    receipt_id: str
    lease: object
    serialized: str

    def record(self):
        return json.loads(self.serialized)


def validate_record(value, row):
    """Validate stored bindings on every read; malformed retention fails closed."""
    if (not isinstance(value, dict) or type(value.get('version')) is not int
            or value['version'] != 1 or value.get('state') != 'RETAINED'):
        raise ValueError('Invalid resident disposition')
    expected = {'model_key': row.model_key, 'owner_job_id': row.job_id,
                'owner_stage_id': row.stage_id, 'operation_id': row.model_operation_id,
                'lease_epoch': row.lease_epoch, 'execution_id': row.execution_id,
                'lease_owner': row.claim_owner}
    if any(value.get(k) != v for k, v in expected.items()):
        raise ValueError('Resident stage/operation binding mismatch')
    identity = value.get('process_identity')
    if (not isinstance(identity, dict) or type(identity.get('pid')) is not int or identity['pid'] <= 0
            or type(identity.get('start_ticks')) is not int or identity['start_ticks'] <= 0
            or value.get('process_start_ticks') != identity['start_ticks']):
        raise ValueError('Resident process identity required')
    health = value.get('health_snapshot', {})
    if (not isinstance(health, dict) or health.get('healthy') is not True or health.get('config_verified') is not True
            or type(health.get('inflight_requests')) is not int or health['inflight_requests'] != 0
            or health.get('process_identity') != identity or value.get('model_state') != 'READY'):
        raise ValueError('Healthy idle READY observation required')
    for name in ('service_endpoint', 'retention_reason', 'receipt_id', 'lease_owner', 'retained_at'):
        if not isinstance(value.get(name), str) or not value[name].strip():
            raise ValueError('Incomplete resident handoff: ' + name)
    if type(value['lease_epoch']) is not int or value['lease_epoch'] < 1:
        raise ValueError('Invalid resident epoch')
    if datetime.fromisoformat(value['retained_at']).tzinfo is None:
        raise ValueError('Retention timestamp requires timezone')
    return value


def disposition(row):
    value = (row.checkpoint or {}).get(KEY)
    if value is not None:
        try:
            validate_record(value, row)
        except (ValueError, TypeError, KeyError, AttributeError):
            return 'UNKNOWN'
        return 'RETAINED' if row.cleanup_status == 'retained' else 'UNKNOWN'
    if row.status == 'OUTCOME_UNKNOWN' or row.cleanup_status == 'failed':
        return 'UNKNOWN'
    # Preserve the original release semantics, including legacy CPU stages.
    if row.cleanup_status in {'verified', 'not_required'}:
        return 'RELEASED' if row.model_key is not None and row.cleanup_status == 'verified' else (
            'NOT_REQUIRED' if row.model_key is None else 'PENDING')
    return 'PENDING'


def settled(row):
    return disposition(row) in {'RELEASED', 'RETAINED', 'NOT_REQUIRED'}


def artifact_manifest(checkpoint):
    return {k: v for k, v in checkpoint.items() if k != KEY}
