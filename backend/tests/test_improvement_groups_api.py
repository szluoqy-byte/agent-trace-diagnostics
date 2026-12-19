"""Exercise multi-batch improvement tasks through the independent task API."""

from collections import Counter, defaultdict
import json

from fastapi.testclient import TestClient

from test_improvement_tasks import PATH, diagnosed, finished, submit
from test_task_improvements import otel_trace
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.main import create_app


def enqueue(tmp_path, provider, labels):
    url, calls, _ = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=url, model='default', max_retries=0))
    client, store = TestClient(app), app.state.store
    model = store.model_connections.add(name='选用模型', base_url=url, api_key='test-key', model='selected',
                                        headers={'X-Project': 'batch'}, request_parameters={'temperature': 0.2})
    ids = [diagnosed(client, store, otel_trace(f'{n:032x}'), f'{label} #{n}')[0]
           for n, label in enumerate(labels, 1)]
    selection = {'trace_ids': [*ids, ids[0]]}
    preview = client.post(PATH + '/preview', json=selection).json()
    assert preview['version'] == 'agent-improvements-v5'
    assert preview['included'] == preview['total'] == len(labels)
    assert len(preview['agents']) == 1 and not calls
    created = client.post(PATH, json=submit(selection, preview, model))
    assert created.status_code == 200, created.text
    return app, PATH + '/' + created.json()['id']


def reply(payload):
    if 'cases' in payload:
        existing = {g['label']: g['id'] for g in payload['existing_groups']}
        members = defaultdict(list)
        for case in payload['cases']:
            members[case['summary'].split(' #')[0]].append(case['id'])
        unassigned = members.pop('原因不明', [])
        groups = []
        for label, ids in members.items():
            group = {'label': label, 'priority': 'high', 'member_ids': ids}
            if label in existing:
                group['group_id'] = existing[label]
            groups.append(group)
        return {'groups': groups, 'unassigned_ids': unassigned}
    return {'suggestions': [
        {'group_id': g['id'], 'priority': 'high', 'problem': g['label'], 'change': '校验审批状态',
         'verification': '重放请求并核对返回值', 'evidence_ids': [g['evidence'][0]['id']]}
        for g in payload['groups']
    ], 'insufficient_group_ids': []}


def payloads(calls):
    return [json.loads(call['request']['messages'][-1]['content']) for call in calls]


def test_full_scope_grouping_and_representative_citations(tmp_path, provider):
    _, calls, state = provider
    app, path = enqueue(tmp_path, provider, ['跳过审批', '重复提交'] * 13 + ['原因不明'])
    state['extra_request_reply'] = lambda _system, user: reply(json.loads(user))
    with TestClient(app) as client:
        report = finished(client, path)
    assert report['status'] == 'completed', report['results']
    agent, = report['snapshot']['agents']
    samples = {s['id']: s['summary'] for s in agent['samples']}
    assert len(samples) == 27
    batches = [p for p in payloads(calls) if 'cases' in p]
    assert len(batches) >= 2 and all(0 < len(p['cases']) <= 20 for p in batches)
    assert Counter(c['id'] for p in batches for c in p['cases']) == Counter(samples.keys())
    assert all('trace_id' not in c and 'job_id' not in c for p in batches for c in p['cases'])
    assert all(c['request']['model'] == 'selected' and c['request']['temperature'] == 0.2
               and c['headers']['x-project'] == 'batch' for c in calls)

    result = report['results'][agent['key']]
    assert result['usage'] == {'requests': len(calls), 'prompt_tokens': 10 * len(calls),
                               'completion_tokens': 5 * len(calls)}
    assert not result['failed_ids']
    assert [samples[key] for key in result['unassigned_ids']] == ['原因不明 #27']
    assert len(result['groups']) == len(result['suggestions']) == 2
    sent = {g['id']: g for p in payloads(calls) if 'cases' not in p for g in p['groups']}
    for group in result['groups']:
        expected = {key for key, label in samples.items() if label.startswith(group['label'])}
        assert set(group['member_ids']) == expected
        batch = sent[group['id']]
        assert batch['member_count'] == len(group['member_ids']) == 13
        assert {e['id'] for e in batch['evidence']} == set(group['representative_ids']) < expected
        item, = [s for s in result['suggestions'] if s['group_id'] == group['id']]
        assert item['trace_count'] == 1 and item['evidence_ids'] == [batch['evidence'][0]['id']]


def test_retry_only_regroups_failed_cases_and_keeps_prior_members(tmp_path, provider):
    _, calls, state = provider
    app, path = enqueue(tmp_path, provider, ['跳过审批'] * 26)

    def reject_later_batches(_system, user):
        payload = json.loads(user)
        if payload.get('existing_groups') and 'cases' in payload:
            return 'invalid JSON'
        return reply(payload)

    state['extra_request_reply'] = reject_later_batches
    with TestClient(app) as client:
        partial = finished(client, path)
        assert partial['status'] == 'partial', partial['results']
        before, = partial['results'].values()
        first, = before['groups']
        expected = {s['id'] for s in partial['snapshot']['agents'][0]['samples']}
        failed = set(before['failed_ids'])
        assert failed and failed == expected - set(first['member_ids'])
        assert not before['unassigned_ids']

        prior_calls = len(calls)
        state['extra_request_reply'] = lambda _system, user: reply(json.loads(user))
        assert client.post(path + '/retry').status_code == 200
        complete = finished(client, path)
    assert complete['status'] == 'completed' and complete['snapshot'] == partial['snapshot']
    retry = payloads(calls[prior_calls:])
    assert Counter(c['id'] for batch in retry for c in batch.get('cases', [])) == Counter(failed)
    after, = complete['results'].values()
    group, = after['groups']
    assert group['id'] == first['id'] and Counter(group['member_ids']) == Counter(expected)
    assert not after['failed_ids'] and not after['unassigned_ids']
    assert after['usage']['requests'] == len(calls)
