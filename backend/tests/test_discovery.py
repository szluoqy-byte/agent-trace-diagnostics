"""Diagnosis → published problems → scoped advice and longitudinal tracking."""

import json

import pytest
from fastapi.testclient import TestClient

from test_improvement_groups_api import reply, payloads
from test_improvement_tasks import diagnosed, finished
from test_quality import report, set_version, sample
from test_task_improvements import otel_trace
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.main import create_app
from tracelens.quality.standards import agent_key
from tracelens.workflows.discovery.scope import collect_case

DISCOVER = '/api/discovery-tasks'
ADVICE = '/api/improvement-tasks'


def discovery_reply(payload):
    if 'checks' in payload:
        return {'checks': [{'id': check['id'], 'reason': '每条引文均有对应的错误行为',
                            'trigger': '查询', 'behavior': '读取不完整', 'intervention': '响应解析',
                            'members': [{'id': m['id'], 'step': m['step'], 'role': 'cause'} for m in check['members']]}
                           for check in payload['checks']]}
    result = reply(payload)
    for group in result.get('groups', []):
        group['basis'] = '多笔查询均只读取首行，退款明细映射需保留全部条目。'
    return result


@pytest.fixture
def work(tmp_path, provider):
    url, calls, state = provider
    state['extra_request_reply'] = lambda _, raw: discovery_reply(json.loads(raw))
    app = create_app(Settings(data_dir=tmp_path, base_url=url, model='analysis', max_retries=0))
    return app, app.state.store, calls, state


def release(version='', **kwargs):
    return {'agent': agent_key({'key': otel_trace().agent_identity.key}), 'agent_version': version, **kwargs}


def prepare(client, path, scope, **extra):
    response = client.post(path + '/preview', json=scope)
    assert response.is_success, response.text
    return {**scope, 'revision': response.json()['revision'], 'name': '退款场景',
            'model_connection_id': 'environment', **extra}


def create(client, path, scope, **extra):
    response = client.post(path, json=prepare(client, path, scope, **extra))
    assert response.is_success, response.text
    return path + '/' + response.json()['id']


@pytest.mark.parametrize('compressed', [True, False])
def test_pending_review_does_not_block_discovery_or_tracking(work, compressed):
    app, store, calls, _ = work
    client = TestClient(app)
    trace = otel_trace()
    tid, job, source = diagnosed(client, store, trace, '未校验状态')
    raw = store.job(job)['result']
    original = raw.pop('evidence')
    raw.update({
        'algorithm': 'TrajDebug',
        'comparison': {'state': 'same_step', 'primary': 'trajdebug', 'engines': ['trajdebug', 'chief']},
        'engine_runs': {'trajdebug': {'status': 'completed'}, 'chief': {'status': 'completed', 'report': {
            'attribution': raw['attribution'], 'evidence': original}}},
        'attribution_check': {'version': 1, 'needs_review': True, 'layer': '工具执行', 'notes': [
            {'code': 'incomplete_evidence', 'message': '原文引用有缺口', 'steps': [0]}]},
        'synthesis': {'status': 'completed', 'critical_step': 0, 'summary': '未校验状态'},
    })
    if compressed:
        raw['instances'] = [{'lifecycle_evidence': [
            {'step': 0, 'source_kind': 'compressed', 'original_matched': False, 'quote': '压缩文本'}]}]
    store.update(job, status='completed', result=raw)
    row, = store.run_rows(source['source_run_id'])
    assert row['review_status'] is None and '原文' in row['review_reason']
    detail = client.get('/api/jobs/' + job).json()
    reasons = detail['review_reasons']
    assert detail['review_status'] is None and reasons[0]['steps'] == [0]
    assert 'TrajDebug-S' in reasons[0]['message']
    assert ('压缩文本' if compressed else '没有提供') in reasons[0]['message']
    assert 'review_reasons' not in detail['result'] and 'review_reasons' not in store.job(job)['result']
    assert client.post(DISCOVER + '/preview', json=source).status_code == 422
    preview = client.post(DISCOVER + '/preview', json=release()).json()
    assert preview['included'] == 1 and preview['exclusions'] == {}
    record, = preview['records']
    assert record['source'] == 'ai_unsettled' and record['review_reasons'] == reasons
    row, = report(client)['current']['rows']
    assert row['eligible'] and row['notes'] == reasons
    assert not calls
    path = create(client, DISCOVER, release())
    with TestClient(app) as client:
        result = finished(client, path)
        assert result['status'] == 'completed'
        case, = payloads(calls)[0]['cases']
        assert case['quote'] == original[0]['quote'] and 'review_reasons' not in case
        assert report(client)['current']['rows'][0]['issues']
    assert store.reviews(job) == []


