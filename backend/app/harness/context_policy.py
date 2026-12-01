"""Host-selected context policies. Legacy experiments remain pinned to 8192.

This policy controls request capacity, not output reserves, model permissions,
file sizes, or generation authorization. It must never come from model output.
"""
from dataclasses import dataclass

from app.harness.runtime_common import CONTEXT, require


@dataclass(frozen=True)
class ContextPolicy:
    mode: str
    expected_limit: int | None = None

    def __post_init__(self):
        require(self.mode in ('pinned', 'service'), 'INVALID_CONTEXT_POLICY')
        if self.mode == 'pinned':
            require(type(self.expected_limit) is int and self.expected_limit > 0,
                'INVALID_PINNED_CONTEXT')
        else:
            require(self.expected_limit is None, 'SERVICE_CONTEXT_CANNOT_BE_PINNED')

    def resolve(self, service_limit):
        require(type(service_limit) is int and service_limit > 0,
            'INVALID_SERVICE_CONTEXT')
        if self.mode == 'pinned':
            require(service_limit == self.expected_limit, 'TOKENIZER_MODEL_MISMATCH')
        return service_limit

    def manifest(self):
        return {'version': 'context-policy-1', 'mode': self.mode,
            'expected_limit': self.expected_limit}


LEGACY_CONTEXT_POLICY = ContextPolicy('pinned', CONTEXT)
SERVICE_CONTEXT_POLICY = ContextPolicy('service')


def checked_policy(policy):
    require(type(policy) is ContextPolicy, 'INVALID_CONTEXT_POLICY')
    # Revalidate even a host object changed through object.__setattr__.
    policy.__post_init__()
    return policy
