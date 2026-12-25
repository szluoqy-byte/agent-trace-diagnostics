import json
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from test_task_improvements import delegated_trace, otel_trace
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.main import create_app
from tracelens.storage.sqlite import Store

PATH = '/api/improvement-tasks'


def diagnosed(client, store, trace, name):
    tid = store.add_trace(trace)['id']
    task = client.post('/api/tasks', json={'name': name, 'trace_ids': [tid], 'start': True}).json()
    job = store.run_rows(task['run_id'])[0]['job_id']
    store.update(job, status='completed', result={
        'schema_version': 2, 'algorithm': 'AgentDebugX', 'task_outcome': 'failed',
        'attribution': {'critical_step': 0, 'summary': name},
        'evidence': [{'step': 0, 'quote': trace.messages[0].content[:100], 'original_matched': True}]})
    return tid, job, {'source_task_id': task['task_id'], 'source_run_id': task['run_id']}


def submit(scope, preview, model='environment'):
    return {**scope, 'revision': preview['revision'], 'name': '专项优化', 'model_connection_id': model,
            'goal': '检查审批遗漏', 'prompt_language': 'zh'}


def finished(client, path):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        report = client.get(path).json()
        if report['status'] not in ('queued', 'running'):
            return report
        sleep(0.04)
    raise AssertionError('queue stalled')


@pytest.mark.parametrize('stream', [False, True])
def test_independent_task_cross_task_freeze_and_retry(tmp_path, provider, stream):
    url, requests, state = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=url, model='default', max_retries=0))
    client, store = TestClient(app), app.state.store
    model = store.model_connections.add(name='selected', base_url=url, api_key='protected', model='selected',
                                        headers={'X-Project': 'test', 'accept': '*/*'}, stream=stream,
                                        request_parameters={'temperature': 0.4})
    first, job, origin = diagnosed(client, store, delegated_trace(), '订单诊断')
    second, second_job, _ = diagnosed(client, store, otel_trace(), '退款诊断')
    other = store.add_trace(otel_trace('f' * 32).model_copy(update={'outcome': 'succeeded'}))['id']
    selection = {'trace_ids': [first, second, other, first]}
    preview = client.post(PATH+'/preview', json=selection).json()
    assert preview['total'] == 3 and preview['included'] == 2 and len(preview['agents']) == 2
    assert preview['exclusions'] == {'succeeded': 1} and not requests
    assert client.post(PATH+'/preview', json={**origin, 'trace_ids':[second]}).status_code == 409
    assert client.post('/api/jobs/'+job+'/reviews', json={'decision':'modified','critical_step':1,
                       'summary':'修改后结论','category':'审批'}).status_code == 200
    assert client.post(PATH, json=submit(selection, preview)).status_code == 409
    assert client.get('/api/trace-library?review=human&selection=true').json()['items'][0]['id'] == first
    preview = client.post(PATH+'/preview', json=selection).json()
    assert sum(group['human'] for group in preview['agents']) == 1
    created = client.post(PATH, json=submit(selection, preview, model))
    assert created.status_code == 200, created.text
    tid = created.json()['id']
    path = PATH+'/'+tid
    assert client.delete('/api/tasks/'+tid).status_code == 409
    assert client.post('/api/jobs/'+job+'/reviews', json={'decision':'rejected','category':'','summary':'驳回'}).status_code == 200
    assert client.post(PATH+'/preview',json=selection).json()['exclusions']['rejected'] == 1
    assert client.get('/api/trace-library?review=human').json()['total'] == 0
    assert client.get('/api/trace-library?review=rejected').json()['items'][0]['id'] == first
    frozen = client.get(path+'/traces/'+first).json()
    assert frozen['step'] == 1 and frozen['job']['reviews'][0]['data']['summary'] == '修改后结论'
    assert client.get(path+'/traces/'+other).status_code == 404
    allow = False

    def answer(system, user):
        data = json.loads(user)
        assert data['goal'] == '检查审批遗漏' and system.startswith('为当前 Agent')
        return {'suggestions':[{'problem':'缺少审批','priority':'high','verification':'测试','change':'校验',
                                'evidence_ids':['E1' if allow or data['agent']=='dispatcher' else 'BAD']}]}
    state['extra_request_reply'] = answer
    with TestClient(app) as client:
        report = finished(client, path)
        assert report['status'] == 'partial' and 'protected' not in str(report)
        assert report['snapshot']['records'][0]['source'] == 'modified'
        assert len(requests)==3
        allow = True
        store.model_connections.update(model, name='selected', base_url=url, model='selected', stream=not stream)
        assert client.post(path+'/retry').status_code == 200
        retried = finished(client, path)
        assert retried['status']=='completed' and report['snapshot']==retried['snapshot']
        assert len(requests)==4 and all(r['request']['model']=='selected' and r['request']['temperature']==0.4 and
                                        r['headers']['x-project']=='test' for r in requests)
        assert all(r['request']['stream'] is stream and r['headers']['accept'] == '*/*' for r in requests)
        assert client.post(path+'/retry').status_code == 409
        assert client.get('/api/tasks?kind=improvement').json()[0]['suggestions']==2
        assert client.delete('/api/tasks/'+origin['source_task_id']).status_code==200
        after = client.get(path).json()
        assert after['snapshot']==report['snapshot'] and job not in after['available_jobs']
        assert client.delete('/api/traces/'+first).status_code==409
        assert client.post('/api/tasks/batch-delete',json={'ids':[tid]}).json()['deleted_ids']==[tid]
        assert client.get(path).status_code==404 and store.job(second_job)


