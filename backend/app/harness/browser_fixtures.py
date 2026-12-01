"""Host-owned mapping from exact frozen development requirements to fixed suites."""
import json
from pathlib import Path

from app.harness.protocol import HarnessError
from app.harness.workspace import canonical, digest, read_regular

MECHANICAL_HASH = 'd745c6abdf881e98e7abef9b3c80540c6e3ed41ea4bb0985a9c826958c38d5cd'


def fixture_suite(repository, plan_sha256):
    if plan_sha256 == MECHANICAL_HASH:
        return {'name': 'mechanical-pet-v1', 'catalog': 'cases.json', 'driver': 'suite.mjs'}
    plan = json.loads(read_regular(Path(repository) / 'templates/api-repair/frozen-plan.json', 8192))
    if plan_sha256 == digest(canonical(plan)):
        return {'name': 'api-receiver-v1', 'catalog': 'api-cases.json', 'driver': 'api-suite.mjs'}
    plan = json.loads(read_regular(Path(repository) / 'templates/function-body-repair/frozen-plan.json', 8192))
    if plan_sha256 == digest(canonical(plan)):
        return {'name': 'orb-function-body-v1', 'catalog': 'body-cases.json', 'driver': 'body-suite.mjs'}
    plan = json.loads(read_regular(Path(repository) / 'templates/reviewer-evidence/frozen-plan.json', 8192))
    if plan_sha256 == digest(canonical(plan)):
        return {'name': 'review-evidence-slider-v1', 'catalog': 'review-cases.json', 'driver': 'review-suite.mjs'}
    plan = json.loads(read_regular(Path(repository) / 'templates/air-repair/frozen-plan.json', 8192))
    if plan_sha256 == digest(canonical(plan)):
        return {'name': 'aircraft-velocity-v1', 'catalog': 'air-cases.json', 'driver': 'air-suite.mjs',
            'observation_contract': 'air-observation.json'}
    raise HarnessError('Frozen requirements are not an audited development fixture with a browser adapter')
