"""Omitted actions need independent executions, visible evidence and a fresh verdict."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from tracelens.model_runtime.errors import ModelError
from tracelens.workflows.discovery import delivery, raw, receipts, recovery, witness
from tracelens.workflows.discovery.dependencies import Dependencies
from tracelens.workflows.discovery.verification import verification_stamp

PROOF = dict(trigger='Rejected input', behavior='Repeat invalid call',
             intervention='Check the schema before retrying', reason='Two distinct attempts')


def msg(role, text, name=''):
    return dict(role=role, content=text, name=name)


def attempts():
    return [msg('assistant', 'reserve(seats=2)'), msg('tool', 'Unexpected argument "seats"', 'reserve')] * 2


def source(tid, data):
    return dict(trace_id=tid, ref=tid, digest=raw.digest(data), title=tid, outcome='unknown', pending=True)


def model(ask):
    return SimpleNamespace(language='en', settings=SimpleNamespace(max_tokens=4096), ask=ask, discovery_state={})


def batch(ids):
    data = {tid: dict(messages=attempts()) for tid in ids}
    sources = [source(k, v) for k, v in data.items()]
    return dict(sources=sources, completed={k: dict(samples=[]) for k in ids}, loader=data.get, cases={},
                groups=[], unassigned=[], tested={}, signals=[], counterexamples=[], excluded=set())


def test_attempts_require_distinct_actions_one_turn_and_no_success_in_between():
    first, receipt = attempts()[:2]
    assert list(receipts.episodes(attempts())) == [(receipt['content'], ((0, 1), (2, 3)))]
    assert not list(receipts.episodes([first, receipt, receipt, receipt]))
    for gap in [[msg('user', 'Another request')], [msg('tool', 'ok')], [msg('system', 'info')] * 6]:
        assert not list(receipts.episodes([first, receipt, *gap, first, receipt]))
    for error in ['HTTP 400', 'timeout', '{"status":"ok","message":"Invalid argument"}']:
        assert not list(receipts.episodes([first, msg('tool', error)] * 5))


def test_nomination_uses_distinct_executions_and_never_bridges_or_cuts_groups():
    rows = {k: dict(id=k, trace_id=k) for k in 'abcdefg'}
    established = dict(member_ids=['b', 'e'])
    selected, old = recovery._nominate(rows, [established], {'a'}, 4)
    assert old == established and list(selected) == list('bceg')
    assert not recovery._nominate(rows, [established], set(), 2)[0]
    assert not recovery._nominate(rows, [established, dict(member_ids=['c'])], set(), 6)[0]
    assert not recovery._nominate(rows, [established], {'b'}, 5)[0]
    rows['a']['trace_id'] = 'b'
    assert not recovery._nominate(rows, [], set(), 10)[0]


def test_only_current_raw_sources_are_scanned_and_extraction_is_bound_to_digest():
    work = batch('abcd')
    work['sources'][0].update(diagnosis_digest='diagnosed')
    work['sources'][1].update(pending=False)
    args = (work['sources'], work['completed'], work['loader'], 'en', set())
    rows, _ = next(recovery.candidates(*args))
    assert list(rows) == ['c', 'd']
    work['loader']('d')['messages'].append(msg('user', 'new data'))
    with pytest.raises(ModelError, match='已变化'):
        list(recovery.candidates(*args))


def test_witness_requires_exact_members_and_a_supported_step_for_each_vote():
    a, b = dict(id='a', at=1, vote='same'), dict(id='b', at=2, vote='same')
    allowed = {'a': {1}, 'b': {2}}
    for votes in [[a], [a, a], [a, b, b], [a, {**b, 'at': 1}], [a, {**b, 'at': None}]]:
        assert witness.validate(dict(members=votes, **PROOF), allowed) == ({}, ['evidence'])
    assert witness.validate(dict(members=[a, b], reason='same'), allowed) == ({}, ['verification'])
    assert witness.validate(dict(members=[a, b], **PROOF), allowed) == ({**PROOF, 'at': {'a': 1, 'b': 2}}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize('pass_subset', [True, False])
async def test_exclusion_then_mixed_votes_need_an_independent_unanimous_check(pass_subset):
    seen = []

    async def ask(prompt, payload, validate, stage):
        rows = payload['witnesses']
        assert stage == 'verification' and all(r['eligible_steps'] == [2, 3] for r in rows)
        seen.append([r['id'] for r in rows])
        if len(rows) == 2 and not pass_subset:
            raise ModelError('unavailable')
        votes = [dict(id=r['id'], vote='same', at=2) for r in rows]
        if len(rows) > 2:
            votes[-1].update(vote='different', at=None)
        result, errors = validate(dict(members=votes, **PROOF))
        assert not errors
        return result

    checker = model(ask)
    for _ in range(2):
        work = batch('abcd')
        work['excluded'].add('a-1')
        checkpoint = dict(work['completed'])
        await recovery.recover(checker, **work)
        assert all(not row['samples'] for row in checkpoint.values())
        if pass_subset:
            group, = work['groups']
            assert group['member_ids'] == ['b-1', 'c-1']
            assert [r['step'] for r in group['verification']['citations']] == [2, 2]
            assert group['verification']['stamp'] == verification_stamp(group, work['cases'], [])
            for tid in 'bc':
                item, = work['completed'][tid]['samples']
                assert item['quote'] == attempts()[item['step']]['content']
                assert item['support_quote'] == attempts()[item['support_step']]['content']
                assert not {'execution_facts', 'eligible_steps'} & item.keys()
        else:
            assert not work['groups'] and not work['cases'] and not work['tested']
        assert not work['completed']['a']['samples'] and not work['completed']['d']['samples']
    expected = [['b-1', 'c-1', 'd-1'], ['b-1', 'c-1']]
    assert seen == (expected if pass_subset else [*expected, expected[-1]])


@pytest.mark.asyncio
@pytest.mark.parametrize('verdict', ['failed', 'related', 'cause'])
async def test_extension_preserves_old_evidence_and_identity(verdict):
    work = batch('abc')
    rows, _ = next(recovery.candidates(work['sources'], work['completed'], work['loader'], 'en', set()))
    for k in 'ab':
        sample = {i: v for i, v in rows[k].items() if i not in ('execution_facts', 'eligible_steps')}
        work['cases'][sample['id']] = sample
        work['completed'][k]['samples'].append(sample)
    old = dict(id='G8', issue_key='existing', priority='high', label='original', member_ids=['a-1', 'b-1'])
    work['groups'].append(deepcopy(old))
    before = deepcopy(work['completed'])

    async def ask(prompt, payload, validate, stage):
        check, = payload['checks']
        assert not check['label'] and len(check['members']) == 3
        if verdict == 'failed':
            raise ModelError('unavailable')
        votes = [dict(id=m['id'], role='cause', step=m['step']) for m in check['members']]
        votes[-1]['role'] = verdict
        answer, errors = validate(dict(checks=[dict(id=check['id'], members=votes, **PROOF)]))
        assert not errors
        return answer

    await recovery.recover(model(ask), **work)
    assert all(work['completed'][k] == before[k] for k in 'ab')
    if verdict == 'cause':
        g, = work['groups']
        assert g['member_ids'] == ['a-1', 'b-1', 'c-1']
        assert all(g[k] == old[k] for k in ('issue_key', 'priority', 'id'))
    else:
        assert work['groups'] == [old] and work['completed'] == before


def test_dependency_requires_visible_failure_then_use_in_same_turn_without_competing_action():
    runs = Dependencies('en', {'a', 'b', 'c', 'x'})
    for k in 'abc':
        data = dict(messages=[msg('tool', 'access denied', 'lookup'), msg('assistant', 'using 3 units')])
        if k == 'c':
            data['messages'].insert(1, msg('user', 'Use 3 units'))
        sample = dict(id=k, step=len(data['messages']) - 1, support_step=0, category='unverified input')
        runs.observe(source(k, data), data, [sample])
    assert set(next(runs.proposals())[0]) == {'a', 'b'}
    other = dict(messages=[msg('tool', 'access denied'), msg('assistant', 'using 4 units')])
    runs.observe(source('b', other), other, [dict(id='x', step=1, support_step=0, category='substitute value')])
    assert not list(runs.proposals())


def test_closing_needs_majority_contrast_and_no_matching_receipt_anywhere():
    check = delivery.Claims('en')
    for tid, name in zip('abcdefg', ['send'] * 4 + ['lookup'] * 3, strict=True):
        messages = [msg('tool', 'ok', name), msg('assistant', 'Your message is being sent to the address now.')]
        if tid == 'e':
            messages.insert(0, msg('tool', 'ok', 'send'))
        data = dict(messages=messages)
        check.observe(source(tid, data), data, [])
    rows, _ = next(check.proposals())
    assert set(rows) == {'f', 'g'}
    assert all(r['execution_facts']['usually_preceded_by'] == 'send' for r in rows.values())


@pytest.mark.asyncio
async def test_budget_counts_failed_comparisons_without_materializing_tentative_rows():
    seen = []

    async def fail(prompt, payload, validate, stage):
        seen.append(payload)
        raise ModelError('service unavailable')

    work = batch('abcdefghijklmnop')
    for i, src in enumerate(work['sources']):
        data = work['loader'](src['trace_id'])
        data['messages'] = [msg('assistant', 'submit'),
                            msg('tool', f'Invalid argument "option{i // 2}"')] * 2
        src['digest'] = raw.digest(data)
    await recovery.recover(model(fail), **work)
    assert len(seen) == recovery.MAX_CHECKS
    assert not work['groups'] and not work['cases']
    assert all(not item['samples'] for item in work['completed'].values())


def test_native_tool_calls_and_external_recordings_cannot_be_treated_as_simulation():
    check = delivery.Claims('en')
    for tid in 'abcd':
        data = dict(messages=[msg('assistant', '<tool_call> archive'), msg('assistant', 'Archive completed')])
        if tid == 'c':
            data['messages'][0]['tool_calls'] = [{'name': 'archive'}]
        if tid == 'd':
            data['otel'] = {'version': 1}
        check.observe(source(tid, data), data, [])
    rows, _ = next(check.proposals())
    assert set(rows) == {'a', 'b'}
    assert all(row['support_step'] == 0 and row['step'] == 1 for row in rows.values())


def test_dependency_uses_later_action_and_receipt_in_same_turn_and_excludes_failed_attempt():
    runs = Dependencies('en', {'a', 'b'})
    data = dict(messages=[msg('tool', 'access denied', 'lookup'), msg('assistant', 'apply estimate'),
                          msg('tool', '{"status":"error"}'), msg('assistant', 'save estimated invoice'),
                          msg('tool', 'saved'), msg('user', 'new request'),
                          msg('assistant', 'different task'), msg('tool', 'done')])
    for k in 'ab':
        runs.observe(source(k, data), data, [dict(id=k, step=1, support_step=0, category='estimated input')])
    rows, _ = next(runs.proposals())
    for case in rows.values():
        assert case['eligible_steps'] == [3]
        assert {s['step'] for s in case['context']} == {2, 3, 4}


@pytest.mark.asyncio
@pytest.mark.parametrize('last', ['same', 'unknown'])
async def test_shrinking_subsets_never_inherit_proof_or_retry_until_acceptance(last):
    seen = []

    async def ask(prompt, payload, validate, stage):
        rows = payload['witnesses']
        seen.append(len(rows))
        votes = [dict(id=r['id'], vote='same', at=2) for r in rows]
        if len(rows) > 3 or last != 'same':
            votes[-1].update(vote='unknown', at=None)
        result, errors = validate(dict(members=votes, **PROOF))
        assert not errors
        return result

    work = batch('abcde')
    await recovery.recover(model(ask), **work)
    assert seen == [5, 4, 3]
    if last == 'same':
        assert work['groups'][0]['member_ids'] == ['a-1', 'b-1', 'c-1']
    else:
        assert not work['groups'] and not work['cases']


@pytest.mark.asyncio
async def test_size_limit_precedes_first_vote_and_never_extrapolates(monkeypatch):
    seen = []

    async def ask(prompt, payload, validate, stage):
        rows = payload['witnesses']
        seen.append(len(rows))
        votes = [dict(id=r['id'], vote='same', at=2) for r in rows]
        return validate(dict(members=votes, **PROOF))[0]

    work = batch('abcd')
    rows, _ = next(recovery.candidates(work['sources'], work['completed'], work['loader'], 'en', set()))
    size = witness.budget.weight(witness._payload({rows[k]['id']: rows[k] for k in 'ad'}, []))
    monkeypatch.setattr(witness, 'MAX_INPUT_CHARS', size)
    await recovery.recover(model(ask), **work)
    assert seen == [2] and set(work['cases']) == {'a-1', 'd-1'}


@pytest.mark.asyncio
async def test_citations_stay_bound_to_the_saved_observation_when_the_excerpt_is_widened():
    work = batch('ab')
    rows, _ = next(recovery.candidates(work['sources'], work['completed'], work['loader'], 'en', set()))
    stored = {v['id']: {**v, 'quote': 'reserve'} for v in rows.values()}

    async def ask(prompt, payload, validate, stage):
        votes = [dict(id=r['id'], vote='same', at=2) for r in payload['witnesses']]
        return validate(dict(members=votes, **PROOF))[0]

    proof = await witness.check(model(ask), 'check', {v['id']: v for v in rows.values()}, [], stored)
    assert [c['evidence'] for c in proof['citations']] == [witness.fingerprint(s) for s in stored.values()]
