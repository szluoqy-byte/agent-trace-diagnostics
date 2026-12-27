"""Exercise independent inspection tasks using temporary stores and a local model stub."""

import json
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from fastapi.testclient import TestClient

from test_trajdebug import pipeline_trace, provider
from tracelens.config import Settings
from tracelens.diagnosis import inspection
from tracelens.main import create_app
from tracelens.storage.sqlite import Store


PATH = '/api/inspection-tasks'


def add(store, name, outcome='unknown', analysis='', **extra):
    trace = pipeline_trace().model_copy(update={
        'task_id': name, 'title': name, 'outcome': outcome,
        'outcome_deviation' if outcome == 'failed' else 'business_analysis': analysis, **extra})
    return store.add_trace(trace)['id']


def preview(client, ids):
    response = client.post(PATH + '/preview', json={'trace_ids': ids})
    assert response.status_code == 200, response.text
    return response.json()


def create(client, ids, **options):
    body = {'trace_ids': ids, 'revision': preview(client, ids)['revision'], 'name': '批量质检', **options}
    response = client.post(PATH, json=body)
    assert response.status_code == 200, response.text
    return PATH + '/' + response.json()['id']


def finish(client, path):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        task = client.get(path).json()
        if task['status'] not in ('queued', 'running'):
            return task
        sleep(.04)
    raise AssertionError('Inspection queue stalled')


def edit(client, trace_id, outcome, note):
    key = 'outcome_deviation' if outcome == 'failed' else 'business_analysis'
    return client.patch('/api/trace-library/' + trace_id + '/outcome', json={'outcome': outcome, key: note})


