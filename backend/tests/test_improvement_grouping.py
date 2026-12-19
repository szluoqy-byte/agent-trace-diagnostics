"""Structural invariants of the two-stage improvement workflow, independent of model quality."""

from collections import Counter, defaultdict
import json

import pytest

from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.workflows.improvements.grouping import batches, validate_partition
from tracelens.workflows.improvements.task import advice_inputs, generate_agent_suggestions, validate_suggestions


def case(n, **extra):
    return dict({'id': f'E{n}', 'trace_id': f't-{n}', 'step': n, 'summary': f'fault {n}', 'category': '',
                 'outcome_deviation': '', 'quote': 'operation failed', 'source': 'ai'}, **extra)


def issue(n, **extra):
    return dict({'id': f'G{n}', 'label': f'mechanism {n}', 'priority': 'low', 'member_ids': [f'E{n}'],
                 'representative_ids': [f'E{n}']}, **extra)


def advice(n, **extra):
    return dict({'group_id': f'G{n}', 'problem': 'problem', 'priority': 'low', 'change': 'action',
                 'verification': 'pass condition', 'evidence_ids': [f'E{n}']}, **extra)


@pytest.mark.parametrize('changes', [
    {'member_ids': ['E1']}, {'member_ids': ['E1', 'E1']}, {'member_ids': ['E1', 'E9']},
    {'group_id': 'G2'}, {'group_id': 'G1', 'label': 'unrelated mechanism'}, {'label': 'existing'},
])
def test_partition_rejects_gaps_double_count_and_stale_or_conflicting_ids(changes):
    payload = {'cases': [case(1), case(2)], 'existing_groups': [{'id': 'G1', 'label': 'existing'}]}
    group = {'priority': 'high', 'label': 'new', 'member_ids': ['E1', 'E2'], **changes}
    assert validate_partition({'groups': [group]}, payload)[1] == ['partition']
    existing = {'priority': 'high', 'member_ids': ['E1'], 'group_id': 'G1'}
    assert validate_partition({'groups': [existing], 'unassigned_ids': ['E2']}, payload)[1] == []


def test_batch_compaction_never_combines_different_semantics_hidden_by_preview():
    quote = 'x' * 600
    base = case(1, quote=quote)
    alias = dict(base, id='E2', trace_id='another')
    other = dict(base, id='E3', quote='x' * 300 + 'different' + 'x' * 300)
    [(_, ids)] = batches([base, alias, other], 4096)
    assert ids == {'E1': ['E1', 'E2'], 'E3': ['E3']}
    assert base['quote'] == quote
    long = [case(i, summary='x'*750, task_description='t'*320) for i in range(33)]
    assert max(len(batch) for batch, _ in batches(long, 4096)) < 20
    assert max(len(batch) for batch, _ in batches(long, 1024)) <= 6


@pytest.mark.parametrize('bad', [advice(2, evidence_ids=['E1']), advice(2, change=''), advice(2, evidence_ids=['E20'])])
def test_invalid_advice_never_discards_a_valid_sibling_or_crosses_groups(bad):
    batch = [{**issue(i), 'evidence': [case(i)]} for i in (1, 2)]
    data = {'suggestions': [advice(1, evidence_ids=['E1', 'E1']), bad]}
    valid, issues = validate_suggestions(data, batch)
    assert issues == ['assignment']
    assert valid['suggestions'] == [{**advice(1), 'trace_count': 1}]
    valid, issues = validate_suggestions({'suggestions': [advice(1), advice(1)],
                                          'insufficient_group_ids': ['G2']}, batch)
    assert issues and not valid['suggestions']


def test_retry_reranks_after_new_high_priority_issue_and_refreshes_changed_group():
    prior = {'groups': [issue(i) for i in range(1, 11)],
             'suggestions': [advice(i) for i in range(2, 11)], 'insufficient_group_ids': ['G1']}
    cases = {f'E{i}': case(i) for i in range(1, 13)}
    cases['E12']['source'] = 'modified'
    groups = [issue(11, priority='high'), issue(1, member_ids=['E1', 'E12'])] + [issue(i) for i in range(2, 11)]
    pending, saved, insufficient = advice_inputs(groups, cases, prior)
    assert [g['id'] for g in pending] == ['G11', 'G1'] and not insufficient
    assert groups[1]['representative_ids'][0] == 'E12'
    assert not groups[-1]['representative_ids'] and 'G10' not in saved
    assert len(saved) == 8


async def test_500_cases_rank_rare_high_impact_group_above_frequent_low_priority(tmp_path, provider):
    endpoint, calls, state = provider
    config = Settings(data_dir=tmp_path, base_url=endpoint, model='fixture', max_retries=0, prompt_language='en')
    agent = {'agent': {'name': 'orders'}, 'samples': [case(i) for i in range(1, 501)], 'count': 500}

    def reply(system, user):
        payload = json.loads(user)
        if 'cases' in payload:
            assert 'failure mechanism' in system
            existing = {g['label']: g['id'] for g in payload['existing_groups']}
            clusters = defaultdict(list)
            for row in payload['cases']:
                n = row['step']
                clusters['approval' if n == 500 else f'fault {n%11}'].append(row['id'])
            return {'groups': [{'group_id': existing.get(k), 'label': k, 'member_ids': ids,
                                'priority': 'high' if k == 'approval' else 'low'} for k, ids in clusters.items()]}
        assert 'engineering improvement' in system and len(payload['groups']) <= 4
        return {'suggestions': [advice(0, group_id=g['id'], evidence_ids=[g['evidence'][0]['id']])
                                for g in payload['groups']]}

    state['extra_request_reply'] = reply
    result = await generate_agent_suggestions(agent, '', config)
    assert result['status'] == 'completed'
    assert len(calls) == 25 + 3
    assert len(result['groups']) == 12 and len(result['suggestions']) == 10
    assert Counter(ref for group in result['groups'] for ref in group['member_ids']) == Counter(
        f'E{i}' for i in range(1, 501))
    assert result['groups'][0]['member_ids'] == ['E500']
    assert result['suggestions'][0]['evidence_ids'] == ['E500']
    assert result['suggestions'][0]['priority'] == 'high'
    assert not any(group['representative_ids'] for group in result['groups'][10:])


async def test_cross_group_repair_and_retry_send_only_unfinished_suggestion(tmp_path, provider):
    endpoint, calls, state = provider
    config = Settings(data_dir=tmp_path, base_url=endpoint, model='fixture', prompt_language='zh')
    agent = {'agent': {'name': 'orders'}, 'samples': [case(1), case(2)], 'count': 2}
    def reply(system, user):
        if 'cases' in json.loads(user):
            return {'groups': [{'label': f'问题{i}', 'priority': 'low', 'member_ids': [f'E{i}']} for i in (1, 2)]}
        return {'suggestions': [advice(1), advice(2, evidence_ids=['E1'])]}

    state['extra_request_reply'] = reply
    partial = await generate_agent_suggestions(agent, '', config)
    assert partial['status'] == 'partial' and partial['failed_group_ids'] == ['G2']
    assert len(calls) == 3
    state['extra_request_reply'] = lambda *_: {'suggestions': [advice(2)]}
    result = await generate_agent_suggestions(agent, '', config, prior=partial)
    assert result['status'] == 'completed' and len(calls) == 4
    group, = json.loads(calls[-1]['request']['messages'][1]['content'])['groups']
    assert group['id'] == 'G2'
    assert [s['group_id'] for s in result['suggestions']] == ['G1', 'G2']
