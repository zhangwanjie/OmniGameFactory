"""Loopback-only vLLM models/tokenize client. There is no generation method."""
from dataclasses import dataclass
import json
from urllib.parse import urlsplit

import httpx

from app.harness.runtime_common import MODEL, RuntimeBuildError, canonical, require, sha
from app.harness.context_policy import LEGACY_CONTEXT_POLICY, checked_policy


@dataclass(frozen=True)
class TokenReceipt:
    input_tokens: int
    prompt_sha256: str
    model_id: str
    max_model_len: int
    tokenizer_id: str
    tokenizer_revision: str | None = None
    method: str = 'vllm_chat_tokenizer'

    def manifest(self):
        return dict(vars(self))


class RuntimeTokenizer:
    def __init__(self, base_url='http://127.0.0.1:8001/v1', *, api_key='', transport=None,
            context_policy=LEGACY_CONTEXT_POLICY):
        url = urlsplit(base_url)
        require(url.scheme in ('http', 'https') and url.hostname in ('127.0.0.1', '::1')
            and not any((url.username, url.password, url.query, url.fragment))
            and url.path.rstrip('/') == '/v1', 'INVALID_TOKENIZER_ENDPOINT')
        self.base_url = base_url.rstrip('/')
        self._headers = {'Authorization': 'Bearer ' + api_key} if api_key else {}
        self._transport = transport
        self.context_policy = checked_policy(context_policy)

    @classmethod
    def configured(cls, *, context_policy=LEGACY_CONTEXT_POLICY):
        from app.core.config import settings
        require(settings.llm_model == MODEL, 'TOKENIZER_MODEL_MISMATCH')
        return cls(settings.llm_base_url, api_key=settings.llm_api_key, context_policy=context_policy)

    @staticmethod
    def _json(response):
        response.raise_for_status()
        require(len(response.content) <= 2 * 1024 * 1024, 'TOKENIZER_RESPONSE_LIMIT')
        return response.json()

    async def count(self, messages_raw):
        policy = checked_policy(self.context_policy)
        require(type(messages_raw) is bytes, 'INVALID_TOKENIZER_MESSAGES')
        messages = json.loads(messages_raw)
        require(type(messages) is list and len(messages) == 2
            and [m.get('role') for m in messages] == ['system', 'user']
            and all(set(m) == {'role', 'content'} and type(m['content']) is str for m in messages),
            'INVALID_TOKENIZER_MESSAGES')
        try:
            async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False,
                    transport=self._transport) as client:
                async def identity():
                    data = self._json(await client.get(self.base_url + '/models', headers=self._headers))
                    models = [m for m in data['data'] if m['id'] == MODEL]
                    require(len(models) == 1, 'TOKENIZER_MODEL_MISMATCH')
                    limit = policy.resolve(models[0].get('max_model_len'))
                    # /tokenizer_info is unavailable on this server. This binds
                    # the observed model declaration, not an invented revision.
                    stable = {k: models[0].get(k) for k in ('id', 'root', 'parent', 'owned_by', 'max_model_len')}
                    return sha(canonical({'endpoint': self.base_url, 'model': stable,
                        'chat_template': 'server-default', 'add_generation_prompt': True})), limit
                before, limit = await identity()
                result = self._json(await client.post(self.base_url[:-3] + '/tokenize',
                    headers=self._headers, json={'model': MODEL, 'messages': messages,
                        'add_generation_prompt': True}))
                require((before, limit) == await identity(), 'TOKENIZER_IDENTITY_CHANGED')
                require(type(result.get('count')) is int and result['count'] > 0,
                    'INVALID_TOKENIZER_COUNT')
                response_limit = result.get('max_model_len')
                require(type(response_limit) is int and response_limit == limit,
                    'TOKENIZER_CONTEXT_MISMATCH')
                require(self.context_policy == policy, 'CONTEXT_POLICY_CHANGED')
        except RuntimeBuildError:
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise RuntimeBuildError('TOKENIZER_UNAVAILABLE') from error
        return TokenReceipt(result['count'], sha(messages_raw), MODEL, limit, before)