def test_review_warning_does_not_grant_admission_without_original_step_evidence():
    data = {'outcome': 'failed', 'messages': [{'content': '原文'}, {'content': '其他步骤'}],
            'agent_identity': {'name': 'test'}}
    raw = {'schema_version': 2, 'attribution': {'critical_step': 0, 'summary': '失败'},
           'attribution_check': {'needs_review': True}}
    for ref in ({'step': 0, 'quote': '压缩文本', 'original_matched': False},
                {'step': 0, 'quote': '其他步骤', 'original_matched': True},
                {'step': 1, 'quote': '原文', 'original_matched': True}):
        assert collect_case(data, {**raw, 'evidence': [ref]}, {})[0] == 'missing_evidence'
    assert collect_case(data, {**raw, 'attribution': {'critical_step': None}}, {})[0] == 'missing_step'
    raw['synthesis'] = {'status': 'completed', 'evidence': [{'step': 0, 'quote': '原文', 'original_matched': True}]}
    assert collect_case(data, raw, {})[0] == 'included'
    assert collect_case(data, raw, {'decision': 'rejected'})[0] == 'rejected'
    assert collect_case({**data, 'agent_identity': None}, raw, {})[0] == 'unknown_agent'


def test_one_identity_for_diagnosis_discovery_advice_and_tracking(work):
    app, store, calls, _ = work
    client = TestClient(app)
    ids = [diagnosed(client, store, otel_trace(f'{n:032x}'), f'{name} #{n}')[0]
           for n, name in enumerate(['超时未恢复', '超时未恢复', '未校验状态', '原因不明'], 1)]
    for n, outcome in enumerate(['succeeded', 'unknown', 'failed'], 5):
        store.add_trace(otel_trace(f'{n:032x}').model_copy(update={'outcome': outcome}))
    before = report(client)
    assert not before['issues'] and sum(r['eligible'] for r in before['current']['rows']) == 4
    path = create(client, DISCOVER, release())
    assert not calls and not report(client)['issues']
    assert client.delete('/api/tasks/' + path.split('/')[-1]).status_code == 409
    with TestClient(app) as client:
        data = finished(client, path)
        assert data['kind'] == 'discovery' and data['status'] == 'completed'
        assert data['snapshot']['exclusions'] == {'succeeded': 1, 'unknown': 1, 'missing_diagnosis': 1}
        assert len(calls) == 2 and 'cases' in payloads(calls)[0]
        assert [m['id'] for m in payloads(calls)[1]['checks'][0]['members']] == ['E1', 'E2']
        assert all('outcome_deviation' not in item for item in payloads(calls)[0]['cases'])
        agent, = data['snapshot']['agents']
        assert all('outcome_deviation' in item for item in agent['samples'])
        grouped = data['results'][agent['key']]
        assert grouped['unassigned_ids'] == ['E4'] and not grouped.get('suggestions')
        matched = client.post(DISCOVER + '/preview', json=release()).json()
        assert matched['plan']['base_id'] == data['id'] and len(calls) == 2
        assert client.post(DISCOVER + '/preview', json={'trace_ids': ids[:2]}).status_code == 422
        common, single = grouped['groups']
        assert common['basis'] and 'basis' not in single
        assert common['member_ids'] == ['E1', 'E2'] and single['member_ids'] == ['E3']
        task, = client.get('/api/tasks?kind=discovery').json()
        assert (task['repeated'], task['singletons'], task['included']) == (1, 1, 4)
        assert client.get(ADVICE + '/' + data['id']).status_code == 404
        assert client.get(path + '/traces/' + ids[0]).json()['job']['read_only']
        assert client.post(path + '/start', json={'restart': True, 'model_connection_id': 'environment'}).status_code == 409
        watched = report(client, source='task:' + data['id'])
        repeated, one = watched['issues']
        assert (repeated['key'], repeated['count'], repeated['observed']) == (common['issue_key'], 2, 3)
        assert (one['key'], one['count'], one['observed']) == (single['issue_key'], 1, 3)
        assert not next(row for row in watched['current']['rows'] if row['id'] == ids[3])['issues']
        scope = {'discovery_id': data['id'], 'issue_keys': [common['issue_key']]}
        assert client.post(ADVICE + '/preview', json={**scope, 'trace_ids': ids}).status_code == 422
        for invalid in [['G1'], [common['issue_key']] * 2]:
            assert client.post(ADVICE + '/preview', json={**scope, 'issue_keys': invalid}).status_code == 409
        advice_path = create(client, ADVICE, scope, goal='避免中断')
        advice = finished(client, advice_path)
        assert advice['status'] == 'completed' and advice['snapshot']['discovery_id'] == data['id']
        assert advice['snapshot']['agents'][0]['discovery_count'] == 4
        assert [r['trace_id'] for r in advice['snapshot']['records']] == ids[:2]
        result = advice['results'][agent['key']]
        assert result['groups'][0]['issue_key'] == common['issue_key']
        assert result['suggestions'][0]['group_id'] == common['id']
        assert result['suggestions'][0]['issue_key'] == common['issue_key']
        assert len(calls) == 3 and 'cases' not in payloads(calls)[2]
        assert payloads(calls)[2]['groups'][0]['verification']['intervention'] == '响应解析'
        assert len(payloads(calls)[2]['groups']) == 1 and common['issue_key'] not in json.dumps(payloads(calls))
        assert payloads(calls)[2]['groups'][0]['basis'] == common['basis']
        draft = create(client, ADVICE, {'discovery_id': data['id']}, start=False)
        links = client.get(path).json()['advice']
        assert links[common['issue_key']]['id'] == advice['id'] and links[common['issue_key']]['suggested']
        assert links[single['issue_key']]['id'] == draft.split('/')[-1] and not links[single['issue_key']]['suggested']
        assert report(client)['issues'][0]['advice']['id'] == advice['id']
        assert client.post(advice_path + '/start', json={'restart': True, 'model_connection_id': 'environment'}).is_success
        assert finished(client, advice_path)['status'] == 'completed'
        assert len(calls) == 4 and all('cases' not in p for p in payloads(calls)[1:])
        assert client.get(path).json()['results'] == data['results']


