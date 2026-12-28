"""Exercise the version boundary, incremental membership and publication with a local model."""

import json

from fastapi.testclient import TestClient

from test_discovery import ADVICE, DISCOVER, create, discovery_reply, prepare, release, work
from test_improvement_groups_api import payloads
from test_improvement_tasks import diagnosed, finished
from test_quality import report
from test_task_improvements import otel_trace
from test_trajdebug import provider
from tracelens.storage.sqlite import Store
from tracelens.workflows.discovery.grouping import catalog


def add(client, store, n, label):
    return diagnosed(client, store, otel_trace(f'{n:032x}'), f'{label} #{n}')[:2]


def test_updates_promote_and_demote_without_reprocessing_other_issues(work):
    app, store, calls, _ = work
    client = TestClient(app)
    first, first_job = add(client, store, 1, '未授权')
    add(client, store, 2, '重试未停止')
    with TestClient(app) as client:
        initial = finished(client, create(client, DISCOVER, release()))
        initial_issues = report(client)['issues']
        keys = {i['label']: i['key'] for i in initial_issues}
        assert all(i['count'] == 1 for i in initial_issues)
        advice = finished(client, create(client, ADVICE, {'discovery_id': initial['id']}))
        # Presentation changes and repeated submissions cannot re-run the model.
        with store.connect() as db:
            db.execute('UPDATE traces SET title=? WHERE id=?', ('新标题', first))
        body = prepare(client, DISCOVER, release())
        body.pop('model_connection_id')
        reuse = client.post(DISCOVER, json=body).json()
        assert reuse == {'status': 'completed', 'id': initial['id'], 'reused': True}
        assert len(calls) == 2 and len(client.get('/api/tasks?kind=discovery').json()) == 1
        # Add a completed diagnosis directly so the worker cannot claim it before the fixture writes its result.
        second = store.add_trace(otel_trace(f'{3:032x}'))['id']
        job = store.enqueue(second, 'live')
        raw = store.job(first_job)['result']
        raw['attribution']['summary'] = '未授权 #3'
        store.update(job['id'], status='completed', result=raw)
        assert client.post(DISCOVER, json=body).status_code == 409
        path = create(client, DISCOVER, release())
        current = finished(client, path)
        plan = current['snapshot']['plan']
        assert (plan['added'], plan['model_count'], plan['retained']) == (1, 1, 2)
        assert [r['handling'] for r in current['snapshot']['records']] == ['retained', 'retained', 'added']
        payload, check = payloads(calls)[-2:]
        assert len(check['checks'][0]['members']) == 2
        assert [s['summary'] for s in payload['cases']] == ['未授权 #3']
        assert all(g['example']['quote'] for g in payload['existing_groups'])
        assert first not in json.dumps(payload) and keys['未授权'] not in json.dumps(payload)
        assert current['publication']['diff']['counts'] == {'promoted': 1}
        assert current['advice'][keys['未授权']]['stale']
        assert current['advice'][keys['重试未停止']]['id'] == advice['id']
        assert not current['advice'][keys['重试未停止']].get('stale')
        assert report(client)['issues'][0]['key'] == keys['未授权']
        assert client.post(ADVICE + '/preview', json={'discovery_id': initial['id']}).status_code == 409
        store.add_review(first_job, {'decision': 'rejected'})
        assert all(i['count'] == 1 for i in report(client)['issues'])
        sync = finished(client, create(client, DISCOVER, release(), model_connection_id=None))
        assert sync['publication']['diff']['counts'] == {'demoted': 1}
        assert sync['snapshot']['plan']['removed'] == 1 and len(calls) == 4
        assert not any(i['needs_refresh'] for i in report(client)['issues'])
        assert client.get(path).json()['results'] == current['results']
        assert client.post(path + '/publish', json={'current_id': sync['id']}).status_code == 409