def test_scope_uses_library_result_or_specific_run_and_outcome(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client, store = TestClient(app), app.state.store
    trace = delegated_trace()
    tid, job, source = diagnosed(client, store, trace, '首次')
    _, newer, _ = diagnosed(client, store, trace, '再次')
    chosen = {'trace_ids':[tid]}
    assert client.post(PATH+'/preview',json=chosen).json()['records'][0]['job_id']==newer
    assert client.post(PATH+'/preview',json=source).json()['records'][0]['job_id']==job
    store.update(newer, status='failed')
    assert client.post(PATH+'/preview',json=chosen).json()['records'][0]['using_previous']
    store.fill_trace_outcome(tid,'failed','验收不通过',0)
    preview = client.post(PATH+'/preview', json=chosen).json()
    assert preview['exclusions']=={'business_outdated':1}
    assert client.post(PATH,json=submit(chosen,preview)).status_code==409
    assert client.post(PATH+'/preview',json=source).json()['included']==1


def test_legacy_report_promotion_is_idempotent(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client, store = TestClient(app), app.state.store
    tid, _, source = diagnosed(client, store, delegated_trace(), '历史诊断')
    run = source['source_run_id']
    snapshot = store.task_improvement_snapshot(run, '')
    with store.connect() as db:
        db.execute('DROP TABLE task_improvements')
        db.execute('''CREATE TABLE task_improvements(id TEXT PRIMARY KEY,run_id TEXT,status TEXT,model TEXT,
                      created_at TEXT,snapshot TEXT,results TEXT,error TEXT)''')
        db.execute("INSERT INTO task_improvements VALUES ('old',?,'completed','m','2026-01-01',?,'{}',NULL)",
                   (run, json.dumps(snapshot)))
    for _ in range(2):
        store = Store(tmp_path)
        assert len(store.tasks('improvement')) == 1
        assert store.improvement_detail('old')['snapshot'] == snapshot
        assert store.task_improvements(run)['report']['id']=='old'
        assert any(t['id']=='old' for t in store.trace_library_history(tid)['tasks'])


def test_reanalysis_retains_pinned_evidence_until_improvement_deletion(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client, store = TestClient(app), app.state.store
    trace_id, job_id, scope = diagnosed(client, store, delegated_trace(), '原任务')
    preview = client.post(PATH+'/preview', json=scope).json()
    task_id = client.post(PATH, json=submit(scope, preview)).json()['id']
    store.claim_task_improvement()
    store.update_task_improvement(task_id, {}, status='completed')
    rerun = client.post('/api/tasks/'+scope['source_task_id']+'/runs', json={}).json()['run_id']
    new_job = store.run_rows(rerun)[0]['job_id']
    store.update(new_job, status='completed', result=store.job(job_id)['result'])
    store.prune_superseded_runs()
    response = client.get(f'{PATH}/{task_id}/traces/{trace_id}')
    assert response.json()['job']['id'] == job_id
    assert client.delete('/api/tasks/'+task_id).status_code == 200
    store.prune_superseded_runs()
    assert store.job(job_id) is None and store.job(new_job)


def test_improvement_draft_start_and_explicit_restart(tmp_path, provider):
    url, requests, _ = provider
    app = create_app(Settings(data_dir=tmp_path, base_url=url, model='default'))
    client, store = TestClient(app), app.state.store
    _, job, origin = diagnosed(client, store, delegated_trace(), '审批诊断')
    body = submit(origin, client.post(PATH+'/preview', json=origin).json())
    draft = client.post(PATH, json={**body, 'start': False, 'model_connection_id': None}).json()
    path = PATH+'/'+draft['id']
    frozen = client.get(path).json()['snapshot']
    assert draft['status'] == 'draft' and store.claim_task_improvement() is None
    assert client.get('/api/tasks?kind=improvement').json()[0]['status'] == 'draft'
    assert client.post(path+'/retry').status_code == 409
    model = store.model_connections.add(name='other', base_url=url, api_key='protected', model='other')
    config = {'model_connection_id': model}
    assert client.post(path+'/start', json={**config, 'restart':True}).status_code == 409
    assert client.post(path+'/start', json={'model_connection_id':'missing'}).status_code == 409
    assert client.post(path+'/start', json=config).status_code == 200
    assert client.post(path+'/start', json=config).status_code == 409
    assert store.claim_task_improvement()['model'] == 'other'
    store.update_task_improvement(draft['id'], {'a':{'status':'completed'}}, status='completed')
    assert client.post(path+'/start', json=config).status_code == 409
    assert client.get(path).json()['results']
    assert client.post(path+'/start', json={'model_connection_id':'environment','restart':True}).status_code == 200
    current = client.get(path).json()
    assert current['model'] == 'default' and current['results'] == {}
    assert current['snapshot'] == frozen and job in current['available_jobs']
    assert len(store.tasks('improvement')) == 1 and not requests