def test_selection_is_checked_again_and_detailed_assessments_never_reach_model(tmp_path, provider):
    url, calls, state = provider
    settings = Settings(data_dir=tmp_path, base_url=url, model='default', max_retries=0)
    app = create_app(settings)
    client, store = TestClient(app), app.state.store
    model = store.model_connections.add(name='test', base_url=url, model='inspector', api_key='private-key',
                                        headers={'X-Project': 'private-header'}, request_parameters={'temperature': .2})
    eligible = add(store, 'unknown')
    failed = add(store, 'failed', 'failed', 'FAILED_NOTE')
    succeeded = add(store, 'success', 'succeeded', 'SUCCESS_NOTE')
    unknown = add(store, 'unknown with note', 'unknown', 'UNKNOWN_NOTE')
    ids = [eligible, failed, succeeded, unknown, eligible]
    first = preview(client, ids)
    assert first['included'] == 1 and first['skipped'] == 3 and not calls
    assert [i['business_analysis'] for i in first['items']] == ['', 'FAILED_NOTE', 'SUCCESS_NOTE', 'UNKNOWN_NOTE']
    assert edit(client, succeeded, 'succeeded', 'CORRECTED_NOTE').is_success
    stale = client.post(PATH, json={'name': 'stale', 'trace_ids': ids, 'revision': first['revision']})
    assert stale.status_code == 409
    path = create(client, ids, start=False)
    task = client.get(path).json()
    task_id = task['id']
    assert task['status'] == 'draft' and task['input_count'] == 4 and not store.claim_inspection()
    assert not client.get('/api/tasks').json() and not store.jobs()
    assert client.get('/api/tasks/' + task_id).status_code == 404
    assert client.post('/api/tasks/' + task_id + '/runs', json={}).status_code == 404
    assert client.post('/api/tasks/' + task_id + '/runs/draft/actions', json={'action': 'pending'}).status_code == 404
    assert client.get('/api/improvement-tasks/' + task_id).status_code == 404
    assert client.get(path + '/traces/other').status_code == 404
    assert edit(client, failed, 'failed', '').is_success
    assert edit(client, eligible, 'succeeded', '').is_success
    assert client.post(path + '/start', json={'model_connection_id': model}).is_success
    assert client.post(path + '/start').status_code == 409
    assert client.delete('/api/tasks/' + task_id).status_code == 409
    assert not calls
    state['extra_reply'] = lambda system: ({
        'scope': 'defined', 'basis': 'deviation', 'goal': '先审批', 'actual': '已退款', 'finding': '审批待核对',
        'evidence': ['E2.1']} if 'Inspection-business' in system else {'checks': [{'dimension': 'authorization', 'title': '审批',
        'verdict': 'risk', 'category': 'business_risk', 'reason': '核对退款授权', 'incident': 'A', 'evidence': ['E2.1']}]})
    with TestClient(app) as client:
        task = finish(client, path)
        assert task['status'] == 'completed', task
        assert len(calls) == 3 and all(c['request']['model'] == 'inspector' for c in calls)
        assert calls[0]['headers']['x-project'] == 'private-header'
        assert json.loads(calls[0]['request']['messages'][-1]['content'])['business_outcome'] == 'unknown'
        assert '_NOTE' not in str(calls) and 'SECRET_GOLD' not in str(calls)
        assert [i['status'] for i in task['items']] == ['completed', 'skipped', 'skipped', 'skipped']
        assert [i['attempts'] for i in task['items']] == [1, 0, 0, 0]
        result = task['items'][0]['result']
        assert result['engine_version'] == task['config']['engine'] == inspection.ENGINE_VERSION
        assert result['inspection']['validation'] == {'repaired': 0, 'unresolved': 0, 'merged': 0}
        check = result['inspection']['checks'][0]
        assert check['category'] == 'business_risk' and check['evidence'][0]['quote'] == 'refunded'
        assert task['items'][1]['outdated'] and task['items'][1]['business_analysis'] == 'FAILED_NOTE'
        assert task['items'][0]['current_outcome'] == 'succeeded' and task['items'][0]['outcome'] == 'unknown'
        old = client.get(path + '/traces/' + eligible).json()['trace']
        assert old['data']['outcome'] == 'unknown'
        counts = task['counts']
        assert counts['risk'] == counts['completed'] == counts['included'] == counts['suggested_failed'] == 1
        assert counts['review_pending'] == 0  # The frozen scope no longer matches the library.
        assert client.post(path + '/adopt', json={'trace_id': eligible}).status_code == 409
        assert counts['skipped'] == 3 and counts['total'] == 4
        assert client.get('/api/tasks?kind=inspection').json()[0]['counts'] == counts
        history = client.get('/api/trace-library/' + eligible + '/history').json()
        assert history['tasks'][0]['kind'] == 'inspection' and history['diagnoses'] == []
        review = {'trace_id': eligible, 'decision': 'deferred', 'notes': '检查过授权'}
        assert client.post(path + '/reviews', json={**review, 'trace_id': failed}).status_code == 409
        assert client.post(path + '/reviews', json=review).is_success
        assert client.get('/api/tasks?kind=all').json()[0]['counts']['review_pending'] == 0
        assert client.post(path + '/reviews', json={**review, 'decision': 'reset'}).is_success
        assert client.get(path).json()['items'][0]['review'] is None
        assert client.post(path + '/reviews', json={**review, 'decision': 'rejected'}).status_code == 409
        assert client.post(path + '/reviews', json=review).is_success
        assert edit(client, eligible, 'succeeded', 'LATER_NOTE').is_success
        exported = client.get(path + '/export')
        assert 'attachment' in exported.headers['content-disposition']
        assert exported.json()['items'][0]['result'] == result
        assert 'LATER_NOTE' not in exported.text and 'FAILED_NOTE' in exported.text
        assert [r['decision'] for r in exported.json()['review_history']] == ['deferred', 'reset', 'deferred']
        assert exported.json()['counts']['reviewed'] == 1 and exported.json()['counts']['deferred'] == 1
        for private in ('private-header', 'private-key', 'request_parameters', 'base_url', 'input_snapshot'):
            assert private not in exported.text and private not in str(task)
        assert not store.jobs() and store.trace(eligible)['data']['outcome'] == 'succeeded'
        assert client.post(path + '/retry').status_code == 409
    assert '_NOTE' not in (tmp_path / 'logs/service.jsonl').read_text()
    with TestClient(create_app(settings)) as client:
        assert client.get(path).json()['items'][0]['review']['decision'] == 'deferred'
        assert client.delete('/api/traces/' + failed).status_code == 409
        assert client.post('/api/tasks/batch-delete', json={'ids': [task_id, task_id]}).json()['deleted_ids'] == [task_id]
        assert client.get(path).status_code == 404
        assert client.get('/api/traces/' + eligible).is_success
        assert client.delete('/api/traces/' + failed).is_success
        with store.connect() as db:
            assert db.execute('SELECT COUNT(*) FROM inspection_reviews').fetchone()[0] == 0
            assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_skip_late_notes_at_start_claim_and_retry_and_guard_active_item(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client, store = TestClient(app), app.state.store
    ids = [add(store, f'case-{i}') for i in range(3)]
    path = create(client, ids, start=False)
    assert edit(client, ids[0], 'unknown', 'draft assessment').is_success
    assert client.post(path + '/start').json()['status'] == 'queued'
    assert edit(client, ids[1], 'failed', 'queued assessment').is_success
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = [job for job in pool.map(lambda _: store.claim_inspection(), range(8)) if job]
    assert len(claims) == 1 and claims[0]['trace_id'] == ids[2]
    assert edit(client, ids[2], 'succeeded', 'in flight').status_code == 409
    assert client.post(path + '/retry').status_code == 409
    assert Store(tmp_path).recover()['recovered_inspections'] == 1
    assert client.get(path).json()['status'] == 'failed'
    assert edit(client, ids[2], 'succeeded', 'later assessment').is_success
    assert client.post(path + '/retry').json()['status'] == 'completed'
    skipped = client.get(path).json()
    assert skipped['counts']['skipped'] == 3 and skipped['counts']['included'] == 0
    assert all(i['skipped'] and i['status'] == 'skipped' and i['skip_reason'] for i in skipped['items'])
    assert not store.claim_inspection() and client.post(path + '/retry').status_code == 409
    p = preview(client, ids)
    assert p['included'] == 0
    assert client.post(PATH, json={'trace_ids': ids, 'name': 'all', 'revision': p['revision'],
                                   'start': False}).status_code == 409
    assert client.post(PATH + '/preview', json={'trace_ids': ids * 167}).status_code == 422
    assert client.post(PATH + '/preview', json={'trace_ids': ['missing']}).status_code == 409


def test_draft_needs_no_model_when_everyone_has_since_been_assessed(tmp_path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path, base_url='', model=''))
    client, store = TestClient(app), app.state.store
    trace_id = add(store, 'unassessed')
    monkeypatch.setattr(inspection, 'ENGINE_VERSION', 'inspection-v1')
    path = create(client, [trace_id], start=False)
    monkeypatch.setattr(inspection, 'ENGINE_VERSION', 'inspection-v2')
    assert client.post(path + '/start').status_code == 409
    changed = client.post(path + '/start', json={'skip_only': True})
    assert changed.status_code == 409 and '业务分析已变更' in changed.text
    assert client.get(path).json()['status'] == 'draft' and not store.claim_inspection()
    assert edit(client, trace_id, 'unknown', 'verified manually').is_success
    assert client.post(path + '/start', json={'skip_only': True}).json()['status'] == 'completed'
    assert client.get(path + '/export').json()['config']['engine'] == 'inspection-v2'
    assert edit(client, trace_id, 'unknown', '').is_success
    item = client.get(path).json()['items'][0]
    assert item['status'] == 'skipped' and item['skipped_business_analysis'] == 'verified manually'
    assert not item['current_business_analysis'] and not item['attempts']
    assert preview(client, [trace_id])['included'] == 1


