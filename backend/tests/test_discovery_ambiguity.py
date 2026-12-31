"""Evidence checks for new, independently verified raw observations."""

from types import SimpleNamespace

import pytest

from tracelens.model_runtime.errors import ModelError
from tracelens.workflows.discovery import ambiguity, subsets


def case(ref, trace='run', step=4, **kwargs):
    values = dict(id=ref, trace_id=trace, source='raw', step=step, quote='called again', category='retry',
                  context=[dict(step=1, role='user', text='request'), dict(step=3, role='tool', text='denied')])
    return values | kwargs


def group(*refs):
    key = 'verification' if len(refs) > 1 else 'individual_check'
    return {'id': refs[0], 'issue_key': 'key-' + refs[0], 'member_ids': list(refs),
            key: {'behavior': 'repeat attempt', 'intervention': 'check authorization'}}


def model(ask):
    return SimpleNamespace(language='en', settings=SimpleNamespace(max_tokens=4096), ask=ask,
                           discovery_state={})


def test_cap_windows_are_dense_independent_and_never_cut_a_subset():
    pairs = [(list(pair), 3) for pair in ('ab', 'cd', 'ef', 'gh', 'ij', 'kl', 'mn')]
    available = set('abcdefghijklmn')
    assert list(subsets._batches(pairs[:4], available.copy(), 6)) == [[list(x) for x in ('ab', 'cd', 'ef')]]
    assert list(subsets._batches(pairs, available.copy(), 6)) == [
        [list(x) for x in ('ab', 'cd', 'ef')], [list(x) for x in ('gh', 'ij', 'kl')]]
    assert len(list(subsets._batches(pairs[:4] + [(list('ij'), 5), (list('ah'), 3)], available, 6))) == 1


def test_retry_requires_earlier_failure_and_no_dense_series():
    assert ambiguity._ambiguous(case('a'), '')
    assert not ambiguity._ambiguous(case('a', step=2), '')
    failures = [dict(step=i, role='tool', text='operation failed') for i in range(3)]
    assert not ambiguity._ambiguous(case('a', context=failures), '')
    assert not ambiguity._ambiguous(case('a', category='misinterpreted status'), '')


def test_no_cross_execution_dedup_or_changes_to_existing_and_mixed_members():
    cases = {k: case(k, category='ordering') for k in 'abcdef'}
    cases['b']['trace_id'] = 'other'
    cases['c']['step'] = 17
    cases['d'] = case('d')
    cases['e']['source'] = 'human'
    cases['f'] = case('f')
    groups = [group('a'), group('b'), group('c'), group('d'), group('e', 'f')]
    assert not ambiguity._candidates(groups, cases, {'groups': [group('d')]}, 14)


@pytest.mark.asyncio
async def test_duplicate_needs_same_execution_and_an_actual_surviving_peer():
    cases = {k: case(k) for k in 'abc'}
    groups = [group(k) for k in cases]

    async def ask(prompt, payload, validate, stage):
        assert stage == 'verification'
        rows = [dict(id='a', decision='normal', at=3, reason='permitted recovery'),
                dict(id='b', decision='duplicate', peer='a', at=4, reason='same evidence'),
                dict(id='c', decision='duplicate', peer='b', at=4, reason='same decision')]
        value, errors = validate(dict(reviews=rows))
        assert not errors
        return value

    unassigned, objections = [], []
    removed = await ambiguity.challenge(model(ask), cases, groups, unassigned, objections, {})
    assert removed == {'a', 'c'} and unassigned == ['a', 'c']
    assert groups == [group('b')] and len(objections) == 2


@pytest.mark.asyncio
async def test_optional_failure_keeps_existing_proof_and_members():
    async def fail(*args):
        raise ModelError('provider unavailable')

    groups = [group('a', 'b')]
    assert not await ambiguity.challenge(model(fail), {k: case(k, k) for k in 'ab'}, groups, [], [], {})
    assert groups == [group('a', 'b')]


@pytest.mark.asyncio
async def test_veto_cannot_reenter_through_overlapping_positive_votes():
    cases = {k: case(k, k) for k in 'abc'}
    groups, unassigned = [group('a', 'b')], ['c']
    objections = [dict(ids=['a', 'c', 'b'], roles={'a': 'cause', 'c': 'cause', 'b': 'related'})]

    async def ask(prompt, payload, validate, stage):
        assert 'candidates' in payload
        return validate(dict(reviews=[dict(id='a', decision='normal', at=4, reason='recovered'),
                                      dict(id='b', decision='keep')]))[0]

    reviewer = model(ask)
    excluded = await ambiguity.challenge(reviewer, cases, groups, unassigned, objections, {})
    await subsets.verify_subsets(reviewer, cases, groups, unassigned, objections, {}, [], [], excluded=excluded)
    assert not groups and set(unassigned) == set('abc')
    assert objections[-1]['roles'] == {'a': 'related', 'b': 'cause'}


def test_incomplete_or_unrelated_rejections_are_invalid():
    candidates = ambiguity._candidates([group('a')], {'a': case('a')}, {}, 1)
    for rows in ([], [dict(id='a', decision='normal', at=1)], [dict(id='a', decision='normal', at=17, reason='x')],
                 [dict(id='a', decision='duplicate', peer='b', at=4, reason='x')],
                 [dict(id='a', decision='keep')] * 2):
        assert ambiguity._validate(dict(reviews=rows), candidates) == ({}, ['evidence'])


def test_contradiction_must_cite_the_actual_candidate_counterevidence():
    a = case('a', category='wrong delivery', context=[dict(step=5, role='tool', text='No valid action parsed')])
    b = case('b', trace='another', quote='The update should work now', category='unsupported claim')
    assert ambiguity._claim_step(b) == 4
    candidates = ambiguity._candidates([group('a')], {'a': a}, {}, 1)
    item = dict(id='a', decision='contradicted', at=4, reason='draft did not execute')
    assert ambiguity._validate(dict(reviews=[item]), candidates)[1]
    item['at'] = 5
    assert not ambiguity._validate(dict(reviews=[item]), candidates)[1]


@pytest.mark.asyncio
async def test_groups_and_singletons_have_separate_checks_with_one_shared_limit():
    cases = {k: case(k, k) for k in 'abcd'}
    groups = [group('a', 'b'), group('c'), group('d')]
    calls = []

    async def ask(prompt, payload, validate, stage):
        entries = payload['candidates']
        calls.append([v['id'] for v in entries])
        return validate(dict(reviews=[dict(id=v['id'], decision='keep') for v in entries]))[0]

    reviewer = model(ask)
    reviewer.settings.max_tokens = 555
    await ambiguity.challenge(reviewer, cases, groups, [], [], {})
    assert calls == [['a', 'b'], ['c']]
    await ambiguity.challenge(reviewer, cases, groups, [], [], {})
    assert len(calls) == 2
