"""One rate-limited model connection and usage ledger per Agent, across all stages."""

import json
import os
import re
from contextlib import asynccontextmanager

import httpx
from openai import APIError, APIStatusError, AsyncOpenAI

from tracelens.model_runtime.request_log import complete_chat
from tracelens.observability import log_event
from tracelens.model_runtime.errors import MODEL_HTTP_HINTS, ModelError
from tracelens.model_runtime.concurrency import ModelSlots
from tracelens.model_runtime.headers import merge_headers
from tracelens.model_runtime.prompt_language import normalize_prompt_language

OUTPUT_ISSUES = {
    'partition': ('问题分组存在遗漏、重复或无效编号，请重试。', '仅使用本批提供的编号，确保每条记录严格出现一次。已有问题只能使用给出的 group_id。',
                  'Use each supplied case ID exactly once. Only reuse group IDs listed in existing_groups.'),
    'assignment': ('建议与问题组或其证据不匹配，请重试。', '每个问题组恰好输出一条建议或标记证据不足，引用仅限该组提供的证据 ID。',
                   'Account for each group exactly once. Cite evidence only from that group, or mark it insufficient.'),
    'empty': ('模型未返回建议内容，请重试。', '上次未返回内容，请直接输出 JSON。',
              'The previous response was empty. Output the JSON directly.'),
    'length': ('模型输出达到长度上限，建议未完整返回。请提高模型的最大输出长度后重试。',
               '上次输出被截断。精简措辞，确保 JSON 完整。',
               'The previous answer was truncated. Keep wording concise and close the JSON object.'),
    'format': ('模型返回的建议结构不符合要求，请重试。', '上次 JSON 结构不正确。按示例输出，勿添加字段或解释。',
               'The previous JSON did not match the schema. Use exactly the example fields and omit commentary.'),
    'evidence': ('模型引用了未提供的证据，建议未通过校验，请重试。', '上次包含无效引用。请从上面的证据 ID 列表逐字复制。',
                 'The previous answer used an invalid reference. Copy each ID exactly from the allowed list above.'),
}
JSON_FENCE = re.compile(r'^\s*```(?:json)?[^\S\n]*\r?\n(.*?)^\s*```[^\S\n]*$', re.IGNORECASE | re.MULTILINE | re.DOTALL)


def read_json(content):
    text = content.strip().lstrip('\ufeff').strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        fences = JSON_FENCE.findall(text)
        if len(fences) != 1 or text.count('```') != 2:
            raise
        payload = json.loads(fences[0])
    return payload


@asynccontextmanager
async def improvement_model(settings):
    usage = {'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0}

    async def count_request(_request):
        usage['requests'] += 1

    base = settings.base_url.strip().rstrip('/').removesuffix('/chat/completions').rstrip('/')
    headers = merge_headers({'Authorization': f'Bearer {settings.api_key or "EMPTY"}'}, settings.headers)
    trust_env = os.getenv('DETECTOR_HTTP_TRUST_ENV', '').strip().lower() in {'1', 'true', 'yes', 'on'}
    transport = httpx.AsyncClient(trust_env=trust_env, timeout=settings.timeout, follow_redirects=True,
                                  event_hooks={'request': [count_request]})
    ModelSlots.for_settings(settings).attach_async(transport, operation="improvement_generation", model=settings.model)
    async with AsyncOpenAI(base_url=base, api_key=settings.api_key or 'EMPTY', default_headers=headers,
                           timeout=settings.timeout, max_retries=settings.max_retries, http_client=transport) as client:
        yield ImprovementModel(settings, client, usage)


class ImprovementModel:
    def __init__(self, settings, client, usage):
        self.settings = settings
        self.client = client
        self.usage = usage
        self.language = normalize_prompt_language(settings.prompt_language)
        self.format_option = {'response_format': {'type': 'json_object'}}
        self.blocked = None

    async def _complete(self, system, user, budget):
        request = {'model': self.settings.model, 'max_tokens': budget,
                   'extra_body': self.settings.request_parameters or None,
                   'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
        try:
            response = await complete_chat(self.client, **request, **self.format_option)
        except APIStatusError as exc:
            if not (self.format_option and exc.status_code in {400, 422}
                    and any(term in str(exc.body).lower() for term in ('response_format', 'json mode'))):
                raise
            self.format_option = {}
            log_event('model.response_format_fallback', level='WARNING', operation='improvement_generation',
                      http_status=exc.status_code, error_code='unsupported_json_mode')
            response = await complete_chat(self.client, **request)
        if response.usage:
            for field in ('prompt_tokens', 'completion_tokens'):
                self.usage[field] += getattr(response.usage, field, 0) or 0
        return response.choices[0] if response.choices else None

    async def ask(self, prompt, payload, validate, stage):
        """Repair one invalid response. Validators only return independently grounded partial items."""
        if self.blocked:
            raise ModelError(self.blocked, usage=self.usage)
        user = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        system = prompt
        budget = min(self.settings.max_tokens, 4096)
        best = None
        try:
            for _ in range(2):
                choice = await self._complete(system, user, budget)
                issue = 'empty'
                if choice:
                    content = choice.message.content
                    if choice.finish_reason == 'content_filter' or getattr(choice.message, 'refusal', None):
                        log_event('model.response_rejected', level='WARNING', stage=stage, error_code='filtered')
                        raise ModelError('模型拒绝返回建议或触发内容过滤。', usage=self.usage)
                    if choice.finish_reason == 'length':
                        issue = 'length'
                        budget = min(self.settings.max_tokens, 8192)
                    elif content and content.strip():
                        try:
                            answer, issues = validate(read_json(content))
                        except ValueError:
                            issue = 'format'
                        else:
                            if not issues:
                                if best and best.get('status') == 'partial' and not answer.get('suggestions'):
                                    return best
                                return answer
                            issue = 'evidence' if 'evidence' in issues else issues[0]
                            if answer.get('suggestions') and (not best or len(answer['suggestions']) > len(best['suggestions'])):
                                best = answer
                error, zh, en = OUTPUT_ISSUES[issue]
                log_event('model.response_rejected', level='WARNING', operation='improvement_generation',
                          stage=stage, error_code=issue)
                system = prompt + '\n' + (zh if self.language == 'zh' else en)
            if best:
                return best
            raise ModelError(error, usage=self.usage)
        except APIStatusError as exc:
            hint = MODEL_HTTP_HINTS.get(exc.status_code, '请检查模型服务状态。')
            message = f'模型请求失败（HTTP {exc.status_code}）。{hint}'
            if exc.status_code in (401, 403, 404):
                self.blocked = message
            if best:
                return best
            raise ModelError(message, usage=self.usage) from exc
        except (APIError, httpx.HTTPError) as exc:
            if best:
                return best
            raise ModelError('模型连接失败或超时，请检查系统设置后重试。', usage=self.usage) from exc