def test_same_agent_recurrence_is_explicit_and_unmeasured_is_not_a_fix(work):
    app, store, calls, _ = work
    client = TestClient(app)
    ids = [diagnosed(client, store, otel_trace(f'{n:032x}'), f'{name} #{n}')[0]
           for n, name in enumerate(['未授权', '未授权', '未授权', '未校验', '重试失败'], 1)]
    with TestClient(app) as client:
        base = set_version(client, ids[:2], 'v1')
        current = set_version(client, ids[2:4], 'v2')
        set_version(client, ids[-1:], 'v3')
        d1 = finished(client, create(client, DISCOVER, release('v1')))
        issue, = report(client, agent_version=base)['issues']
        key = issue['key']
        follow = {'agent': 'all', 'label': '篡改名称', 'signal': key, 'follow': True}
        assert client.put('/api/quality/follow', json={**follow, 'agent': '0' * 64}).status_code == 409
        assert client.put('/api/quality/follow', json=follow).is_success
        before = report(client, agent=issue['agent'], source='selection', trace_ids=ids[2:])['issues'][0]
        assert before['label'] == '未授权' and before['followed'] and before['observed'] == 0
        d2 = finished(client, create(client, DISCOVER, release('v2')))
        assert d2['id'] != d1['id'] and payloads(calls)[2]['existing_groups'] == [{'id': 'H1', 'label': '未授权'}]
        item = report(client, agent_version=current, baseline=base)['issues'][0]
        assert (item['count'], item['observed'], item['previous'], item['previous_observed']) == (1, 2, 2, 2)
        assert item['key'] == key and item['discovery_id'] == d2['id']
        finished(client, create(client, DISCOVER, release('v3')))
        after = report(client, source='selection', trace_ids=ids[-1:])['issues'][0]
        assert after['count'] == 0 and after['observed'] == 1
        assert client.put('/api/quality/follow', json={**follow, 'follow': False}).is_success
        assert client.delete('/api/tasks/' + d2['id']).is_success
        assert not report(client, agent_version=current)['issues']
        assert report(client, agent_version=base)['issues'][0]['count'] == 2
        assert not report(client, source='selection', trace_ids=ids[2:4])['issues']


