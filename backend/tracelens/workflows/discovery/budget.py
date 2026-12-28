"""Request bounds for discovery. Only validated, task-local answers are resumable."""

import json
from copy import deepcopy
from hashlib import sha256

from tracelens.model_runtime.errors import ModelError
from tracelens.observability import log_event


# Size the JSON independently of hidden reasoning. This is the initial
# allowance, not a ceiling on what the selected connection can generate.
OUTPUT_LIMIT = 4096
LENGTH_REASONS = ('length', 'max_tokens', 'max_output_tokens')
STAGES = {'raw_observations': '原文提取', 'raw_references': '原文取证', 'raw_selection': '跨段去重',
          'fusion': '诊断与原文融合', 'grouping': '问题归组', 'verification': '问题核验'}


def context_rejected(exc):
    if exc.status_code == 413:
        return True
    if exc.status_code not in (400, 422):
        return False
    return (getattr(exc, 'code', '') in ('context_length_exceeded', 'input_too_long', 'context_window_exceeded')
            or any(text in str(exc).lower() for text in (
                'maximum context length', 'context length exceeded', 'context_length_exceeded',
                'request too large', 'prompt is too long', 'input is too long', 'input length exceeds',
                'context window exceeded', '上下文长度超过', '超出上下文')))


def reservation_rejected(exc):
    """The model may reserve input and output together, or cap output separately."""
    if exc.status_code not in (400, 422):
        return False
    text = (str(exc) + ' ' + str(exc.body)).lower()
    return context_rejected(exc) or (
        any(k in text for k in ('max_tokens', 'max_completion_tokens', 'max_output_tokens'))
        and any(k in text for k in ('too large', 'must be less', 'maximum allowed', 'at most', 'exceeds',
                                    'less than or equal', '超过上限')))


def reasoning_pressure(choice, usage):
    """Use per-response counts only. Do not inspect or persist reasoning text."""
    if (not choice or choice.finish_reason not in LENGTH_REASONS
            or getattr(choice.message, 'refusal', None)):
        return None
    output = getattr(usage, 'completion_tokens', None)
    details = getattr(usage, 'completion_tokens_details', None)
    reasoning = (details.get('reasoning_tokens') if isinstance(details, dict)
                 else getattr(details, 'reasoning_tokens', None))
    if reasoning is None:
        reasoning = getattr(usage, 'reasoning_tokens', None)
    if isinstance(output, int) and output > 0 and isinstance(reasoning, int) and reasoning >= output * 0.8:
        return {'error_code': 'reasoning_limit', 'reasoning_tokens': reasoning, 'output_tokens': output}
    # Some gateways omit the breakdown. Allow one expansion for an empty
    # truncated answer without claiming to know how the tokens were consumed.
    if not (choice.message.content or '').strip():
        return {'error_code': 'empty_length', 'output_tokens': output}
    return None


def weight(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))


def signature(*parts):
    data = json.dumps(parts, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return sha256(data.encode()).hexdigest()


def size(payload):
    if 'checks' in payload:
        return sum(len(c['members']) for c in payload['checks'])
    if 'executions' in payload:
        return sum(len(e['candidates']) for e in payload['executions'])
    return len(payload.get('traces') or payload.get('cases') or payload.get('candidates') or [])


def splittable(payload):
    if 'candidates' in payload:
        return len(payload['candidates']) > 4
    if 'checks' in payload:
        checks = payload['checks']
        return len(checks) > 1 or len(checks[0]['members']) > 2
    if 'executions' in payload:
        return len(payload['executions']) > 1
    return size(payload) > 1


def can_narrow(payload):
    """A single execution can still split by primary steps, never by its overlap."""
    if len(payload.get('traces', ())) != 1:
        return False
    trace, = payload['traces']
    span = trace.get('segment')
    steps = trace['steps']
    if not span:
        return len(steps) > 1
    return sum(span['first'] <= s['step'] <= span['last'] for s in steps) > 1


def overflow(stage, usage, code='length', *, pressure=None, limit=None):
    reason = '模型输出达到长度上限' if code == 'length' else '模型请求超过输入或上下文限制'
    if pressure and pressure['error_code'] == 'reasoning_limit':
        reason += (f"（本次请求上限 {limit}，实际输出 {pressure['output_tokens']} token，"
                   f"其中推理占 {pressure['reasoning_tokens']} token）。请检查模型推理强度或网关生成限制")
    return ModelError(f'{STAGES[stage]}阶段{reason}。已保留完成的分析，重试将复用有效结果。'
                      '若最小分析单元仍无法完成，请检查模型的上下文和最大输出配置。',
                      issues=[code], usage=usage)


def too_large(exc):
    return 'length' in exc.issues or 'context' in exc.issues


def halves(items):
    midpoint = len(items) // 2
    return items[:midpoint], items[midpoint:]


async def run(items, submit, divide=halves):
    """Commit the left half before building the right, so the latter sees the updated catalog."""
    try:
        await submit(items)
    except ModelError as exc:
        if not too_large(exc):
            raise
        left, right = divide(items)
        if not left or not right:
            raise
        await run(left, submit, divide)
        await run(right, submit, divide)


async def ask(model, prompt, payload, validate, stage):
    """Learn smaller batches per stage and resume only identical validated comparisons.

    Extraction and fusion keep materialized per-execution results instead. Grouping
    and verification use report-local IDs, so any change to the request invalidates
    a cached reply. The cache is discarded on success.
    """
    state = getattr(model, 'discovery_state', None)
    cache = state is not None and stage in ('grouping', 'verification', 'raw_selection')
    if cache:
        key = signature(stage, prompt, payload)
        answers = state.setdefault('answers', {})
        if key in answers:
            return deepcopy(answers[key])
    count = size(payload)
    caps = state.setdefault('caps', {}) if state is not None else {}
    limits = state.setdefault('input_limits', {}) if state is not None else {}
    # A context rejection is about input size, not the number of executions.
    # Avoid penalizing later small cases for one exceptionally large execution.
    raw = stage in ('raw_observations', 'raw_references')
    limit_key = 'raw_input' if raw else stage
    can_reduce = (splittable(payload) or (raw and can_narrow(payload))
                  or len(payload.get('existing_groups', ())) > 1)
    if limit_key in limits and can_reduce and len(prompt) + weight(payload) >= limits[limit_key]:
        raise overflow(stage, model.usage, 'context')
    if stage in caps and count > caps[stage] and splittable(payload):
        raise overflow(stage, model.usage)
    # Before starting another request, all earlier validated results are materialized.
    if checkpoint := getattr(model, 'discovery_checkpoint', None):
        checkpoint()
    try:
        result = await model.ask(prompt, payload, validate, stage)
    except ModelError as exc:
        if too_large(exc) and can_reduce:
            if 'context' in exc.issues:
                chars = len(prompt) + weight(payload)
                limits[limit_key] = min(limits.get(limit_key, chars), chars)
            elif splittable(payload):
                caps[stage] = min(caps.get(stage, count), (count + 1) // 2)
            log_event('discovery.window_split', stage=stage, expected_count=count, error_code=exc.issues[0])
        raise
    if cache:
        answers[key] = deepcopy(result)
    return result