def test_regroup_and_rebuild_are_previewed_and_rollback_checks_current_head(work):
    app, store, calls, state = work
    client = TestClient(app)
    for n, name in enumerate(['重试', '重试', '跳过验证'], 1):
        add(client, store, n, name)
    with TestClient(app) as client:
        original = finished(client, create(client, DISCOVER, release()))
        issue, unrelated = report(client)['issues']
        assert issue['count'] == 2
        def split(_, raw):
            data = json.loads(raw)
            for case in data['cases']:
                case['summary'] = case['summary'].replace(' #2', '时未核对状态')
            return discovery_reply(data)
        state['extra_request_reply'] = split
        local = release(mode='regroup', regroup_keys=[issue['key']])
        candidate = finished(client, create(client, DISCOVER, local))
        assert len(payloads(calls)[-1]['cases']) == 2
        assert candidate['publication']['diff']['counts'] == {'demoted': 1, 'new': 1}
        assert report(client)['issues'] == [issue, unrelated]
        assert client.post(ADVICE + '/preview', json={'discovery_id': candidate['id']}).status_code == 409
        rebuild = finished(client, create(client, DISCOVER, release(mode='rebuild')))
        assert len(payloads(calls)[-1]['cases']) == 3
        assert rebuild['publication']['state'] == 'candidate'
        def apply(target, head):
            return client.post(DISCOVER + '/' + target['id'] + '/publish', json={'current_id': head['id']})
        assert apply(candidate, original).is_success
        assert [i['count'] for i in report(client)['issues']] == [1, 1, 1]
        assert apply(rebuild, original).status_code == 409
        assert apply(rebuild, candidate).status_code == 409
        assert apply(original, candidate).is_success
        assert report(client)['issues'] == [issue, unrelated]
        assert len(calls) == 4


def test_rebinding_review_and_removing_last_member_are_local(work):
    app, store, calls, _ = work
    client = TestClient(app)
    tid, job = add(client, store, 1, '超时')
    with TestClient(app) as client:
        finished(client, create(client, DISCOVER, release()))
        change = {'decision': 'modified', 'critical_step': 0, 'summary': '未校验', 'category': '操作'}
        store.add_review(job, change)
        assert not report(client)['issues']
        updated = finished(client, create(client, DISCOVER, release()))
        assert updated['snapshot']['plan']['changed'] == 1
        assert report(client)['issues'][0]['label'] == '未校验'
        store.add_review(job, {**change, 'notes': '仅更新备注'})
        refreshed = finished(client, create(client, DISCOVER, release()))
        assert refreshed['snapshot']['plan']['rebound'] == 1
        assert refreshed['snapshot']['plan']['model_count'] == 0
        store.fill_trace_outcome(tid, 'succeeded', '重新验收通过', 0)
        gone = finished(client, create(client, DISCOVER, release()))
        assert gone['snapshot']['included'] == 0 and gone['publication']['diff']['counts'] == {'gone': 1}
        assert not report(client)['issues'] and len(calls) == 2


def test_stale_inflight_scope_cannot_become_live_or_overwrite_reviews(work):
    app, store, calls, _ = work
    client = TestClient(app)
    _, job = add(client, store, 1, '重复提交')
    body = prepare(client, DISCOVER, release())
    queued = client.post(DISCOVER, json=body).json()
    assert client.post(DISCOVER, json=body).status_code == 409
    store.add_review(job, {'decision': 'rejected'})
    with TestClient(app) as client:
        old = finished(client, DISCOVER + '/' + queued['id'])
        assert old['publication']['state'] == 'stale'
        assert not report(client)['issues']
        assert client.post(DISCOVER + '/' + queued['id'] + '/publish', json={'current_id': None}).status_code == 409
        assert len(calls) == 1


def test_historical_migration_and_restart_do_not_replace_newer_editions(work):
    app, store, calls, _ = work
    client = TestClient(app)
    add(client, store, 1, '校验失败')
    with TestClient(app) as client:
        first = finished(client, create(client, DISCOVER, release()))
        with store.connect() as db:
            db.execute('DROP TABLE discovery_editions')
            db.execute("UPDATE task_improvements SET snapshot=json_remove(snapshot,'$.plan')")
        migrated = Store(store.path.parent)
        scope = migrated.discovery_scope(**release())
        assert scope['plan']['base_id'] == first['id'] and not scope['plan']['affected']
        assert len(report(client)['issues']) == 1
        assert len(calls) == 1