def test_stale_or_rejected_evidence_does_not_feed_new_advice_or_live_tracking(work):
    app, store, calls, _ = work
    client = TestClient(app)
    tid, job, origin = diagnosed(client, store, otel_trace(), '未校验金额')
    scope = release()
    body = prepare(client, DISCOVER, scope)
    store.add_review(job, {'decision': 'modified', 'critical_step': 0, 'summary': '金额重复提交', 'category': '操作'})
    assert client.post(DISCOVER, json=body).status_code == 409
    with TestClient(app) as client:
        path = create(client, DISCOVER, scope, start=False)
        assert client.get(path).json()['status'] == 'draft' and not calls
        assert client.post(path + '/start', json={'model_connection_id': 'environment'}).is_success
        result = finished(client, path)
        linked = client.get('/api/tasks/' + origin['source_task_id']).json()
        assert not linked.get('discovery')
        assert client.get(DISCOVER + '/options?task=' + origin['source_task_id']).json()[0]['key'] == scope['agent']
        assert payloads(calls)[0]['cases'][0]['summary'] == '金额重复提交'
        assert report(client)['issues'][0]['count'] == 1
        body = prepare(client, ADVICE, {'discovery_id': result['id']})
        store.add_review(job, {'decision': 'rejected'})
        assert client.post(ADVICE, json=body).status_code == 409
        assert not report(client)['issues']
        assert client.get(path + '/traces/' + tid).json()['job']['reviews'][0]['data']['decision'] == 'modified'
        store.fill_trace_outcome(tid, 'failed', '用户更正了偏差', 0)
        exclusion = client.post(DISCOVER + '/preview', json=scope).json()
        assert exclusion['exclusions'] == {'business_outdated': 1}
        assert len(calls) == 1


def test_same_named_agents_never_share_a_catalog_or_members(work):
    app, store, calls, _ = work
    ids = []
    for agent in ('agent-one', 'agent-two'):
        tid = sample(store, agent, agent=agent, outcome='failed')
        job = store.enqueue(tid, 'live')
        store.update(job['id'], status='completed', result={'schema_version': 2,
            'attribution': {'critical_step': 0, 'summary': '同样的表象'},
            'evidence': [{'step': 0, 'quote': store.trace(tid)['data']['messages'][0]['content'], 'original_matched': True}]})
        ids.append(tid)
    with TestClient(app) as client:
        for option in client.get(DISCOVER + '/options').json():
            finished(client, create(client, DISCOVER, {'agent': option['key'], 'agent_version': ''}))
        assert len(calls) == 2 and not any(p['existing_groups'] for p in payloads(calls))
        issues = [issue for a in report(client)['agents'] for issue in report(client, agent=a['key'])['issues']]
        assert len({i['key'] for i in issues}) == 2 and {i['label'] for i in issues} == {'同样的表象'}
        assert {i['agent'] for i in issues} == {agent_key({'key': v}) for v in ('agent-one', 'agent-two')}
        assert all(i['observed'] == i['count'] == 1 for i in issues)


def test_partial_agent_is_not_published_until_its_membership_is_final(work, monkeypatch):
    from tracelens.workflows.discovery import grouping
    monkeypatch.setattr(grouping, 'BATCH_SIZE', 2)
    app, store, calls, state = work

    def reject_second_batch(_, raw):
        data = json.loads(raw)
        return 'invalid JSON' if data['existing_groups'] else discovery_reply(data)

    state['extra_request_reply'] = reject_second_batch
    with TestClient(app) as client:
        ids = [diagnosed(client, store, otel_trace(f'{i:032x}'), f'漏掉字段 #{i}')[0] for i in range(1, 4)]
        path = create(client, DISCOVER, release())
        partial = finished(client, path)
        result, = partial['results'].values()
        first, = result['groups']
        assert partial['status'] == 'partial' and result['failed_ids'] == ['E3']
        assert not report(client)['issues']
        scope = {'discovery_id': partial['id'], 'issue_keys': [first['issue_key']]}
        assert client.post(ADVICE + '/preview', json=scope).status_code == 409
        state['extra_request_reply'] = lambda _, raw: discovery_reply(json.loads(raw))
        before = len(calls)
        assert client.post(path + '/retry').is_success
        complete = finished(client, path)
        batch, check = payloads(calls[before:])
        assert len(check['checks'][0]['members']) == 3
        assert [c['id'] for c in batch['cases']] == ['E3']
        issue, = report(client)['issues']
        assert issue['key'] == first['issue_key'] and issue['count'] == 3
        assert complete['status'] == 'completed'
        assert client.post(ADVICE + '/preview', json=scope).json()['included'] == 3


def test_a_deleted_source_cannot_start_a_draft_or_link_to_another_discovery(work):
    app, store, calls, _ = work
    with TestClient(app) as client:
        tid = diagnosed(client, store, otel_trace(), '未核对付款状态')[0]
        original = finished(client, create(client, DISCOVER, release()))
        draft = create(client, ADVICE, {'discovery_id': original['id']}, start=False)
        second = finished(client, create(client, DISCOVER, release(mode='rebuild')))
        assert second['advice'] == {}
        assert client.delete('/api/tasks/' + original['id']).is_success
        assert not client.get(draft).json()['has_discovery']
        assert client.post(draft + '/start', json={'model_connection_id': 'environment'}).status_code == 409
        assert len(calls) == 2


