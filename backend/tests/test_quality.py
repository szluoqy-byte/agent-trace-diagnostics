"""Quality journey across explicit releases, actual workbench endpoints, and review safeguards."""
import json

import pytest
from fastapi.testclient import TestClient

from test_inspection_business import booking, proposal, complete
from test_inspection_engine import settings
from test_inspections import create, preview
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.diagnosis.attribution_check import check_attribution
from tracelens.diagnosis.inspection import inspect_trace
from tracelens.diagnosis.review_policy import job_review_status, review_reasons
from tracelens.main import create_app
from tracelens.quality.comparison import paired
from tracelens.quality.standards import agent_key
from tracelens.trajectories.models import AgentIdentity, Message
from tracelens.workflows.discovery.scope import collect_case


@pytest.fixture
def workspace(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    return TestClient(app), app.state.store


def sample(store, title='A', *, agent='ticket', outcome='unknown', case='order', analysis=''):
    identity = AgentIdentity(key=agent, name='同名助手', span_id='root', field='name') if agent else None
    trace = booking(outcome).model_copy(update={
        'title': title, 'task_id': title, 'agent_identity': identity,
        'messages': [*booking().messages, Message(step=4, role='assistant', content='session ' + title)],
        'annotation': {'case_id': case, 'private': 'GOLD_HIDDEN'},
        'outcome_deviation' if outcome == 'failed' else 'business_analysis': analysis,
    })
    return store.add_trace(trace)['id']


def report(client, **kwargs):
    response = client.post('/api/quality/report', json=kwargs)
    assert response.is_success, response.text
    assert 'GOLD_HIDDEN' not in response.text
    data = response.json()
    for scope in (data['current'], data['baseline']):
        if scope:
            assert 'standards' not in scope
            for record in scope['rows']:
                assert not set(record).intersection({'case_key', 'task_key', 'goal_key', 'standard_key'})
    return data


def set_version(client, ids, name='v1', old=''):
    res = client.patch('/api/trace-library/agent-version',
                       json={'expected': dict.fromkeys(ids, old), 'agent_version': name})
    assert res.status_code == 200, res.text
    return res.json()['agent_version']


def test_no_data_or_stale_sources(workspace):
    client, store = workspace
    empty = report(client)
    assert empty['current']['stats']['success_rate'] is None
    assert not empty['issues'] and not empty['current']['rows']
    for data in [{'source': 'task:no'}, {'source': 'selection'}, {'source': 'selection', 'trace_ids': ['not-found']}]:
        assert client.post('/api/quality/report', json=data).status_code == 409
    assert client.post('/api/quality/report', json={'trace_ids': ['a'] * 501}).status_code == 422
    sample(store, agent=None)
    assert report(client, agent='unknown')['standard'] is None
    assert client.put('/api/quality/standard', json={'agent': 'unknown', 'standard': '示例', 'revision': 0}).status_code == 409


def test_keep_labels_distinct_from_automatic_suggestions_and_skip_stale_records(workspace):
    client, store = workspace
    a = sample(store)
    b = sample(store, 'B', outcome='failed', analysis='业务方已说明')
    c = sample(store, 'C', outcome='succeeded', case='other')
    path = create(client, [a, b])
    draft = {**proposal('interrupted'), 'outcome': 'failed', 'adoptable': True, 'analysis': '出票中断', 'conflict': False}
    complete(store, draft)
    second = create(client, [a])
    complete(store, draft)
    doc = report(client)
    stats = doc['current']['stats']
    assert (stats['total'], stats['failed'], stats['succeeded'], stats['unknown'], stats['success_rate']) == (3, 1, 1, 1, 50)
    assert stats['suggestions'] == {'failed': 1}
    assert not doc['issues'] and not any(r['issues'] for r in doc['current']['rows'])
    assert stats['metrics']['tokens'] == {'count': 0, 'value': None}
    original = report(client, source='task:' + path.split('/')[-1])['current']
    # An incoming task selects the release. Its failures alone must not set the denominator.
    assert original['stats']['total'] == 3
    assert next(row for row in original['rows'] if row['id'] == a)['inspection_id'] == second.split('/')[-1]
    assert client.post(second + '/adopt', json={'trace_id': a}).is_success
    current = report(client, source='selection', trace_ids=[a, a])['current']
    assert current['stats']['failed'] == 2 and current['stats']['total'] == 3
    assert next(row for row in current['rows'] if row['id'] == a)['adopted']
    assert not report(client, source='task:' + path.split('/')[-1])['issues']
    assert not store.jobs() and c != a


def test_version_scope_is_live_and_matches_only_valid_distinct_releases(workspace):
    client, store = workspace
    a, b = sample(store, outcome='failed'), sample(store, 'B', outcome='succeeded')
    v1, v2 = set_version(client, [a]), set_version(client, [b], 'v2')
    doc = report(client, agent_version=v2, baseline=v1)
    assert doc['comparison'] == {'comparable': True, 'reasons': [], 'overlap': 0,
                                 'pairs': [{'current': b, 'baseline': a, 'basis': 'case_key'}]}
    assert doc['current']['stats']['success_rate'] == 100 and doc['baseline']['stats']['success_rate'] == 0
    set_version(client, [sample(store, 'C', agent='other')], v2)
    sample(store, 'D')
    for old in ('', 'missing', v2):
        assert not report(client, agent_version=v2, baseline=old)['comparison']['comparable']
    assert len(report(client)['agents']) == 2
    assert report(client, agent_version='')['current']['stats']['total'] == 1
    store.fill_trace_outcome(a, 'succeeded')
    assert report(client, agent_version=v1)['current']['rows'][0]['outcome'] == 'succeeded'
    store.delete_trace(b)
    assert not store.trace(b)
    assert client.post('/api/quality/batches', json={}).status_code == 404


def test_versions_need_unambiguous_cases_and_agent(workspace):
    client, store = workspace
    a = sample(store, 'A', case='first')
    b = sample(store, 'B', case='second')
    set_version(client, [a])
    set_version(client, [b], 'v2')
    mismatch = report(client, agent_version='v2', baseline='v1')['comparison']
    assert not mismatch['comparable'] and not mismatch['pairs']
    for name in ('v1', 'v2'):
        set_version(client, [sample(store, 'unknown-' + name, agent=None)], name)
    assert not report(client, agent='unknown', agent_version='v2', baseline='v1')['comparison']['comparable']


def test_pairing_refuses_many_to_one_or_conflicting_case_identity():
    first = dict(id='1', agent='shop', case_key='x', task_key='a', goal_key='g')
    second = {**first, 'id': '2'}
    assert not paired([first, {**first, 'id': '3'}], [second])
    assert not paired([first], [{**second, 'case_key': 'y'}])
    assert not paired([first], [{**second, 'agent': 'other'}])
    assert not paired([dict(first, case_key=None, goal_key=None)], [dict(second, case_key=None, goal_key=None)])
    assert paired([{**first, 'case_key': None}], [{**second, 'case_key': None, 'task_key': 'b'}])[0]['basis'] == 'goal_key'


def test_criteria_are_per_identity_frozen_on_create_and_ignored_on_assessed_rows(workspace):
    client, store = workspace
    ids = [sample(store), sample(store, 'B', agent='other'), sample(store, 'C', analysis='已有评估')]
    old = preview(client, ids)
    key = agent_key({'key': 'ticket'})
    body = {'agent': key, 'standard': '只需有实际出票回执。', 'revision': 0}
    assert client.put('/api/quality/standard', json=body).json()['revision'] == 1
    assert client.put('/api/quality/standard', json=body).status_code == 409
    assert client.post('/api/inspection-tasks', json={'trace_ids': ids, 'revision': old['revision'], 'name': '过期'}).status_code == 409
    new = preview(client, ids)
    assert [r.get('acceptance_standard') for r in new['items']] == [body['standard'], None, None]
    path = create(client, ids)
    assert client.put('/api/quality/standard', json={**body, 'revision': 1, 'standard': ''}).is_success
    assert store.claim_inspection()['acceptance_standard'] == body['standard']
    assert not store.claim_inspection()['acceptance_standard']
    assert not store.claim_inspection()
    assert client.get(path).json()['items'][0]['standard_revision'] == 1
    assert 'acceptance_standard' not in preview(client, ids)['items'][0]


async def test_only_business_model_receives_criteria_including_the_cross_check(tmp_path, provider):
    url, calls, state = provider
    state['extra_reply'] = lambda system: proposal() if 'Inspection-business' in system else {'checks': []}
    criteria = '验收时核对同行者的出票数量。'
    await inspect_trace(booking(), settings(tmp_path, url, 'zh'), acceptance_standard=criteria)
    payloads = [json.loads(call['request']['messages'][-1]['content']) for call in calls]
    assert 'acceptance_standard' not in payloads[0]
    for payload, call in zip(payloads, calls):
        is_business = 'Inspection-business' in call['request']['messages'][0]['content']
        assert payload.get('acceptance_standard') == (criteria if is_business else None)
    assert 'audit' in payloads[-1]


def test_attribution_warnings_human_override_and_downstream_evidence(workspace):
    client, store = workspace
    trace_id = sample(store, outcome='failed')
    trace = booking('failed').model_copy(update={'messages': [
        Message(step=0, role='user', content='比较可用路线。'),
        Message(step=1, role='assistant', content='委托工具获取候选路线'),
        Message(step=2, role='tool', name='search', content='error: network timeout'),
    ]})
    evidence = {'step': 1, 'quote': '委托工具', 'original_matched': True}
    result = {'schema_version': 2, 'comparison': {'state': 'aligned', 'primary': 'agentdebugx'},
              'attribution': {'critical_step': 1, 'category': '规划', 'summary': '委托失败'},
              'synthesis': {'status': 'completed', 'critical_step': 1, 'summary': '委托失败'},
              'evidence': [evidence], 'input_snapshot': {'messages': [m.model_dump() for m in trace.messages]}}
    check = result['attribution_check'] = check_attribution(trace, result)
    assert check['needs_review'] and check['notes'][0]['steps'] == [1, 2] and check['layer'] == '外部依赖'
    assert job_review_status({'status': 'completed', 'result': result}, []) is None
    data = store.trace(trace_id)['data']
    state, case = collect_case(data, result, {})
    assert state == 'included' and case['source'] == 'ai_unsettled'
    job = store.enqueue(trace_id, 'live')
    store.update(job['id'], status='completed', result=result)
    doc = report(client)
    assert not doc['issues'] and doc['current']['rows'][0]['notes']
    assert doc['current']['rows'][0]['eligible']
    human = {**result['attribution'], 'decision': 'confirmed'}
    store.add_review(job['id'], human)
    reviewed = report(client)
    row = reviewed['current']['rows'][0]
    assert not row['notes'] and row['eligible']
    assert not reviewed['issues'] and row['category'] == '规划'
    args = {'agent': 'all', 'signal': 'attribution', 'label': '规划', 'follow': True}
    assert client.put('/api/quality/follow', json=args).status_code == 409
    store.add_review(job['id'], {'decision': 'rejected'})
    assert not report(client)['current']['rows'][0]['eligible']


def test_recovery_and_missing_support_block_waiver_but_pasted_error_text_does_not():
    result = {'attribution': {'critical_step': 0}, 'comparison': {'state': 'same_step', 'primary': 'agentdebugx'}}
    trace = booking().model_copy(update={'messages': [
        Message(step=0, role='tool', name='search', content='failed: timeout'),
        Message(step=1, role='tool', name='search', content='success'),
    ]})
    notes = check_attribution(trace, result)['notes']
    assert {n['code'] for n in notes} == {'incomplete_evidence', 'possible_recovery'}
    trace = trace.model_copy(update={'messages': [
        Message(step=0, role='assistant', content='委托查找'),
        Message(step=1, role='user', content='error: timeout'),
    ]})
    assert not check_attribution(trace, {'attribution': {'critical_step': 0}})['needs_review']


@pytest.mark.parametrize('state,status,step,detail', [
    ('different', 'completed', 5, 'CHIEF-S #5'),
    ('unresolved', 'completed', None, 'CHIEF-S 未定位'),
    ('incomplete', 'failed', None, 'CHIEF-S 未完成'),
])
def test_review_reason_explains_saved_comparisons_without_rewriting_them(state, status, step, detail):
    raw = {'attribution': {'critical_step': 0}, 'comparison': {'state': state, 'primary': 'agentdebugx'},
           'engine_runs': {'agentdebugx': {'status': 'completed'},
                           'chief': {'status': status, 'report': {'attribution': {'critical_step': step}}}}}
    reason, = review_reasons(raw)
    assert reason['code'] == state
    assert 'AgentDebugX-S #0' in reason['message'] and detail in reason['message']
    assert reason['steps'] == ([0, 5] if step else [0])
    assert 'attribution_check' not in raw
    assert review_reasons({'attribution': raw['attribution']})[0]['code'] == 'missing_root'
    assert review_reasons({**raw, 'comparison': {'state': 'aligned'}}) == []


def test_edited_adoption_wins_over_conflict_and_deferred_is_a_distinct_choice(workspace):
    client, store = workspace
    t = sample(store, outcome='succeeded')
    path = create(client, [t])
    complete(store, {**proposal('interrupted'), 'outcome': 'failed', 'adoptable': False,
                     'analysis': '出票中断', 'conflict': True})
    before = report(client)
    assert not before['issues'] and before['current']['rows'][0]['conflict']
    assert client.post(path + '/reviews', json={'trace_id': t, 'decision': 'deferred'}).is_success
    assert report(client)['current']['rows'][0]['inspection_decision'] == 'deferred'
    assert client.post(path + '/reviews', json={'trace_id': t, 'decision': 'reset'}).is_success
    assert client.post(path + '/adopt', json={'trace_id': t, 'analysis': '核对两张票均已收到。',
                                               'outcome': 'succeeded'}).is_success
    doc = report(client)
    row = doc['current']['rows'][0]
    assert row['adopted'] and row['inspection_decision'] == 'modified'
    assert row['analysis'] == '核对两张票均已收到。' and row['outcome'] == 'succeeded'
    assert not row['conflict'] and not doc['issues']
    assert doc['current']['stats']['success_rate'] == 100
    assert preview(client, [t])['skipped'] == 1


def test_comparison_accounts_for_coverage_criteria_and_original_source_deletion(workspace):
    client, store = workspace
    a, b, c, unknown = [sample(store, name) for name in ('A', 'B', 'C', 'D')]
    key = agent_key({'key': 'ticket'})
    draft = {**proposal('interrupted'), 'outcome': 'failed', 'adoptable': True,
             'analysis': '出票中断', 'conflict': False}
    path = create(client, [a])
    complete(store, draft)
    version = set_version(client, [a])
    waiting = set_version(client, [unknown], 'waiting')
    result = report(client, agent_version=waiting, baseline=version)
    assert not result['issues']
    assert result['current']['stats']['covered'] == 0 and result['baseline']['stats']['covered'] == 1
    # A different standard, or a release mixing two standards, is never a valid comparison.
    assert client.get('/api/quality/standard', params={'agent': key}).json()['revision'] == 0
    for version_id, trace in enumerate((b, c)):
        rule = f'要求收到 {version_id+1} 张票。'
        saved = client.put('/api/quality/standard', json={'agent': key, 'standard': rule, 'revision': version_id})
        assert saved.is_success
        assert client.get('/api/quality/standard', params={'agent': key}).json()['standard'] == rule
        create(client, [trace])
        complete(store, draft)
    v2, v3 = set_version(client, [b], 'v2'), set_version(client, [c], 'v3')
    for source, baseline in ((v2, version), (v2, v3)):
        comparison = report(client, agent_version=source, baseline=baseline)['comparison']
        assert not comparison['comparable'] and not comparison['pairs']
        assert any('验收标准' in reason for reason in comparison['reasons'])
    set_version(client, [b], 'v1', 'v2')
    mixed = report(client, agent_version='v1', baseline='v3')
    assert not mixed['comparison']['comparable'] and '混用' in mixed['comparison']['reasons'][0]
    assert mixed['current']['stats']['covered'] == 2
    assert client.delete('/api/tasks/' + path.split('/')[-1]).is_success
    updated = report(client, agent_version=version)
    assert next(r for r in updated['current']['rows'] if r['id'] == a)['inspection_id'] is None
    assert not updated['issues'] and updated['current']['stats']['covered'] == 1


def test_observed_telemetry_excludes_partial_usage_and_incomplete_process_scores():
    from pathlib import Path

    from tracelens.quality.projection import performance
    from tracelens.trajectories.ingest import parse_upload

    obj = json.loads((Path(__file__).parents[2] / 'examples/otel-genai.json').read_text())
    spans = obj['resourceSpans'][0]['scopeSpans'][0]['spans']
    calls = [span for span in spans if span['name'] == 'chat']
    calls[0]['attributes'].append({'key': 'gen_ai.usage.total_tokens', 'value': {'intValue': '100'}})
    report_data = {'usage': {'prompt_tokens': 1000000}, 'process_quality': {
        'efficiency': {'status': 'completed', 'score': .875}, 'recovery': {'status': 'insufficient', 'score': 1},
    }}

    def measurements():
        trace = parse_upload(json.dumps(obj).encode(), 'source.json')[0]
        return performance(trace.model_dump(), report_data)

    partial = measurements()
    assert partial['tools'] == 1 and partial['efficiency'] == 87.5
    assert 'recovery' not in partial and 'tokens' not in partial
    calls[1]['attributes'].extend([
        {'key': 'gen_ai.usage.input_tokens', 'value': {'intValue': '18'}},
        {'key': 'gen_ai.usage.output_tokens', 'value': {'intValue': '12'}},
    ])
    assert measurements()['tokens'] == 130


def test_aligned_nested_call_flags_later_span_abort_without_inventing_a_new_cause():
    trace = booking('failed').model_copy(update={'messages': [
        Message(step=0, role='user', content='提交审核。'),
        Message(step=1, role='assistant', content='[Span]\n[Output]\n{"function":"submit"}'),
        Message(step=2, role='assistant', content='[Span]\n[Input]\nerror example\n[Output]\nDone'),
        Message(step=3, role='assistant', content='[Span]\n[Finish reason]\naborted'),
    ]})
    report_data = {'attribution': {'critical_step': 1}, 'comparison': {'state': 'aligned', 'primary': 'chief',
                   'engines': ['chief']}, 'synthesis': {'status': 'completed'}}
    check = check_attribution(trace, report_data)
    assert check['notes'][0]['steps'] == [1, 3]
    assert report_data['attribution']['critical_step'] == 1 and 'attribution_check' not in report_data
    assert job_review_status({'status': 'completed', 'result': report_data}, []) == 'waived'
    with_check = {**report_data, 'attribution_check': check}
    assert job_review_status({'status': 'completed', 'result': with_check}, []) is None
    assert job_review_status({'status': 'completed', 'result': with_check},
                             [{'data': {'decision': 'confirmed'}}]) == 'confirmed'
