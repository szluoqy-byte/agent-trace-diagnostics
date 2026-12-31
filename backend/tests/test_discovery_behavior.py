"""Evidence boundaries for raw discovery and rechecking supported members."""
from types import SimpleNamespace

import pytest

from tracelens.workflows.discovery import raw, segments
from tracelens.workflows.discovery.subsets import verify_subsets
from tracelens.workflows.discovery.verification import validate_checks, verify


def messages(*rows):
    return {'messages': [dict(role=role, content=content, name=name, step=index)
                         for index, (role, name, content) in enumerate(rows)]}


def test_repeat_hints_are_local_bounded_and_never_become_findings():
    data = messages(('user', '', 'inspect the queue'),
                    ('assistant', 'fetch', '{"status":"error"}'),
                    *(('tool', 'fetch', f'{{"status":"failed","item":{i}}}') for i in range(7)),
                    ('tool', 'store', '{"status":"failed"}'), ('tool', 'fetch', 'done'))
    view = raw.window(data, 'T1')
    assert view['repeat_steps'] == [[2, 3, 4, 8]]
    answer = raw.Extraction(id='T1', findings=[])
    assert not raw._materialize({}, data, view, answer)['samples']
    for child in segments.narrow(view):
        visible = {step['step'] for step in child['steps']}
        assert all(len(group) >= 2 and set(group) <= visible for group in child['repeat_steps'])


def test_missing_tool_name_does_not_link_disparate_errors():
    data = messages(('tool', '', 'Fetch failed'), ('tool', '', 'Save failed'),
                    ('tool', 'upload', 'done'), ('tool', 'upload', 'done'))
    assert 'repeat_steps' not in raw.window(data, 'T1')


def test_context_nominations_only_select_visible_text_in_the_same_turn():
    data = messages(('user', '', 'read original'), ('assistant', '', 'candidate lookup'),
                    ('tool', 'scan', 'one candidate'), ('assistant', '', 'try a different key'),
                    ('tool', 'scan', 'another candidate'), ('assistant', '', 'continue'),
                    ('tool', 'scan', 'success'), ('assistant', '', 'use the second result'),
                    ('assistant', '', 'finished'), ('user', '', 'new unrelated request'),
                    ('tool', 'scan', 'future result'))
    view = raw.window(data, 'T1')
    item = raw.Finding(step=1, quote='candidate', category='lookup', summary='proposal', context_steps=[7, 9, 90])
    context = raw.surroundings(view, item)
    assert {'step': 7, 'role': 'assistant', 'text': 'use the second result'} in context
    assert len(context) <= 6 and all(row['step'] < 9 for row in context)
    assert any(row['step'] == 2 for row in context)
    cut = raw.window(data, 'T1', indices=[0, 1, 2, 3])
    assert all(row['step'] <= 3 for row in raw.surroundings(cut, item))


def verdict(payload, overrides):
    rows = []
    for check in payload['checks']:
        members = [dict(id=m['id'], step=m['step'], role='cause') | overrides.get(m['id'], {})
                   for m in check['members']]
        rows.append(dict(id=check['id'], members=members, trigger='confirmed read failure',
                         behavior='repeated invalid request', intervention='stop unchanged retries',
                         reason='failed twice without changing the request'))
    return {'checks': rows}


@pytest.mark.parametrize(('action', 'at', 'role'), [
    ('probe', None, 'related'), ('fixed', None, 'recovered'), ('unclear', None, 'unknown'),
    ('use', 90, 'unknown'), ('fault', None, 'unknown'), ('use', 4, 'cause'), ('fault', 2, 'cause'),
    ('use', 3, 'cause'),
])
def test_action_witness_can_veto_but_never_promote_another_vote(action, at, role):
    members = [dict(id='A', step=2, source='raw', support_quote='receipt', support_step=3,
                    context=[dict(step=4, role='assistant', text='applied result')]),
               dict(id='B', step=90, source='raw')]
    payload = {'checks': [dict(id='C1', members=members, kind='behavior')]}
    response = verdict(payload, {'A': dict(action=action, at=at), 'B': dict(role='related', action='use', at=90)})
    result, errors = validate_checks(response, payload)
    assert not errors
    assert result['C1']['members'] == [dict(id='A', step=2, role=role), dict(id='B', step=90, role='related')]


