"""Fault-injection checks for real queue ownership, version handoffs and durability."""

import asyncio
import sqlite3

from fastapi.testclient import TestClient

from test_discovery import create, DISCOVER, work
from test_full_analysis import create as create_full, finish_inspections
from test_quality import sample, set_version
from test_raw_discovery import scope
from test_trajdebug import provider
from tracelens.config import Settings
from tracelens.model_runtime import activity
from tracelens.storage import full_stages
from tracelens.storage.sqlite import Store
from tracelens.workflows.queue import JobQueue


async def wait_until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.02)


async def test_transient_sqlite_failure_does_not_lose_an_expensive_result(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.enqueue(sample(store, outcome='failed'), 'live')
    calls = []
    writes = []
    update = store.update

    async def diagnose(*args, **kwargs):
        calls.append(1)
        return {'usage': {'requests': 28}}

    def locked_once(job_id, **fields):
        writes.append(fields['status'])
        if len(writes) == 1:
            raise sqlite3.OperationalError("database is locked")
        return update(job_id, **fields)

    monkeypatch.setattr('tracelens.workflows.queue.diagnose_trace', diagnose)
    monkeypatch.setattr(store, 'update', locked_once)
    queue = JobQueue(store, Settings(data_dir=tmp_path, concurrency=1))
    await queue.start()
    try:
        await wait_until(lambda: store.job(job['id'])['status'] == 'completed')
    finally:
        await queue.stop()
    assert len(calls) == 1 and writes == ['completed', 'completed']
    assert store.job(job['id'])['result']['usage']['requests'] == 28


async def test_bad_claim_bad_item_and_stall_do_not_kill_only_worker(tmp_path, monkeypatch):
    store = Store(tmp_path)
    jobs = [store.enqueue(sample(store, str(i), outcome='failed'), 'live') for i in range(3)]
    claim = store.claim
    calls = []

    def claim_with_fault():
        calls.append('claim')
        if len(calls) == 1:
            raise RuntimeError("private DB data")
        return claim()

    async def handle(item):
        if item['id'] == jobs[0]['id']:
            raise RuntimeError("sensitive request")
        if item['id'] == jobs[1]['id']:
            await asyncio.Event().wait()
        for _ in range(5):
            await asyncio.sleep(.04)
            activity.progress()
        store.update(item['id'], status='completed')

    monkeypatch.setattr(store, 'claim', claim_with_fault)
    monkeypatch.setattr(activity, 'idle_seconds', lambda: .13)
    queue = JobQueue(store, Settings(data_dir=tmp_path, concurrency=1))
    monkeypatch.setattr(queue, 'diagnose_job', handle)
    await queue.start()
    try:
        await wait_until(lambda: store.job(jobs[-1]['id'])['status'] == 'completed')
    finally:
        await queue.stop()
    first, second, last = [store.job(j['id']) for j in jobs]
    assert first['status'] == 'failed' and 'sensitive' not in first['error']
    assert second['status'] == 'failed' and '无进展' in second['error']
    assert last['attempts'] == 1


async def test_handoff_resumes_only_unfinished_claims_without_stealing_live_work(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, concurrency=1)
    store = Store(tmp_path)
    done = store.enqueue(sample(store, "done", outcome='failed'), 'live')
    store.update(done['id'], status='completed', result={'keep': True})
    pending = store.enqueue(sample(store, "paused", outcome='failed'), 'live')
    started = asyncio.Event()
    first, other = JobQueue(store, settings), JobQueue(Store(tmp_path), settings)

    async def suspend(item):
        store.update(item['id'], progress=58, result={'stage': 'saved'})
        started.set()
        await asyncio.Event().wait()

    async def finish(item):
        assert item['id'] == pending['id'] and item['result'] == {'stage': 'saved'}
        store.update(item['id'], status='completed')

    monkeypatch.setattr(first, 'diagnose_job', suspend)
    monkeypatch.setattr(other, 'diagnose_job', finish)
    await first.start()
    try:
        await asyncio.wait_for(started.wait(), 2)
        await other.start()
        assert not other.tasks and store.job(pending['id'])['attempts'] == 1
        await first.stop()
        await wait_until(lambda: store.job(pending['id'])['status'] == 'completed')
        assert store.job(pending['id'])['attempts'] == 2
        assert store.job(done['id'])['result'] == {'keep': True}
        with store.connect() as db:
            assert not db.execute('SELECT * FROM queue_interruptions').fetchall()
    finally:
        await first.stop()
        await other.stop()


def test_repeated_crashes_are_bounded_and_dont_loop_on_startup(tmp_path):
    store = Store(tmp_path)
    job = store.enqueue(sample(store, outcome='failed'), 'live')
    for _ in range(3):
        assert store.claim()['id'] == job['id']
        store = Store(tmp_path)
        assert store.recover(resume=True)['recovered_jobs'] == 1
    assert store.claim() is None
    assert store.job(job['id'])['status'] == 'failed'
    assert '多次中断' in store.job(job['id'])['error']


def test_full_analysis_restart_respects_pause_and_keeps_same_child(work):
    app, store, _, _ = work
    client = TestClient(app)
    first, second = sample(store), sample(store, 'second')
    path, _ = create_full(client, pauses=['inspection'])
    initial = client.get(path).json()['steps'][0]['children']
    one = store.claim_inspection()
    store.finish_inspection(one, result={'engine_version': one['config']['engine'],
                                         'inspection': {'status': 'insufficient'}})
    assert store.claim_inspection()['trace_id'] == second
    restored = Store(app.state.settings.data_dir)
    restored.recover(resume=True)
    restored.advance_full_analyses()
    assert client.get(path).json()['status'] == 'running'
    finish_inspections(restored, {second: 'succeeded'})
    restored.advance_full_analyses()
    restored.recover(resume=True)
    restored.advance_full_analyses()
    state = client.get(path).json()
    assert state['status'] == 'waiting' and state['steps'][0]['completed'] == 2
    assert state['steps'][0]['children'] == initial and not store.jobs()
    assert store.trace(second)['data']['outcome'] == store.trace(first)['data']['outcome'] == 'unknown'


def test_changed_evidence_on_restart_cannot_publish_discovery(work):
    app, store, calls, _ = work
    client = TestClient(app)
    sample(store)
    path = create(client, DISCOVER, scope())
    task = store.claim_task_improvement()
    key = task['snapshot']['agents'][0]['key']
    store.update_task_improvement(task['id'], {key: {'status': 'pending', '_discovery': {'answers': {}}}})
    sample(store, 'later')
    store.recover(resume=True)
    assert store.claim_task_improvement() is None and not calls
    result = client.get(path).json()
    assert result['status'] == 'failed' and '范围' in result['error']
    assert result['publication']['state'] != 'current'


def test_poll_and_transition_faults_are_isolated_and_atomic(work, monkeypatch):
    app, store, _, _ = work
    client = TestClient(app)
    first = sample(store, 'one', outcome='failed', analysis='checked')
    set_version(client, [first], 'v1')
    sample(store, 'two', outcome='failed', analysis='checked')
    path1, _ = create_full(client, 'v1')
    path2, _ = create_full(client)
    original = store._advance_full

    def fault(key):
        if path1.endswith(key):
            raise RuntimeError('corrupt task')
        return original(key)

    monkeypatch.setattr(store, '_advance_full', fault)
    store.advance_full_analyses()
    assert client.get(path1).json()['stage'] == 0
    assert client.get(path2).json()['stage'] == 1
    monkeypatch.setattr(store, '_advance_full', original)
    diagnose = full_stages.diagnose

    def after_enqueue(*args):
        diagnose(*args)
        raise sqlite3.OperationalError('database is locked')

    with monkeypatch.context() as patch:
        patch.setattr(full_stages, 'diagnose', after_enqueue)
        store.advance_full_analyses()
        assert not store.jobs()
        assert client.get(path2).json()['status'] == 'running'
    store.advance_full_analyses()
    assert len(store.jobs()) == 2
    store.advance_full_analyses()
    assert len(store.jobs()) == 2


def test_unreadable_queued_item_does_not_block_following_inspections(work):
    from test_inspections import create as create_inspection
    app, store, _, _ = work
    first, second = sample(store), sample(store, 'second')
    create_inspection(TestClient(app), [first, second])
    with store.write() as db:
        db.execute("UPDATE inspection_items SET snapshot='{}' WHERE trace_id=?", (first,))
    assert store.claim_inspection()['trace_id'] == second
    with store.connect() as db:
        failed = db.execute("SELECT status, error FROM inspection_items WHERE trace_id=?", (first,)).fetchone()
    assert failed['status'] == 'failed' and '快照' in failed['error']


async def test_failure_record_survives_brief_outage_without_overwriting_success(tmp_path, monkeypatch):
    from tracelens.workflows import queue as module
    store = Store(tmp_path)
    queue = JobQueue(store, Settings(data_dir=tmp_path))
    jobs = [store.enqueue(sample(store, name, outcome='failed'), 'live') for name in ('one', 'two')]
    claims = [store.claim(), store.claim()]
    time = [0]
    monkeypatch.setattr(module, 'monotonic', lambda: time[0])

    def unavailable(*args):
        raise sqlite3.OperationalError('disk I/O error')

    with monkeypatch.context() as patch:
        patch.setattr(module, 'fail_running', unavailable)
        for item in claims:
            await queue.record_failure('diagnosis', item, 'unexpected failure')
    assert len(queue.pending_failures) == 2
    assert 'business_input' not in str(queue.pending_failures)
    store.update(jobs[1]['id'], status='completed', result={'keep': True})
    time[0] += 11
    await queue.flush_failures()
    assert not queue.pending_failures
    assert store.job(jobs[0]['id'])['status'] == 'failed'
    assert store.job(jobs[1]['id'])['status'] == 'completed'


async def test_shutdown_flushes_early_discovery_segments_and_resumes_at_next_one(work, monkeypatch):
    from test_discovery_windows import long_execution
    from tracelens.workflows.discovery import raw, segments
    from tracelens.workflows.issue_model import ImprovementModel

    app, store, calls, state = work
    monkeypatch.setattr(segments, 'STEP_LIMIT', 12)
    monkeypatch.setattr(raw, 'STEP_LIMIT', 12)
    long_execution(store, 36)
    state['extra_request_reply'] = lambda *_: {'traces': [{'id': 'T1', 'findings': []}]}
    client = TestClient(app)
    path = create(client, DISCOVER, scope())
    task_id = path.split('/')[-1]
    second = asyncio.Event()
    original = ImprovementModel.ask

    async def interrupt(self, *args, **kwargs):
        if len(calls) == 1:
            second.set()
            await asyncio.Event().wait()
        return await original(self, *args, **kwargs)

    queue = JobQueue(store, app.state.settings)
    with monkeypatch.context() as patch:
        patch.setattr(ImprovementModel, 'ask', interrupt)
        await queue.start()
        try:
            await asyncio.wait_for(second.wait(), 5)
        finally:
            await queue.stop()
    assert len(calls) == 1
    restored = JobQueue(Store(app.state.settings.data_dir), app.state.settings)
    await restored.start()
    try:
        await wait_until(lambda: store.improvement_detail(task_id)['status'] == 'completed')
        result, = store.improvement_detail(task_id)['results'].values()
        assert result['usage']['requests'] == len(calls) == 9
        assert '_discovery' not in result and not result.get('retrying')
    finally:
        await restored.stop()