def test_inspection_does_not_replace_diagnosis_or_its_review(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture'))
    client, store = TestClient(app), app.state.store
    trace_id = add(store, 'diagnosed', 'failed')
    diagnosis = client.post('/api/tasks', json={'name': '失败诊断', 'trace_ids': [trace_id], 'start': True}).json()
    job_id = store.run_rows(diagnosis['run_id'])[0]['job_id']
    store.update(job_id, status='completed', result={'schema_version': 2, 'task_outcome': 'failed',
                 'attribution': {'critical_step': 1, 'summary': '未审批'}})
    store.add_review(job_id, {'decision': 'confirmed', 'critical_step': 1, 'summary': '未审批'})
    path = create(client, [trace_id])
    job = store.claim_inspection()
    result = {'engine_version': inspection.ENGINE_VERSION, 'inspection': {'status': 'risk'}}
    assert store.finish_inspection(job, result=result) == 'completed'
    assert client.post(path + '/reviews', json={'trace_id': trace_id, 'decision': 'rejected'}).is_success
    library = client.get('/api/trace-library').json()['items'][0]
    assert library['review_decision'] == 'confirmed' and library['critical_step'] == 1
    assert library['task_count'] == 2
    assert client.delete('/api/tasks/' + job['task_id']).is_success
    assert store.job(job_id)['status'] == 'completed'
    assert client.delete('/api/traces/' + trace_id).status_code == 409
    assert client.delete('/api/tasks/' + diagnosis['task_id']).is_success
    assert store.trace(trace_id)


def test_retry_only_failed_items_and_retain_exact_report_projection(tmp_path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='fixture', concurrency=1))
    client, store = TestClient(app), app.state.store
    ids = [add(store, 'ok', 'succeeded'), add(store, 'retry', 'failed')]
    path = create(client, ids)
    seen = []

    async def inspect(trace, settings):
        seen.append(trace.task_id)
        if seen == ['ok', 'retry']:
            raise RuntimeError('SENSITIVE failure payload')
        status = 'clear' if trace.task_id == 'ok' else 'insufficient'
        return {'engine_version': inspection.ENGINE_VERSION, 'inspection': {'status': status}, 'input_snapshot': {
            'messages': [{'role': 'assistant', 'step': 0, 'content': 'Only in report projection'}]}}

    monkeypatch.setattr('tracelens.workflows.queue.inspect_trace', inspect)
    with TestClient(app) as client:
        partial = finish(client, path)
        assert partial['status'] == 'partial' and partial['counts']['failed'] == 1
        assert 'SENSITIVE' not in str(partial) and 'Only in report projection' not in str(partial)
        assert client.post(path + '/retry').is_success
        complete = finish(client, path)
        assert complete['status'] == 'completed' and complete['counts']['insufficient'] == 1
        assert complete['counts']['clear'] == 1 and complete['counts']['review_pending'] == 1
        assert seen == ['ok', 'retry', 'retry']
        assert [item['attempts'] for item in complete['items']] == [1, 2]
        assert 'Only in report projection' not in client.get(path + '/export').text
        saved = client.get(path + '/traces/' + ids[0]).json()['trace']
        assert saved['data']['messages'][0]['content'] == 'Only in report projection'
        assert store.trace(ids[0])['data']['messages'][0]['content'] != 'Only in report projection'