@pytest.mark.asyncio
async def test_uncertain_member_can_leave_a_fully_reverified_subset():
    cases = {key: dict(id=key, trace_id=key, step=1, quote='failed', summary='repeated invalid request',
                       source='raw', source_digest='raw', quote_kind='matched') for key in 'ABC'}

    class Model:
        settings = SimpleNamespace(max_tokens=4096)
        language = 'en'
        calls = 0

        async def ask(self, prompt, payload, validate, stage):
            self.calls += 1
            assert stage == 'verification'
            check, = payload['checks']
            if self.calls == 2:
                assert not check.get('label') and not check.get('basis')
                assert [m['id'] for m in check['members']] == ['A', 'C']
            result, errors = validate(verdict(payload, {'B': dict(action='unclear', at=None)}))
            assert not errors
            return result

    model = Model()
    groups = [dict(id='G1', label='unsupported suggestion', issue_key='prior', priority='high',
                   member_ids=list(cases), representative_ids=[])]
    missing, tested = [], {}
    _, objections = await verify(model, cases, groups, missing, [], {})
    assert not groups and not objections[0]['conflict'] and objections[0]['roles']['B'] == 'unknown'
    await verify_subsets(model, cases, groups, missing, objections, tested, [], [])
    assert model.calls == 2 and missing == ['B']
    assert len(groups) == 1 and groups[0]['member_ids'] == ['A', 'C']
    assert groups[0]['issue_key'] != 'prior' and groups[0]['label'] == 'repeated invalid request'
    assert set(tested) == {'A', 'C'}
    await verify_subsets(model, cases, groups, missing, objections, tested, [], [])
    assert model.calls == 2


@pytest.mark.asyncio
async def test_incomplete_proof_repairs_only_its_check_with_all_original_members():
    cases = {key: dict(id=key, trace_id=key, step=2, quote='receipt', summary='repeated invalid request',
                       source='raw', source_digest='raw', quote_kind='matched') for key in 'ABCD'}

    class Model:
        settings = SimpleNamespace(max_tokens=4096)
        language = 'zh'
        calls = []

        async def ask(self, prompt, payload, validate, stage):
            self.calls.append(payload)
            reply = verdict(payload, {})
            if len(self.calls) == 1:
                assert len(payload['checks']) == 2
                reply['checks'][0].update({k: payload['checks'][0][k] for k in ('label', 'basis', 'controls')})
                reply['checks'][1].pop('intervention')
            else:
                assert payload['checks'] == [self.calls[0]['checks'][1]]
            results, errors = validate(reply)
            assert not errors
            return results

    model = Model()
    groups = [dict(id=f'G{i}', issue_key=str(i), label='verify my evidence', basis='candidate', priority='medium',
                   member_ids=list(ids), representative_ids=[]) for i, ids in enumerate(('AB', 'CD'), 1)]
    unassigned = []
    _, objections = await verify(model, cases, groups, unassigned, [], {})
    assert not objections and not unassigned and len(model.calls) == 2
    assert all(g['verification']['checked'] == 2 for g in groups)


def test_duplicate_check_ids_cannot_bypass_partition_validation():
    from tracelens.workflows.discovery.verification import _validated_window
    payload = {'checks': [{'id': k, 'members': [dict(id=k, step=1)]} for k in ['C1', 'C2']]}
    reply = verdict(payload, {})
    reply['checks'][1] = reply['checks'][0]
    assert _validated_window(reply, payload) == ({}, ['evidence'])