def test_discovery_context_matches_the_selected_diagnosis_and_original_steps():
    from tracelens.workflows.discovery.scope import diagnosis_path

    messages = [{'content': 'charge requested'}, {'content': 'network timeout'}, {'content': 'closed'}]
    events = [{'event': event, 'evidence': {'step': step, 'quote': quote, 'original_matched': True}}
              for step, event, quote in [(1, '超时', 'timeout'), (0, '请求', 'charge'),
                                         (2, '已扣款', 'paid'), (3, '不存在', 'closed')]]
    source = {'status': 'completed', 'critical_step': 1,
              'diagnosis': {'module': '支付接口', 'causal_chain': events}}
    report = {'synthesis': source}
    assert diagnosis_path(report, messages, 1) == '支付接口 · #1 超时 → #0 请求'
    assert not diagnosis_path(report, messages, 0)
    events[0]['evidence']['original_matched'] = False
    assert not diagnosis_path(report, messages, 1)
    source['diagnosis'] = 'historical text'
    assert not diagnosis_path(report, messages, 1)


def test_new_and_historical_merges_need_an_explanation_but_singletons_do_not():
    from tracelens.workflows.discovery.grouping import validate_partition

    def check(group):
        inputs = {'cases': [{'id': ref} for ref in group['member_ids']],
                  'existing_groups': [{'id': 'H1', 'label': '历史组'}]}
        return validate_partition({'groups': [group]}, inputs, require_basis=True)[1]

    single = {'priority': 'medium', 'label': '不同机制', 'member_ids': ['E1']}
    assert not check(single)
    multiple = {**single, 'member_ids': ['E1', 'E2']}
    assert check(multiple) == ['basis']
    assert check({**single, 'group_id': 'H1', 'label': '历史组'}) == ['basis']
    assert not check({**multiple, 'basis': '两条退款都在返回到账时间时误读了同一字段。'})


def test_mixed_versions_require_a_choice_and_correcting_one_keeps_frozen_reports(work):
    app, store, calls, _ = work
    client = TestClient(app)
    ids = [diagnosed(client, store, otel_trace(f'{n:032x}'), f'超时未恢复 #{n}')[0] for n in range(1, 4)]
    set_version(client, ids[:2], 'alpha')
    set_version(client, ids[2:], 'beta')
    scope = {'trace_ids': ids}
    assert client.post(DISCOVER + '/preview', json=scope).status_code == 422
    assert client.post(DISCOVER + '/preview', json={'agent': release()['agent']}).status_code == 422
    assert not calls
    with TestClient(app) as client:
        path = create(client, DISCOVER, release('alpha'))
        original = finished(client, path)
        assert original['snapshot']['agents'][0]['agent_version'] == 'alpha'
        assert 'agent_version' not in json.dumps(payloads(calls))
        issue, = report(client, agent_version='alpha')['issues']
        assert issue['count'] == 2 and not issue['needs_refresh']
        assert not report(client, agent_version='beta')['issues']
        advice = {'discovery_id': original['id'], 'issue_keys': [issue['key']]}
        draft = create(client, ADVICE, advice, start=False)
        staged = prepare(client, DISCOVER, release('alpha'))
        set_version(client, ids[1:2], 'beta', 'alpha')
        assert client.post(DISCOVER, json=staged).status_code == 409
        assert client.post(ADVICE + '/preview', json=advice).status_code == 409
        assert client.post(draft + '/start', json={'model_connection_id': 'environment'}).status_code == 409
        old, = report(client, agent_version='alpha')['issues']
        assert old['needs_refresh'] and old['count'] == 1 and old['advice'] is None
        moved = report(client, agent_version='beta')
        assert not moved['issues'] and len(moved['current']['rows']) == 2
        assert all(r['eligible'] and r['job_id'] for r in moved['current']['rows'])
        assert client.get(path).json()['snapshot'] == original['snapshot']
        assert len(calls) == 2
        # Re-publish using current membership. Historical matching can preserve the issue key.
        second = finished(client, create(client, DISCOVER, release('beta')))
        assert second['snapshot']['agents'][0]['agent_version'] == 'beta'
        fresh, = report(client, agent_version='beta')['issues']
        assert not fresh['needs_refresh'] and fresh['count'] == 2
        assert fresh['discovery_id'] == second['id'] and fresh['advice'] is None