def test_retrieves_relevant_example_outside_first_forty_without_leaking_keys():
    groups = {n: {'id': 'H'+str(n), 'label': '机制'+str(n), 'issue_key': 'private', 'member_ids': [],
                  'example': {'summary': '没有检查登录状态' if n == 150 else '失败'}}
              for n in range(200)}
    result = catalog(groups, [{'summary': '没有检查登录状态'}])
    assert len(result) == 40 and result[0]['id'] == 'H150'
    assert 'private' not in json.dumps(result)


def test_new_issue_does_not_count_unseen_retained_diagnoses_as_misses(work):
    app, store, calls, _ = work
    client = TestClient(app)
    add(client, store, 1, '遗失明细')
    with TestClient(app) as client:
        original = finished(client, create(client, DISCOVER, release()))
    client = TestClient(app)
    add(client, store, 2, '未登录')
    with TestClient(app) as client:
        current = finished(client, create(client, DISCOVER, release()))
        counts = {i['label']: i['observed'] for i in report(client)['issues']}
        assert counts == {'遗失明细': 2, '未登录': 1}
        assert current['snapshot']['plan']['base_id'] == original['id'] and len(calls) == 2


def test_in_place_evidence_change_supersedes_advice_and_can_be_retried(work):
    app, store, calls, _ = work
    client = TestClient(app)
    _, job = add(client, store, 1, '漏查')
    with TestClient(app) as client:
        first = finished(client, create(client, DISCOVER, release()))
        raw = store.job(job)['result']
        raw['attribution']['summary'] = '未登录'
        store.update(job, status='completed', result=raw)
        assert not report(client)['issues']
        assert client.post(ADVICE+'/preview', json={'discovery_id': first['id']}).status_code == 409
        update = finished(client, create(client, DISCOVER, release()))
        assert update['snapshot']['plan']['changed'] == 1
        assert report(client)['issues'][0]['label'] == '未登录' and len(calls) == 2


def test_no_per_selection_limit_and_ineligible_rows_do_not_schedule_model(work):
    app, store, calls, _ = work
    client = TestClient(app)
    tid, _ = add(client, store, 1, '跳过确认')
    with store.connect() as db:
        db.executemany("""INSERT INTO traces SELECT ?,?,title,json_set(data,'$.outcome','unknown'),created_at
            FROM traces WHERE id=?""", ((str(n), str(n), tid) for n in range(501)))
    with TestClient(app) as client:
        result = finished(client, create(client, DISCOVER, release()))
        assert result['snapshot']['total'] == 502 and result['snapshot']['included'] == 1
        assert result['snapshot']['exclusions']['unknown'] == 501 and len(calls) == 1
        assert len(result['snapshot']['records']) == 502
        with store.connect() as db:
            assert db.execute('SELECT COUNT(*) FROM task_traces WHERE task_id=?', (result['id'],)).fetchone()[0] == 1


def test_unassigned_is_reconsidered_when_relevant_new_evidence_arrives(work):
    app, store, calls, state = work
    client = TestClient(app)
    add(client, store, 1, '查询退款未检查登录状态')
    add(client, store, 2, '金额录入不符')
    state['extra_request_reply'] = lambda _, raw: {'groups': [], 'unassigned_ids': [i['id'] for i in json.loads(raw)['cases']]}
    with TestClient(app) as client:
        finished(client, create(client, DISCOVER, release()))
    client = TestClient(app)
    add(client, store, 3, '查询退款未检查登录状态')
    state['extra_request_reply'] = lambda _, raw: discovery_reply(json.loads(raw))
    with TestClient(app) as client:
        result = finished(client, create(client, DISCOVER, release()))
        assert result['snapshot']['plan']['rechecked'] == 1
        assert [c['id'] for c in payloads(calls)[-2]['cases']] == ['E1', 'E3']
        assert report(client)['issues'][0]['count'] == 2
