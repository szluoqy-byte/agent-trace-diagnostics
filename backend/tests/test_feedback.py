"""Compatibility checks for archived single-trace suggestions."""
import json
from uuid import uuid4

from fastapi.testclient import TestClient

from tracelens.storage.sqlite import now

from test_tasks import complete, create, setup


def seed_feedback(store, job_id, *, status='completed', result=None):
    feedback_id, timestamp = uuid4().hex, now()
    with store.connect() as db:
        db.execute('INSERT INTO feedback_runs VALUES (?,?,?,?,?,?,?)',
                   (feedback_id, job_id, status, None, json.dumps(result), timestamp, timestamp))
    return feedback_id


def test_retired_generation_leaves_saved_suggestions_readable(tmp_path):
    app, client, ids = setup(tmp_path, 3)
    store = app.state.store
    task = create(client, ids, start=True, auto_feedback=True)
    complete(store, task)
    report_job, running_job, empty_job = (row['job_id'] for row in store.run_rows(task['run_id']))
    original = store.job(report_job)['result']
    history = {
        'hint_sentence': '增加审批检查',
        'model': 'original-model',
        'official_report': {'fix_suggestion': {'hint_sentence': '增加审批检查'}},
    }
    completed = seed_feedback(store, report_job, result=history)
    waiting = seed_feedback(store, report_job, status='queued')
    running = seed_feedback(store, running_job, status='running')

    with TestClient(app) as started:
        base = f'/api/jobs/{report_job}'
        assert started.post(base + '/feedback').status_code == 410
        assert started.post(base + '/feedback/regenerate', json={'feedback_id': completed}).status_code == 410
        run = f"/api/tasks/{task['task_id']}/runs/{task['run_id']}"
        assert started.post(run + '/actions', json={'action': 'feedback'}).status_code == 410
        view = started.get(base).json()
        assert view['feedback']['id'] == completed and view['result'] == original
        assert started.get(base + '/feedback/export').json() == history['official_report']
        exported = started.get(base + '/export').json()
        assert [(row['id'], row['status']) for row in exported['feedback_history']] == [
            (waiting, 'failed'), (completed, 'completed'),
        ]
        assert '增加审批检查' in started.get(base + '/export?format=md').text
        assert started.get(f'/api/jobs/{running_job}').json()['feedback'] is None
        assert started.get(f'/api/jobs/{empty_job}/feedback/export').status_code == 404
        assert not store.feedback_history(empty_job)
        assert store.feedback_history(running_job)[0]['id'] == running
        assert store.feedback_history(running_job)[0]['status'] == 'failed'
        assert started.get(f"/api/tasks/{task['task_id']}").json()['status'] == 'completed'
        assert started.post(f"/api/tasks/{task['task_id']}/runs", json={}).status_code == 200
