"""A recurrent call can provide context for a claim, never a claim or an extra vote by itself."""

import json

from fastapi.testclient import TestClient

from test_discovery import ADVICE, DISCOVER, create, prepare, work
from test_improvement_groups_api import payloads
from test_improvement_tasks import finished
from test_quality import report, sample
from test_raw_discovery import answer, scope
from test_trajdebug import provider
from tracelens.quality import call_evidence
from tracelens.quality.observations import profile
from tracelens.workflows.discovery.fusion import validate
from tracelens.workflows.discovery.raw import window


def receipt(text='timeout'):
    return dict(role='tool', step=5, name='search', content=json.dumps({'error': 'TimeoutError: ' + text}))


def add(store, name, outcome='failed'):
    tid = sample(store, name, outcome=outcome)
    with store.connect() as db:
        db.execute("UPDATE traces SET data=json_insert(data,'$.messages[#]',json(?)) WHERE id=?",
                   (json.dumps(receipt(name + ' timed out')), tid))
    return tid


def test_manual_discovery_reuses_comparisons_without_making_event_tasks(work):
    app, store, calls, state = work
    state['extra_request_reply'] = answer
    ids = [add(store, name) for name in ('one', 'two')]
    with TestClient(app) as client:
        assert not report(client)['issues']
        assert client.post(DISCOVER + '/preview', json=scope()).json()['plan']['raw_pending'] == 2
        assert not calls
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed'
        agent, = job['snapshot']['agents']
        assert 'call_evidence' not in agent
        group, = job['results'][agent['key']]['groups']
        comparison, = group['call_evidence']
        assert comparison['version'] == dict(exposed=2, count=2, calls=2, failed=2, succeeded=0, unknown=0, recovered=0)
        assert {m['ref'] for m in comparison['members']} == set(group['member_ids'])
        assert all(m['step'] == 5 for m in comparison['members'])
        sent = list(payloads(calls))
        assert not any(tid in str(sent) for tid in ids) and 'event-' not in str(sent)
        raw, = [p for p in sent if 'traces' in p]
        assert all(t['peer_calls'][0]['steps'] == [5] for t in raw['traces'])
        check, = [c for p in sent for c in p.get('checks', [])]
        assert check['kind'] == 'behavior'
        assert all(m['observations'][0]['controls']['failed'] == 2 for m in check['members'])
        tracked, = report(client)['issues']
        assert tracked['count'] == 2
        preview = client.post(ADVICE + '/preview', json={'discovery_id': job['id']}).json()
        assert preview['included'] == 2
        before = len(calls)
        assert client.post(DISCOVER, json=prepare(client, DISCOVER, scope())).json()['reused']
        assert len(calls) == before
        add(store, 'normal', 'succeeded')
        plan = client.post(DISCOVER + '/preview', json=scope()).json()['plan']
        assert plan['raw_pending'] == 1 and plan['control_count'] == 2 and plan['model_count'] == 3
        assert len(calls) == before


def test_newly_shared_calls_reopen_only_matching_windows_and_cannot_create_an_issue(work):
    app, store, calls, state = work
    def no_findings(_, request):
        traces = json.loads(request)['traces']
        return {'traces': [dict(id=t['id'], findings=[], control=None) for t in traces]}
    state['extra_request_reply'] = no_findings
    with TestClient(app) as client:
        add(store, 'one')
        sample(store, 'unrelated')
        first = finished(client, create(client, DISCOVER, scope()))
        assert first['status'] == 'completed'
        assert 'peer_calls' not in str(list(payloads(calls)))
        add(store, 'two', 'succeeded')
        assert client.post(DISCOVER + '/preview', json=scope()).json()['plan']['raw_pending'] == 2
        job = finished(client, create(client, DISCOVER, scope()))
        assert job['status'] == 'completed'
        assert not report(client)['issues']
        assert not job['snapshot']['agents'][0]['samples']
        assert all(list(p) == ['traces'] for p in payloads(calls))
        assert client.post(DISCOVER + '/preview', json=scope()).json()['plan']['model_count'] == 0


def test_comparison_requires_exact_anchor_and_counts_distinct_traces():
    data = {'messages': [receipt(), receipt()]}
    rows = [dict(id=tid, outcome='unknown', _profile=profile(data)) for tid in ('a', 'b')]
    assert not call_evidence.collect(rows[:1])
    hints = call_evidence.collect(rows)
    assert hints['a'][0]['counts']['calls'] == 4
    raw = dict(id='R1', trace_id='a', source='raw', step=0)
    known = dict(id='E1', trace_id='a', source='confirmed', step=0, quote='TimeoutError')
    assert call_evidence.original_step(known, data) is None
    assert call_evidence.original_step(known, data, lambda: {'messages': [receipt('different')]}) is None
    assert call_evidence.original_step(known, data, lambda: data) == 0
    reordered = {'messages': [receipt('other'), receipt('unique')]}
    assert call_evidence.original_step({**known, 'quote': 'unique'}, reordered) == 1
    assert not call_evidence.context(hints, known)
    assert not call_evidence.context(hints, {**raw, 'step': 7})
    known['original_step'] = 0
    cases = {'E1': known, 'R1': raw}
    signals = call_evidence.project(hints, cases.values())
    comparison, = call_evidence.for_issue(['E1', 'R1'], signals, cases)
    assert len(comparison['members']) == 1
    assert comparison['version']['count'] == 2
    assert not call_evidence.for_issue([], signals, cases)
    focused = window(data, 'T1', hints=hints['a'] * 8)['peer_calls']
    assert len(focused) <= 4 and 'TimeoutError:' not in str(focused)


def test_repetition_cannot_remove_a_similar_finding_from_another_execution():
    keep = dict(id='C1', step=0, relation='independent', trigger='写入', behavior='未校验', intervention='门禁', reason='回执')
    duplicate = dict(id='C2', step=0, relation='repeat', repeat_of='C1', reason='相同')
    expected = {'C1': 0, 'C2': 0}
    payload = {'reviews': [keep, duplicate]}
    assert validate(payload, expected, {'C1': 0, 'C2': 1})[1] == ['duplicate_scope']
    assert validate(payload, expected, {'C1': 0, 'C2': 0})[1] == []
    duplicate.pop('repeat_of')
    assert validate(payload, expected, {'C1': 0, 'C2': 0})[1] == ['duplicate_scope']
