"""Test recovery after a failed correction without changing the initial retry policy."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from tracelens.model_runtime.errors import ModelError
from tracelens.workflows.discovery.verification import _check_window
from tracelens.workflows.issue_model import ImprovementModel, read_json


def client(*responses, operation='issue_discovery', finish='stop'):
    calls = []

    async def complete(**kwargs):
        calls.append(json.loads(kwargs['messages'][1]['content']))
        message = SimpleNamespace(content=responses[len(calls) - 1], refusal=None)
        choice = SimpleNamespace(message=message, finish_reason=finish if len(calls) == 2 else 'stop')
        return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=20, completion_tokens=5))

    settings = SimpleNamespace(prompt_language='zh', max_tokens=16384)
    usage = dict(requests=0, prompt_tokens=0, completion_tokens=0)
    return ImprovementModel(settings, complete, usage, operation), calls


FIRST = {'id': 'C1', 'members': [{'id': 'E1', 'step': 2}]}
SECOND = {'id': 'C2', 'members': [{'id': 'E2', 'step': 3}, {'id': 'E3', 'step': 5}]}


def verdict(check):
    return dict(id=check['id'], reason='uncertain }]"', members=[dict(m, role='unknown') for m in check['members']])


VALID = json.dumps({'checks': [verdict(FIRST)]})


def test_valid_correction_wins_over_recoverable_first_response():
    model, calls = client(VALID + ']}', VALID.replace('unknown', 'recovered'))
    payload = {'checks': [FIRST]}
    answer = asyncio.run(_check_window(model, 'verify', payload))
    assert calls == [payload, payload]
    assert answer['C1']['members'][0]['role'] == 'recovered'


@pytest.mark.parametrize('text', [VALID + ']} }', '\ufeff' + VALID + '\n}', '```json\n' + VALID + ']}\n```'])
def test_complete_correction_with_extra_closers_avoids_restart(text):
    model, calls = client('invalid', text)
    payload = {'checks': [FIRST]}
    answer = asyncio.run(_check_window(model, 'verify', payload))
    assert answer['C1']['reason'] == verdict(FIRST)['reason']
    assert calls == [payload, payload]
    assert model.usage['prompt_tokens'] == 40
    with pytest.raises(ValueError):
        read_json(text)


@pytest.mark.parametrize('text', [
    VALID[:-1], VALID + VALID, VALID + '] x', VALID.replace('C1', 'C9') + '}',
    VALID.replace('"step": 2', '"step": 9, "step": 2') + '}',
    VALID.replace('unknown', 'cause') + '}', VALID.replace('unknown', 'invalid') + '}',
    '{"checks": [], "checks": []}}', '{"other": []}}', '{"checks":[,]}}',
])
def test_ambiguous_incomplete_or_unsupported_corrections_still_fail(text):
    model, calls = client(VALID + '}', text)
    with pytest.raises(ModelError):
        asyncio.run(_check_window(model, 'verify', {'checks': [FIRST]}))
    assert len(calls) == 2


def test_only_recheck_failed_verdict_with_all_its_members():
    bad = verdict(SECOND)
    bad['members'][1]['step'] = 4
    model, calls = client('invalid', json.dumps({'checks': [verdict(FIRST), bad]}) + ']}',
                          json.dumps({'checks': [verdict(SECOND)]}))
    payload = {'checks': [FIRST, SECOND]}
    result = asyncio.run(_check_window(model, 'verify', payload))
    assert calls == [payload, payload, {'checks': [SECOND]}]
    assert result['C2']['members'][1]['step'] == 5
    assert set(result) == {'C1', 'C2'}


@pytest.mark.parametrize('op,stage,payload,finish', [
    ('improvement_generation', 'verification', {'checks': [FIRST]}, 'stop'),
    ('issue_discovery', 'grouping', {'checks': [FIRST]}, 'stop'),
    ('issue_discovery', 'verification', {'cases': []}, 'stop'),
    ('issue_discovery', 'verification', {'checks': [FIRST]}, 'length'),
    ('issue_discovery', 'verification', {'checks': [FIRST]}, 'other'),
    ('issue_discovery', 'verification', {'checks': [FIRST]}, 'content_filter'),
])
def test_other_requests_and_early_termination_still_fail(op, stage, payload, finish):
    model, calls = client('invalid', VALID + '}', operation=op, finish=finish)
    with pytest.raises(ModelError):
        asyncio.run(model.ask('verify', payload, lambda data: (data, []), stage))
    assert calls == [payload, payload]