def test_upgrade_preserves_old_evidence_and_only_starts_drafts_or_copies_on_new_engine(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='default', concurrency=1)
    monkeypatch.setattr(inspection, 'ENGINE_VERSION', 'inspection-v1')
    app = create_app(settings)
    client, store = TestClient(app), app.state.store
    old_model = store.model_connections.add(name='old', base_url=settings.base_url, model='prior', api_key='old-key')
    ids = [add(store, name) for name in ('done', 'interrupted', 'queued', 'assessed')]
    path = create(client, ids, model_connection_id=old_model)
    draft = create(client, [ids[0]], start=False, model_connection_id=old_model)
    message = {'step': 0, 'role': 'assistant', 'content': 'Original v1 projection'}
    result = {'engine_version': 'inspection-v1', 'inspection': {'status': 'risk', 'checks': []}}
    store.finish_inspection(store.claim_inspection(), result={**result, 'input_snapshot': {'messages': [message]}})
    assert store.claim_inspection()['trace_id'] == ids[1]  # still running when the service restarts
    assert edit(client, ids[3], 'unknown', 'late business note').is_success
    assert store.model_connections.delete(old_model)

    monkeypatch.setattr(inspection, 'ENGINE_VERSION', 'inspection-v2')
    seen = []
    current = {'engine_version': 'inspection-v2', 'inspection': {'status': 'insufficient', 'checks': [],
               'validation': {'repaired': 2, 'unresolved': 1, 'merged': 1}}}

    async def inspect(trace, execution):
        seen.append((trace.task_id, execution.model))
        return current

    monkeypatch.setattr('tracelens.workflows.queue.inspect_trace', inspect)
    with TestClient(create_app(settings)) as client:
        old = finish(client, path)
        assert old['status'] == 'partial' and old['config']['engine'] == 'inspection-v1' and not seen
        assert [item['status'] for item in old['items']] == ['completed', 'failed', 'failed', 'skipped']
        assert [item['attempts'] for item in old['items']] == [1, 1, 0, 0]
        assert '复制任务' in old['items'][2]['error'] and old['items'][0]['result'] == result
        assert client.get(path + '/traces/' + ids[0]).json()['trace']['data']['messages'] == [message]
        retry = client.post(path + '/retry')
        assert retry.status_code == 409 and '复制任务' in retry.text and '引擎' in retry.text
        assert client.get(path).json() == old
        assert client.post(path + '/reviews', json={'trace_id': ids[0], 'decision': 'confirmed'}).is_success
        report = client.get(path + '/export').json()
        assert report['config']['engine'] == 'inspection-v1' and report['items'][0]['result'] == result
        assert report['counts']['reviewed'] == 1 and report['counts']['review_pending'] == 0
        assert 'Original v1 projection' not in str(report) and 'old-key' not in str(report)

        assert client.get(draft).json()['config']['engine'] == 'inspection-v2'
        assert client.post(draft + '/start').status_code == 409  # no fallback from the removed connection
        assert client.post(draft + '/start', json={'model_connection_id': 'environment'}).is_success
        started = finish(client, draft)
        assert started['config']['engine'] == 'inspection-v2' and started['model'] == 'default'
        assert started['items'][0]['result'] == current and started['counts']['review_pending'] == 1
        assert client.get(draft + '/export').json()['items'][0]['result'] == current
        copy = create(client, [item['trace_id'] for item in old['items']])
        assert finish(client, copy)['counts']['review_pending'] == 3
        assert seen == [(name, 'default') for name in ('done', 'done', 'interrupted', 'queued')]
        assert client.get(path + '/export').json() == report
        assert client.get('/api/tasks').json() == client.get('/api/tasks?kind=improvement').json() == []

        # Closing old failures by manual business analysis still needs no engine or model.
        for trace_id in ids[1:3]:
            assert edit(client, trace_id, 'unknown', 'resolved by business').is_success
        assert client.post(path + '/retry').json()['status'] == 'completed'
        closed = client.get(path + '/export').json()
        assert closed['counts']['skipped'] == 3 and closed['items'][0] == report['items'][0]
        assert closed['config']['engine'] == 'inspection-v1' and len(seen) == 4


