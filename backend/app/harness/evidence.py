"""Append-only host receipts; never import model-generated success claims."""
from datetime import datetime, timezone
import json
from uuid import uuid4

from app.harness.workspace import canonical, no_links, read_regular, write_new
from app.harness.protocol import HarnessError


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class EvidenceStore:
    def __init__(self, workspace):
        self.directory = workspace.meta / 'evidence'
        no_links(self.directory)
        self.directory.mkdir(exist_ok=True)

    def append(self, event, payload):
        if not isinstance(event, str) or not event or not isinstance(payload, dict):
            raise HarnessError('Invalid evidence event')
        receipt_id = uuid4().hex
        record = {'schema_version': '1', 'id': receipt_id, 'event': event,
                  'recorded_at': utc_now(), 'payload': payload}
        content = canonical(record)
        if len(content) > 128 * 1024:
            raise HarnessError('Evidence receipt exceeds its size budget')
        write_new(self.directory / (receipt_id + '.json'), content)
        return record

    def records(self):
        no_links(self.directory)
        records = [json.loads(read_regular(path, 128 * 1024)) for path in self.directory.glob('*.json')]
        return sorted(records, key=lambda item: (item['recorded_at'], item['id']))