def test_earlier_constraint_must_be_a_visible_literal_and_never_supplies_the_action():
    from tracelens.workflows.discovery.incremental import fingerprint
    from tracelens.workflows.discovery.verification import _member
    data = messages(('user', '', 'Use inventory bin CX-427B for this order'),
                    ('assistant', '', 'Which units?'), ('user', '', 'metric'),
                    ('assistant', '', 'send to bin CX-111Z'),
                    ('user', '', 'Next order uses bin CX-558Y'))
    view = raw.window(data, 'T1')
    result = raw.Extraction(id='T1', findings=[dict(step=3, quote='send', category='target',
                                                    summary='Used CX-111Z instead of CX-427B')])
    src = dict(ref='R1', trace_id='a', digest='frozen', title='example')
    item, = raw._materialize(src, data, view, result)['samples']
    assert item['prior_request'] == {'step': 0, 'text': data['messages'][0]['content']}
    member = _member(item)
    assert [v['step'] for v in member['context']] == [2]
    assert member['prior_request'] == item['prior_request']
    assert 'summary' not in member
    payload = {'checks': [dict(id='C1', kind='behavior', members=[member])]}
    reply = verdict(payload, {item['id']: dict(action='use', at=0)})
    assert validate_checks(reply, payload)[0]['C1']['members'][0]['role'] == 'unknown'
    assert fingerprint(item) == fingerprint({**item, 'prior_request': dict(reversed(item['prior_request'].items()))})
    assert fingerprint(item) != fingerprint({**item, 'prior_request': None})
    for token in ('CX-427', 'CX-558Y', 'invented-200', 'this order'):
        assert raw.prior_request(view, {**item, 'summary': token}) is None
    view['steps'][0]['excerpt'] = True
    assert raw.prior_request(view, item) is None


def test_echoed_proposal_cannot_replace_proof_or_override_the_verdict():
    payload = {'checks': [dict(id='C1', kind='behavior', members=[dict(id='A', step=2)])]}
    reply = verdict(payload, {})
    row = reply['checks'][0]
    row.update(label='invented', basis='invented', controls=['invented'])
    clean, issues = validate_checks(reply, payload)
    assert not issues and not {'label', 'basis', 'controls'}.intersection(clean['C1'])
    row.pop('behavior')
    assert validate_checks(reply, payload) == ({}, ['verification'])


@pytest.mark.asyncio
async def test_malformed_multi_check_gets_one_bounded_split_without_fragmenting_members():
    from tracelens.model_runtime.errors import ModelError
    from tracelens.workflows.discovery.verification import _check_window

    class Model:
        calls = []

        async def ask(self, prompt, payload, validate, stage):
            self.calls.append(payload)
            if len(self.calls) == 1:
                raise ModelError('bad structure', issues=['format'])
            return validate(verdict(payload, {}))[0]

    payload = {'checks': [dict(id=k, kind='behavior', members=[dict(id=k + v, step=1) for v in 'AB'])
                          for k in ('C1', 'C2', 'C3')]}
    model = Model()
    checked = await _check_window(model, 'prompt', payload)
    assert set(checked) == {'C1', 'C2', 'C3'}
    assert len(model.calls) == 3
    assert model.calls[1]['checks'] + model.calls[2]['checks'] == payload['checks']


@pytest.mark.asyncio
async def test_transport_errors_do_not_fan_out():
    from tracelens.model_runtime.errors import ModelError
    from tracelens.workflows.discovery.verification import _check_window

    class Model:
        calls = 0

        async def ask(self, prompt, payload, validate, stage):
            self.calls += 1
            raise ModelError('transport')

    model = Model()
    with pytest.raises(ModelError):
        await _check_window(model, 'prompt', {'checks': [
            dict(id=str(i), members=[dict(id=f'item-{i}', step=i)]) for i in range(4)
        ]})
    assert model.calls == 1


@pytest.mark.asyncio
async def test_one_window_prioritizes_larger_complete_subsets_and_skips_partial_fits():
    class Judge:
        language = 'zh'
        settings = SimpleNamespace(max_tokens=4096)
        size = 0

        async def ask(self, prompt, payload, validate, stage):
            self.size += sum(len(row['members']) for row in payload['checks'])
            return validate(verdict(payload, {}))[0]

    cases, objections = {}, []
    for n, size in enumerate((2, 4, 7, 5)):
        refs = [f'{n}-{i}' for i in range(size + 1)]
        cases.update({i: dict(id=i, trace_id=i, source='raw', source_digest='unchanged',
                              quote='failed', step=5, summary='retry') for i in refs})
        roles = dict.fromkeys(refs, 'cause')
        roles[refs[-1]] = 'unknown'
        objections.append(dict(ids=refs, roles=roles, conflict=False))
    judge, groups, unassigned = Judge(), [], list(cases)
    await verify_subsets(judge, cases, groups, unassigned, objections, {}, [], [])
    assert judge.size == 14
    assert sorted(len(row['member_ids']) for row in groups) == [2, 5, 7]
    assert set(objections[1]['ids']) <= set(unassigned)
    assert all(o['ids'][-1] in unassigned for o in objections)