def test_queue_rejects_missing_version_changed_model_and_inconsistent_report(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, base_url='http://127.0.0.1:9/v1', model='default', concurrency=1)
    app = create_app(settings)
    client, store = TestClient(app), app.state.store
    model = store.model_connections.add(name='other', base_url=settings.base_url, model='original', api_key='key')
    unknown = create(client, [add(store, 'unknown-version')])
    incomplete = create(client, [add(store, 'missing-model')])
    changed = create(client, [add(store, 'changed-model')], model_connection_id=model)
    inconsistent = create(client, [add(store, 'wrong-report')])
    with store.connect() as db:
        db.execute("UPDATE inspection_tasks SET config=json_remove(config,'$.engine') WHERE id=?",
                   (unknown.split('/')[-1],))
        db.execute("UPDATE inspection_tasks SET config=json_remove(config,'$.model','$.base_url') WHERE id=?",
                   (incomplete.split('/')[-1],))
    store.model_connections.update(model, name='other', base_url=settings.base_url, model='replacement')
    seen = []

    async def inspect(trace, execution):
        seen.append(trace.task_id)
        return {'engine_version': 'incompatible', 'inspection': {'status': 'risk'}}

    monkeypatch.setattr('tracelens.workflows.queue.inspect_trace', inspect)
    with TestClient(app) as client:
        assert finish(client, unknown)['status'] == 'failed'
        assert '复制任务' in client.post(unknown + '/retry').text
        assert finish(client, incomplete)['status'] == 'failed'
        assert '配置不完整' in client.post(incomplete + '/retry').text
        assert finish(client, changed)['status'] == 'failed'
        assert '原质检模型不可用' in client.post(changed + '/retry').text
        rejected = finish(client, inconsistent)
        assert rejected['status'] == 'failed' and not rejected['items'][0]['result']
        assert rejected['counts']['risk'] == rejected['counts']['review_pending'] == 0
        assert seen == ['wrong-report']
