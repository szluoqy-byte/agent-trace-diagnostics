"""User stops are durable and must not be treated as failures or a service restart."""
import asyncio
from threading import Event

import pytest
from fastapi.testclient import TestClient

from test_discovery import ADVICE, DISCOVER, create as create_grouped, work
from test_full_analysis import create as create_full, finish_inspections
from test_improvement_tasks import diagnosed
from test_inspections import create as create_inspection
from test_quality import sample
from test_raw_discovery import scope
from test_task_improvements import delegated_trace
from test_trajdebug import provider
from tracelens.storage.sqlite import Store


def stop(client, path, params=None):
    return client.post('/api/tasks/' + path.split('/')[-1] + '/cancel', params=params)


def diagnosis(client, ids, start=True):
    response = client.post('/api/tasks', json={'trace_ids': ids, 'name': '轨迹诊断', 'start': start})
    assert response.is_success, response.text
    return '/api/tasks/' + response.json()['task_id'], response.json()['run_id']


def test_stop_running_batch_preserves_finished_rows_and_fences_late_updates(work):
    app, store, _, _ = work
    client = TestClient(app)
    ids = [sample(store, str(i), outcome='failed') for i in range(3)]
    path, run = diagnosis(client, ids)
    done = store.claim()
    store.update(done['id'], status='completed', result={'schema_version': 2})
    running = store.claim()
    store.update(running['id'], progress=39)
    assert stop(client, path, {'run_id': 'older'}).status_code == 409
    assert stop(client, path, {'run_id': run}).is_success
    assert stop(client, path).is_success
    assert store.claim() is None
    store.update(running['id'], progress=100, status='completed', result={'late': True})
    store.update(running['id'], status='failed', error='late error')
    assert store.job(running['id'])['progress'] == 39
    assert store.job(running['id'])['stage'] == '已终止'
    result = client.get(path).json()
    assert result['status'] == 'cancelled'
    assert result['counts']['completed'] == 1 and result['counts']['cancelled'] == 2
    page = client.get(path + '/runs/' + run + '/traces?diagnosis=cancelled').json()
    assert page['total'] == 2 and all(row['diagnosis'] == 'cancelled' for row in page['items'])
    assert client.get('/api/trace-library?diagnosis=cancelled').json()['total'] == 2
    assert client.get('/api/tasks?kind=all').json()[0]['status'] == 'cancelled'
    assert client.post('/api/jobs/' + done['id'] + '/regenerate').status_code == 409
    assert client.post(path + '/runs/' + run + '/actions', json={'action': 'retry_failed'}).status_code == 409
    restarted = Store(app.state.settings.data_dir)
    restarted.recover(resume=True)
    assert restarted.claim() is None
    assert client.post(path + '/runs', json={}).is_success
    assert stop(client, path, {'run_id': run}).status_code == 409
    assert restarted.claim() is not None


def test_cannot_stop_missing_draft_or_finished_task(work):
    app, store, _, _ = work
    client = TestClient(app)
    assert stop(client, 'missing').status_code == 404
    trace = sample(store, outcome='failed')
    draft, _ = diagnosis(client, [trace], False)
    assert stop(client, draft).status_code == 409
    path, _ = diagnosis(client, [trace])
    store.update(store.claim()['id'], status='completed', result={'schema_version': 2})
    assert stop(client, path).status_code == 409
    assert client.get(path).json()['status'] == 'completed'


def test_inspection_queued_and_running_stay_stopped_after_a_late_response(work):
    app, store, _, _ = work
    client = TestClient(app)
    path = create_inspection(client, [sample(store), sample(store, 'second')])
    job = store.claim_inspection()
    assert stop(client, path).is_success
    store.finish_inspection(job, error='late error')
    assert store.claim_inspection() is None
    detail = client.get(path).json()
    assert detail['status'] == 'cancelled' and detail['counts']['cancelled'] == 2
    assert all(row['status'] == 'cancelled' and not row['error'] for row in detail['items'])
    assert client.post(path + '/retry').status_code == 409


@pytest.mark.parametrize('kind', [DISCOVER, ADVICE])
def test_stopped_grouped_work_never_publishes_or_resumes(work, kind):
    app, store, _, _ = work
    client = TestClient(app)
    if kind == DISCOVER:
        sample(store)
        selection = scope()
    else:
        _, _, selection = diagnosed(client, store, delegated_trace(), '源任务')
    path = create_grouped(client, kind, selection)
    job = store.claim_task_improvement()
    key = job['snapshot']['agents'][0]['key']
    store.update_task_improvement(job['id'], {key: {'status': 'pending', 'retrying': True}})
    assert stop(client, path).is_success
    store.update_task_improvement(job['id'], {key: {'status': 'completed'}}, status='completed')
    result = client.get(path).json()
    assert result['status'] == 'cancelled' and result['results'][key] == {'status': 'cancelled'}
    assert client.post(path + '/retry').status_code == 409
    store.recover(resume=True)
    assert store.claim_task_improvement() is None
    if kind == DISCOVER:
        assert not result['publication']['current_id']
        assert create_grouped(client, kind, selection) != path


