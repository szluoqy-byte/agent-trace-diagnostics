"""Persist terminal states under the same lock used by claims and full-stage transitions."""

from tracelens.storage import full_analysis, full_stages, tasks
from tracelens.storage.recovery import TABLES


def cancelled_items(store, keys):
    """The API and the worker that owns a workspace may be in different processes."""
    with store.connect() as db:
        stopped = set()
        for operation, item_id in keys:
            row = db.execute(f'SELECT status FROM {TABLES[operation]} WHERE id=?', (item_id,)).fetchone()
            if not row or row[0] == 'cancelled':
                stopped.add((operation, item_id))
        return stopped


def _parent(db, task_id):
    row = db.execute("""SELECT c.parent_id FROM full_children c JOIN full_analyses f ON f.id=c.parent_id
        JOIN json_each(f.state,'$.steps[' || json_extract(f.state,'$.stage') || '].children') child
        WHERE c.id=? AND c.owned=1 AND f.status IN ('running','waiting')
        AND json_extract(child.value,'$.id')=c.id""", (task_id,)).fetchone()
    return row[0] if row else None


def with_parent(store, detail):
    if detail['status'] in ('running', 'queued'):
        with store.connect() as db:
            if parent := _parent(db, detail['id']):
                detail['full_parent_id'] = parent
    return detail


def _stop(db, kind, task_id, run_id=None):
    from tracelens.storage.sqlite import now
    if kind == 'diagnosis':
        return db.execute("""UPDATE jobs SET status='cancelled',stage='已终止',updated_at=?,error=NULL
            WHERE id IN (SELECT job_id FROM run_attempts WHERE run_id=?) AND status IN ('running','queued')""",
                          (now(), run_id)).rowcount
    if kind == 'inspection':
        return db.execute("""UPDATE inspection_items SET status='cancelled',error=NULL
            WHERE task_id=? AND status IN ('running','queued')""", (task_id,)).rowcount
    if kind in ('improvement', 'discovery'):
        return db.execute("""UPDATE task_improvements SET status='cancelled',error=NULL
            WHERE id=? AND status IN ('running','queued')""", (task_id,)).rowcount
    raise ValueError('该任务不支持终止。')


def _stop_full(db, task_id):
    state, _ = full_analysis._read(db, task_id)
    if state['status'] == 'cancelled':
        return
    if state['status'] not in ('running', 'waiting'):
        raise ValueError('任务已结束，请刷新查看结果。')
    step = state['steps'][state['stage']]
    if step['status'] == 'running':
        full_analysis._progress(db, step)
    count = 0
    for child in step['children']:
        if not child['reused']:
            count += _stop(db, step['key'], child['id'], child.get('run_id'))
    if step['key'] == 'diagnosis' and step['children']:
        step['jobs'] = full_stages.diagnosis_jobs(db, task_id, step)
        step.pop('reused_jobs', None)
    if step['key'] == 'improvement':
        state['suggestions'] = full_stages.recommendations(db, state, step)
    if step['status'] != 'skipped':
        step.update(status='cancelled', cancelled=count, note='已终止，保留已完成的结果。')
    for pending in state['steps'][state['stage'] + 1:]:
        pending.update(status='skipped', note='完整分析已终止，未执行。')
    state['status'] = 'cancelled'
    full_analysis._save(db, state)


def _already_stopped(db, kind, task_id, run_id):
    if kind == 'diagnosis':
        return tasks.run_cancelled(db, run_id)
    if kind == 'inspection':
        return db.execute("SELECT 1 FROM inspection_items WHERE task_id=? AND status='cancelled' LIMIT 1",
                          (task_id,)).fetchone()
    return db.execute("SELECT 1 FROM task_improvements WHERE id=? AND status='cancelled'", (task_id,)).fetchone()


def cancel_task(store, task_id, run_id=None):
    with store.write() as db:
        row = db.execute('SELECT kind FROM analysis_tasks WHERE id=?', (task_id,)).fetchone()
        if not row:
            raise LookupError('任务不存在。')
        kind = row[0]
        if kind == 'full':
            _stop_full(db, task_id)
        else:
            if _parent(db, task_id):
                raise ValueError('此阶段由完整分析调度，请从完整分析任务终止。')
            if kind == 'diagnosis':
                latest = db.execute('SELECT id FROM analysis_runs WHERE task_id=? ORDER BY number DESC LIMIT 1',
                                    (task_id,)).fetchone()
                if not latest:
                    raise ValueError('草稿尚未启动。')
                if run_id is not None and run_id != latest[0]:
                    raise ValueError('分析轮次已变化，请刷新后重试。')
                run_id = latest[0]
            if not _stop(db, kind, task_id, run_id) and not _already_stopped(db, kind, task_id, run_id):
                raise ValueError('任务未启动或已结束，请刷新查看结果。')
    return {'id': task_id, 'status': 'cancelled'}
