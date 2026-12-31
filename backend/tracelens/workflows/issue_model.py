"""One rate-limited model connection and usage ledger per Agent, across all stages."""

import json
import re
from contextlib import asynccontextmanager

import httpx
from openai import APIError, APIStatusError

from tracelens.model_runtime.chat import chat_completions
from tracelens.observability import log_event, log_scope
from tracelens.workflows.discovery import budget as discovery_budget
from tracelens.model_runtime.errors import MODEL_HTTP_HINTS, ModelError, context_rejected, reservation_rejected
from tracelens.model_runtime.prompt_language import normalize_prompt_language

OUTPUT_ISSUES = {
    'duplicate_scope': ('重复证据未指向本条轨迹保留的独立偏差，请重试。',
                        'repeat_of 只能引用同一 execution 内保留的 independent ID。不同轨迹各自判定，单候选禁用 repeat。',
                        'repeat_of must point to an independent ID within the same execution. Never deduplicate across traces.'),
    'fusion': ('补充行为缺少核验依据，请重试。', '独立行为需写明 trigger、behavior、intervention，证据不足选 uncertain。',
               'Supply trigger, behavior and intervention for independent findings. Use uncertain if unsupported.'),
    'citation': ('原始轨迹引文与步骤不符，请重试。', '请从对应 step 的 text 逐字复制较短的连续原文，不要省略、转义两次或改写。',
                 'Copy a short contiguous literal quote from the same step text. No ellipsis, rewriting or double escaping.'),
    'verification': ('共同原因核验缺少依据，请重试。', '全部为 cause 时须给 trigger、behavior、intervention。证据不足则标出 related、unknown 或 recovered 成员。',
                     'All cause requires trigger, behavior and intervention. Otherwise identify related, unknown or recovered members.'),
    'basis': ('问题合并缺少共同归因依据，请重试。', '合并或复用时在 basis 写明共同触发、错误行为和干预位置。证据不足时不要合并。',
              'For merges or reuse, explain the common trigger, faulty action and intervention in basis. Avoid unsupported merges.'),
    'partition': ('问题分组存在遗漏、重复或无效编号，请重试。', '仅使用本批提供的编号，确保每条记录严格出现一次。已有问题只能使用给出的 group_id。',
                  'Use each supplied case ID exactly once. Only reuse group IDs listed in existing_groups.'),
    'assignment': ('建议与问题组或其证据不匹配，请重试。', '每个问题组恰好输出一条建议或标记证据不足，引用仅限该组提供的证据 ID。',
                   'Account for each group exactly once. Cite evidence only from that group, or mark it insufficient.'),
    'empty': ('模型未返回分析内容，请重试。', '上次未返回内容，请直接输出 JSON。',
              'The previous response was empty. Output the JSON directly.'),
    'length': ('模型输出达到长度上限，分析结果未完整返回。请提高模型的最大输出长度后重试。',
               '上次输出被截断。精简措辞，确保 JSON 完整。',
               'The previous answer was truncated. Keep wording concise and close the JSON object.'),
    'format': ('模型返回的分析结构不符合要求，请重试。', '上次 JSON 结构不正确。按示例输出，勿添加字段或解释。',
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


def _read_check_retry(content):
    """Accept one complete JSON object followed only by stray closing delimiters."""
    try:
        return read_json(content)
    except json.JSONDecodeError as exc:
        if not re.fullmatch(r'[}\] \t\r\n]+', exc.doc[exc.pos:]):
            raise

        def unique_fields(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError('duplicate field in recovered response')
            return obj

        # Parse the entire prefix. Never complete a truncated object or pick between answers.
        value = json.loads(exc.doc[:exc.pos], object_pairs_hook=unique_fields)
        if not isinstance(value, dict) or set(value) != {'checks'}:
            raise
        log_event('discovery.extra_closers', stage='verification')
        return value


@asynccontextmanager
async def improvement_model(settings, *, operation='improvement_generation'):
    usage = {'requests': 0, 'prompt_tokens': 0, 'completion_tokens': 0}

    async def count_request(_request):
        usage['requests'] += 1

    async with chat_completions(settings, operation, count_request) as complete:
        yield ImprovementModel(settings, complete, usage, operation)


class ImprovementModel:
    def __init__(self, settings, complete, usage, operation):
        self.settings = settings
        self.complete = complete
        self.usage = usage
        self.operation = operation
        self.language = normalize_prompt_language(settings.prompt_language)
        self.format_option = {'response_format': {'type': 'json_object'}}
        self.blocked = None
        self.discovery_state = {} if operation == 'issue_discovery' else None

    async def _complete(self, system, user, budget):
        request = {'max_tokens': budget,
                   'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
        try:
            response = await self.complete(**request, **self.format_option)
        except APIStatusError as exc:
            if not (self.format_option and exc.status_code in {400, 422}
                    and any(term in str(exc.body).lower() for term in ('response_format', 'json mode'))):
                raise
            self.format_option = {}
            log_event('model.response_format_fallback', level='WARNING', operation=self.operation,
                      http_status=exc.status_code, error_code='unsupported_json_mode')
            response = await self.complete(**request)
        if response.usage:
            for field in ('prompt_tokens', 'completion_tokens'):
                self.usage[field] += getattr(response.usage, field, 0) or 0
        return (response.choices[0] if response.choices else None), response.usage

    async def _discovery_completion(self, system, user, budget, stage):
        """Allow for hidden reasoning before splitting a valid evidence window."""
        state = self.discovery_state
        initial = min(self.settings.max_tokens, discovery_budget.OUTPUT_LIMIT)
        pressure = None
        while True:
            try:
                with log_scope(stage=stage, output_limit=budget):
                    choice, usage = await self._complete(system, user, budget)
            except APIStatusError as exc:
                if budget <= initial or not reservation_rejected(exc.status_code, exc.body):
                    raise
                # A larger reservation can exceed an otherwise valid context.
                # Back off on explicit size errors only, never on auth or rate limits.
                budget = max(initial, (budget + 1) // 2)
                state['output_limit'] = budget
                log_event('discovery.output_budget_reduced', operation=self.operation, stage=stage,
                          http_status=exc.status_code, output_limit=budget)
                if budget == initial and pressure:
                    # This very request already exhausted the initial allowance.
                    raise discovery_budget.overflow(stage, self.usage, pressure=pressure, limit=budget) from exc
                continue
            pressure = discovery_budget.reasoning_pressure(choice, usage)
            if not pressure:
                return choice, budget
            log_event('model.response_rejected', level='WARNING', operation=self.operation, stage=stage,
                      error_code='length', output_limit=budget, output_tokens=pressure.get('output_tokens'),
                      reasoning_tokens=pressure.get('reasoning_tokens'))
            if budget >= self.settings.max_tokens or 'output_limit' in state:
                raise discovery_budget.overflow(stage, self.usage, pressure=pressure, limit=budget)
            # Keep the exact prompt, case IDs and citations. Remember the learned
            # allowance across stages and retries of this task, never across tasks.
            budget = state['output_limit'] = self.settings.max_tokens
            log_event('discovery.output_budget_raised', operation=self.operation, stage=stage,
                      output_limit=budget, **pressure)

    async def ask(self, prompt, payload, validate, stage):
        """Repair one invalid response. Validators only return independently grounded partial items."""
        if self.blocked:
            raise ModelError(self.blocked, usage=self.usage)
        user = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        system = prompt
        discovery = self.operation == 'issue_discovery' and stage in discovery_budget.STAGES
        budget = min(self.settings.max_tokens, discovery_budget.OUTPUT_LIMIT)
        if discovery:
            budget = min(self.settings.max_tokens, self.discovery_state.get('output_limit', budget))
        best = None
        try:
            for attempt in range(2):
                if discovery:
                    choice, budget = await self._discovery_completion(system, user, budget, stage)
                else:
                    with log_scope(stage=stage, output_limit=budget):
                        choice, _ = await self._complete(system, user, budget)
                issue = 'empty'
                if choice:
                    content = choice.message.content
                    if choice.finish_reason == 'content_filter' or getattr(choice.message, 'refusal', None):
                        log_event('model.response_rejected', level='WARNING', stage=stage, error_code='filtered')
                        raise ModelError('模型拒绝返回结果或触发内容过滤。', usage=self.usage)
                    if choice.finish_reason in discovery_budget.LENGTH_REASONS:
                        issue = 'length'
                        if discovery:
                            # Do not repeat a multi-item request that cannot fit. Give an
                            # indivisible request one compact retry within its configured limit.
                            if discovery_budget.splittable(payload) or discovery_budget.can_narrow(payload) or attempt:
                                log_event('model.response_rejected', level='WARNING', operation=self.operation,
                                          stage=stage, error_code=issue)
                                raise discovery_budget.overflow(stage, self.usage)
                            budget = self.discovery_state.get('output_limit', self.settings.max_tokens)
                        elif stage == "suggestions" and len(payload.get("groups", ())) > 1 and not best:
                            raise ModelError(OUTPUT_ISSUES["length"][0], issues=["length"], usage=self.usage)
                        else:
                            budget = min(self.settings.max_tokens, 8192)
                    elif content and content.strip():
                        try:
                            # Preserve the normal correction before trying to avoid a split or a restart.
                            retry_checks = (attempt == 1 and discovery and stage == 'verification'
                                            and 'checks' in payload and choice.finish_reason == 'stop')
                            data = _read_check_retry(content) if retry_checks else read_json(content)
                            answer, issues = validate(data)
                        except (ValueError, RecursionError):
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
                log_event('model.response_rejected', level='WARNING', operation=self.operation,
                          stage=stage, error_code=issue)
                system = prompt + '\n' + (zh if self.language == 'zh' else en)
            if best:
                return best
            raise ModelError(error, issues=[issue], usage=self.usage)
        except APIStatusError as exc:
            if discovery and context_rejected(exc.status_code, exc.body):
                log_event('model.response_rejected', level='WARNING', operation=self.operation, stage=stage,
                          error_code='context', http_status=exc.status_code)
                raise discovery_budget.overflow(stage, self.usage, 'context') from exc
            if context_rejected(exc.status_code, exc.body):
                if best:
                    return best
                raise ModelError('分析请求超过模型上下文限制，请检查模型上下文长度。', issues=['context'],
                                 usage=self.usage) from exc
            hint = MODEL_HTTP_HINTS.get(exc.status_code, '请检查模型服务状态。')
            message = f'模型请求失败（HTTP {exc.status_code}）。{hint}'
            if exc.status_code in (401, 403, 404, 429):
                self.blocked = message
            if best:
                return best
            raise ModelError(message, usage=self.usage) from exc
        except (APIError, httpx.HTTPError) as exc:
            if best:
                return best
            raise ModelError('模型连接失败或超时，请检查系统设置后重试。', usage=self.usage) from exc