def test_stop_full_during_inspection_never_runs_diagnosis(work):
    app, store, _, _ = work
    client = TestClient(app)
    one = sample(store)
    sample(store, 'second')
    full, _ = create_full(client)
    state = client.get(full).json()
    child = '/api/inspection-tasks/' + state['steps'][0]['children'][0]['id']
    assert client.get(child).json()['full_parent_id'] == state['id']
    inspection = store.claim_inspection()
    assert stop(client, full).is_success
    store.finish_inspection(inspection, error='late error')
    store.advance_full_analyses()
    assert client.get(child).json()['counts']['cancelled'] == 2
    assert client.get(full).json()['steps'][0]['cancelled'] == 2
    assert store.trace(one)['data']['outcome'] == 'unknown'
    assert not store.jobs() and store.claim_inspection() is None


def test_stop_waiting_full_does_not_auto_adopt_and_releases_version(work):
    app, store, _, _ = work
    client = TestClient(app)
    trace = sample(store)
    path, _ = create_full(client, pauses=['inspection'])
    finish_inspections(store, {trace: 'failed'})
    store.advance_full_analyses()
    assert client.get(path).json()['status'] == 'waiting'
    assert stop(client, path).is_success
    assert client.post(path + '/continue', json={'stage': 'inspection', 'adopt': True}).status_code == 409
    assert client.post(path + '/retry').status_code == 409
    assert client.get(path).json()['steps'][0]['completed'] == 1
    assert store.trace(trace)['data']['outcome'] == 'unknown'
    assert not store.jobs()
    assert create_full(client)[0] != path


def test_stop_full_stops_only_owned_current_jobs_and_keeps_adoption_undo(work):
    app, store, _, _ = work
    client = TestClient(app)
    old = sample(store, '旧自动结论', outcome='failed', analysis='已标注')
    oldpath, _ = diagnosis(client, [old])
    store.update(store.claim()['id'], status='completed', result={'schema_version': 2})
    trace = sample(store, '新输入')
    full, _ = create_full(client)
    finish_inspections(store, {trace: 'failed'})
    for _ in range(2):
        store.advance_full_analyses()
    state = client.get(full).json()
    stage = state['steps'][1]
    assert stage['reused'] == 0 and stage['total'] == 2
    child = '/api/tasks/' + stage['children'][0]['id']
    assert client.get(child).json()['full_parent_id'] == state['id']
    assert stop(client, child).status_code == 409
    assert store.claim()
    assert stop(client, full).is_success
    assert stop(client, full).is_success
    store.recover(resume=True)
    store.advance_full_analyses()
    detail = client.get(full).json()
    assert detail['status'] == 'cancelled' and detail['steps'][1]['cancelled'] == 2
    assert [s['status'] for s in detail['steps']] == ['completed', 'cancelled', 'skipped', 'skipped']
    assert client.get(child).json()['status'] == 'cancelled'
    assert client.get(oldpath).json()['status'] == 'completed'
    assert not store.tasks('discovery') and store.claim() is None
    assert store.trace(trace)['data']['outcome'] == 'failed'
    assert client.post(full + '/undo/' + trace).is_success
    assert store.trace(trace)['data']['outcome'] == 'unknown'


def test_stop_interrupts_waiting_model_without_killing_worker(work, monkeypatch):
    app, store, _, _ = work
    entered, interrupted, next_job = Event(), Event(), Event()
    first = sample(store, 'one', outcome='failed')
    second = sample(store, 'two', outcome='failed')

    async def model(trace, *args, **kwargs):
        if trace.title == 'one':
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                interrupted.set()
        next_job.set()
        return {'schema_version': 2}

    monkeypatch.setattr('tracelens.workflows.queue.diagnose_trace', model)
    with TestClient(app) as client:
        path, _ = diagnosis(client, [first])
        assert entered.wait(4)
        assert stop(client, path).is_success
        assert interrupted.wait(4)
        assert client.get(path).json()['status'] == 'cancelled'
        diagnosis(client, [second])
        assert next_job.wait(4)


async def test_stop_from_another_instance_interrupts_owner_and_reuses_single_slot(work, monkeypatch):
    from tracelens.config import Settings
    from tracelens.workflows.queue import JobQueue

    app, store, _, _ = work
    client = TestClient(app)
    path, _ = diagnosis(client, [sample(store, 'first', outcome='failed')])
    following, _ = diagnosis(client, [sample(store, 'next', outcome='failed')])
    owner = Store(app.state.settings.data_dir)
    queue = JobQueue(owner, Settings(data_dir=app.state.settings.data_dir, concurrency=1))
    entered, interrupted, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def handle(item):
        if item['task_id'] == path.split('/')[-1]:
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                interrupted.set()
        else:
            owner.update(item['id'], status='completed', result={'schema_version': 2})
            finished.set()

    monkeypatch.setattr(queue, 'diagnose_job', handle)
    await queue.start()
    try:
        assert queue.worker_limit == 1
        await asyncio.wait_for(entered.wait(), 4)
        assert stop(client, path).is_success
        await asyncio.wait_for(interrupted.wait(), 4)
        await asyncio.wait_for(finished.wait(), 4)
        assert client.get(path).json()['status'] == 'cancelled'
        assert client.get(following).json()['status'] == 'completed'
        assert not queue.pending_failures
    finally:
        await queue.stop()
