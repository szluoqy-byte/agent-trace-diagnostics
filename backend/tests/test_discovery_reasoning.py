"""Per-task discovery output limits for reasoning-heavy Chat Completions gateways."""

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIStatusError

from test_trajdebug import provider  # noqa: F401
from tracelens.config import Settings
from tracelens.log_query import read_events
from tracelens.model_runtime.errors import ModelError
from tracelens.observability import ServiceLog, log_scope
from tracelens.workflows.discovery import budget, raw
from tracelens.workflows.issue_model import ImprovementModel, improvement_model


@pytest.mark.parametrize('stream', [False, True])
async def test_reasoning_exhaustion_keeps_same_indexed_evidence_then_remembers_allowance(provider, tmp_path, stream):
    url, requests, state = provider
    settings = Settings(data_dir=tmp_path, base_url=url, model='test-gateway', max_tokens=65535,
                        max_retries=0, prompt_language='zh', stream=stream)
    service = ServiceLog(tmp_path / 'logs', 'INFO', 100000, 1, False)
    traces = {tid: {'messages': [dict(role='tool', content=tid * 3500, step=i) for i in range(2)]}
              for tid in ('a', 'b')}
    sources = [dict(trace_id=k, ref='R' + str(i), title=k, pending=True, digest=raw.digest(data))
               for i, (k, data) in enumerate(traces.items(), 1)]

    def provide(_, body):
        views = json.loads(body).get('traces')
        if not views:
            return {'ok': True}
        return {'traces': [dict(id=v['id'], findings=[dict(step=1, quote='P1', summary='example', category='action')])
                           for v in views]}

    def exhaust(response):
        if requests[-1]['request']['max_tokens'] <= 8192:
            cap = requests[-1]['request']['max_tokens']
            response['choices'][0].update(finish_reason='length', message={'role': 'assistant', 'content': ''})
            response['usage'] = dict(prompt_tokens=15042, completion_tokens=cap, total_tokens=15042 + cap,
                                     completion_tokens_details={'reasoning_tokens': cap - 1})

    state.update(extra_request_reply=provide, override_response=exhaust)
    done = {}
    with log_scope(service=service):
        async with improvement_model(settings, operation='issue_discovery') as model:
            await raw.extract(model, sources, traces.get, done)
            assert model.usage == {'requests': 2, 'prompt_tokens': 15052, 'completion_tokens': 4101}
            assert model.discovery_state['output_limit'] == 65535
            assert not model.discovery_state['caps']
            saved = json.loads(json.dumps(model.discovery_state))
        # An explicit retry of this task keeps the effective budget for the next stage.
        async with improvement_model(settings, operation='issue_discovery') as resumed:
            resumed.discovery_state = saved
            await budget.ask(resumed, 'compare', {'cases': [{'id': 'E1'}]}, lambda d: (d, []), 'grouping')
        async with improvement_model(settings, operation='issue_discovery') as fresh:
            assert not fresh.discovery_state
    assert list(done) == list(traces)
    assert all(item['samples'][0]['quote'] in traces[key]['messages'][1]['content'] for key, item in done.items())
    assert [c['request']['max_tokens'] for c in requests] == [4096, 65535, 65535]
    assert requests[0]['request']['messages'] == requests[1]['request']['messages']
    events = list(read_events(service.directory))
    finished = [e for e in events if e['event'] == 'model.request.finished']
    assert [(e['stage'], e['output_limit']) for e in finished] == [
        ('raw_references', 4096), ('raw_references', 65535), ('grouping', 65535)]
    assert finished[0]['reasoning_tokens'] == 4095
    raised, = [e for e in events if e['event'] == 'discovery.output_budget_raised']
    assert raised['error_code'] == 'reasoning_limit' and raised['output_limit'] == 65535
    assert 'a' * 100 not in str(events)


def result(reason='stop', content='{}', tokens=10, reasoning=None):
    details = None if reasoning is None else SimpleNamespace(reasoning_tokens=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=reason, message=SimpleNamespace(content=content))],
                           usage=SimpleNamespace(prompt_tokens=50, completion_tokens=tokens, completion_tokens_details=details))


def connection(call, cap=65535):
    return ImprovementModel(SimpleNamespace(prompt_language='zh', max_tokens=cap), call,
                            dict(prompt_tokens=0, completion_tokens=0), 'issue_discovery')


async def ask(model, rows):
    return await budget.ask(model, 'compare', {'cases': rows}, lambda d: (d, []), 'grouping')


@pytest.mark.parametrize('reason,code', [('context_length_exceeded', 'maximum context length'),
                                         ('invalid_request_error', 'max_tokens is too large')])
async def test_reserved_output_cannot_overrun_context_or_waste_lower_tier_retries(reason, code):
    sent = []

    async def complete(**params):
        n = params['max_tokens']
        sent.append(n)
        if n <= 8192:
            return result('length', '{"start":', n, n - 12)
        if n > 16384:
            response = httpx.Response(400, request=httpx.Request('POST', 'https://example.test'))
            raise APIStatusError(code, response=response, body={'code': reason, 'message': code})
        return result()

    model = connection(complete)
    await ask(model, ['a', 'b'])
    await ask(model, ['c', 'd'])
    assert sent == [4096, 65535, 32768, 16384, 16384]
    assert model.discovery_state['output_limit'] == 16384


async def test_no_usage_breakdown_and_truncated_after_expansion_still_splits():
    sent = []

    async def complete(**params):
        rows = json.loads(params['messages'][1]['content'])['cases']
        sent.append((len(rows), params['max_tokens']))
        return result('length', None) if len(rows) > 1 else result()

    model = connection(complete, 12000)
    await budget.run(['a', 'b'], lambda rows: ask(model, rows))
    assert sent == [(2, 4096), (2, 12000), (1, 12000), (1, 12000)]


async def test_exhaustion_at_configured_maximum_stops_on_smallest_unit():
    sent = []

    async def complete(**params):
        sent.append(params['max_tokens'])
        return result('length', '', 2048, 2047)

    model = connection(complete, 2048)
    with pytest.raises(ModelError, match='问题归组.*2048.*推理占 2047'):
        await budget.run(['a', 'b'], lambda rows: ask(model, rows))
    assert sent == [2048, 2048]
    assert model.usage['completion_tokens'] == 4096
