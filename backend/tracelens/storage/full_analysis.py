"""Durable four-stage analysis. A transition and its child enqueues commit together."""

import json
import uuid
from collections import Counter

from tracelens.observability import log_exception
from tracelens.storage import full_stages as stages
from tracelens.storage.recovery import busy

SCHEMA = """
CREATE TABLE IF NOT EXISTS full_analyses(
    id TEXT PRIMARY KEY REFERENCES analysis_tasks(id) ON DELETE CASCADE,
    agent TEXT NOT NULL, version TEXT NOT NULL, status TEXT NOT NULL, config TEXT NOT NULL, state TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS full_active ON full_analyses(agent,version) WHERE status IN ('running','waiting');
CREATE TABLE IF NOT EXISTS full_children(
    id TEXT NOT NULL REFERENCES analysis_tasks(id) ON DELETE CASCADE,
    parent_id TEXT NOT NULL REFERENCES full_analyses(id) ON DELETE CASCADE,
    owned INTEGER NOT NULL, PRIMARY KEY(id,parent_id));
CREATE TABLE IF NOT EXISTS full_adoptions(
    parent_id TEXT NOT NULL REFERENCES full_analyses(id) ON DELETE CASCADE,
    review_id TEXT PRIMARY KEY REFERENCES inspection_reviews(id) ON DELETE CASCADE,
    undone INTEGER NOT NULL DEFAULT 0);
"""


def _active(db, key, version):
    return db.execute("""SELECT id FROM full_analyses WHERE agent=? AND version=?
        AND status IN ('running','waiting')""", (key, version)).fetchone()


def _read(db, task_id):
    row = db.execute('SELECT config,state FROM full_analyses WHERE id=?', (task_id,)).fetchone()
    if not row:
        raise LookupError('完整分析不存在。')
    return json.loads(row['state']), json.loads(row['config'])


def _save(db, state):
    db.execute('UPDATE full_analyses SET status=?,state=? WHERE id=?',
               (state['status'], json.dumps(state, ensure_ascii=False), state['id']))


class ScopeChanged(ValueError):
    """A new version-wide run is required to reconcile different membership."""


def _members(db, state):
    ids = stages.members(db, state['agent'], state['agent_version'])
    frozen = [r[0] for r in db.execute('SELECT trace_id FROM task_traces WHERE task_id=? ORDER BY position',
                                       (state['id'],))]
    if ids != frozen:
        raise ScopeChanged('此版本的轨迹范围已变化。请按当前版本重新发起完整分析，已有有效结果可复用。')
    return ids


def _progress(db, step):
    children = [ref for ref in step['children'] if not ref['reused']]
    if not children:
        return False
    ids = json.dumps([ref['id'] for ref in children])
    if step['key'] == 'inspection':
        rows = db.execute("""SELECT status,error FROM inspection_items
            WHERE task_id IN (SELECT value FROM json_each(?))""", (ids,))
    elif step['key'] == 'diagnosis':
        rows = db.execute("""SELECT j.status,j.error FROM run_items i JOIN jobs j ON j.id=(
            SELECT job_id FROM run_attempts WHERE run_id=i.run_id AND trace_id=i.trace_id ORDER BY attempt DESC LIMIT 1)
            WHERE i.run_id IN (SELECT value FROM json_each(?))""", (json.dumps([c['run_id'] for c in children]),))
    else:
        rows = db.execute("""SELECT status,COALESCE(error,
            (SELECT json_extract(value,'$.error') FROM json_each(results)
            WHERE json_extract(value,'$.error') IS NOT NULL LIMIT 1)) error
            FROM task_improvements WHERE id IN (SELECT value FROM json_each(?))""",
                          (ids,))
    rows = list(rows)
    counts = Counter(r['status'] for r in rows)
    if (len(rows) < step['total']
            or set(counts) - {'running', 'queued', 'failed', 'completed', 'partial', 'skipped'}):
        raise ScopeChanged('阶段记录缺失或状态异常。请检查子任务后重新发起完整分析。')
    if step['key'] == 'inspection':
        step['total'] = len(rows) - counts['skipped']
        step['skipped'] = step['input_count'] - step['total']
    step.update(completed=counts['completed'], failed=counts['failed'] + counts['partial'])
    if step['failed']:
        step['last_error'] = next((r['error'] for r in rows if r['error']), '请查看阶段详情。')
    return bool(counts['running'] + counts['queued'])


def _start(store, db, state, config, step):
    ids = _members(db, state)
    index = state['stage']
    step.update(status='running', total=0, skipped=0, reused=0, completed=0, failed=0, children=[])
    name = state['name'][:85] + ' · ' + stages.LABELS[index]
    if index == 0:
        stages.inspect(store, db, state, step, name, config, ids)
    elif index == 1:
        stages.diagnose(store, db, state, step, name, config, ids)
    else:
        base = {k: v for k, v in config.items() if k not in ('engine', 'upstream_commit')}
        if index == 2:
            stages.mine(store, db, state, step, name, base)
        else:
            stages.advise(store, db, state, step, name, base)


def _continue(store, db, state, *, adopt=True, issue_keys=None):
    step = state['steps'][state['stage']]
    if step['status'] != 'skipped':
        if state['stage'] == 0:
            stages.write_results(store, db, state, step, adopt)
        elif state['stage'] == 1:
            # Pin the attempts in this report before a child task can be reanalysed.
            step['jobs'] = stages.diagnosis_jobs(db, state['id'], step)
            step.pop('reused_jobs', None)
        elif state['stage'] == 2:
            keys = [issue['issue_key'] for issue in state['issues']]
            if issue_keys is None:
                issue_keys = keys[:stages.ADVICE_LIMIT]
            if len(issue_keys) > stages.ADVICE_LIMIT or not set(issue_keys).issubset(keys):
                raise ValueError('请从本次挖掘结果中选择问题。')
            state['selected'] = list(dict.fromkeys(issue_keys))
        step['status'] = 'completed'
    state['stage'] += 1
    state['status'] = 'completed' if state['stage'] == len(stages.STAGES) else 'running'


def _finish(store, db, state, step):
    if step['failed'] and not step['completed'] and (not step['reused'] or step['key'] == 'improvement'):
        state.update(status='failed', error=step['last_error'])
        step.update(status='failed')
        return
    _members(db, state)
    if step['key'] == 'inspection' and not step['total']:
        step.update(status='skipped', note='全部轨迹已有业务分析，沿用原记录。')
    if step['key'] == 'discovery' and step['children']:
        origin = step['children'][0]['id']
        if stages.releases.current_id(db, state['agent'], state['agent_version']) != origin:
            raise ScopeChanged('挖掘证据已变化，结果未生效。请重新发起完整分析。')
        state['issues'] = stages.issues(db, origin)
    if step['key'] == 'improvement':
        state['suggestions'] = stages.recommendations(db, state, step)
    if (step['key'] in state['pauses'] and step['status'] != 'skipped'
            and (step['key'] != 'discovery' or state['issues'])):
        state['status'] = step['status'] = 'waiting'
    else:
        _continue(store, db, state)


class FullAnalysisStore:
    def migrate_full_analysis(self):
        with self.connect() as db:
            db.executescript(SCHEMA)

    def preview_full(self, agent, version):
        with self.connect() as db:
            db.execute('BEGIN')
            _, preview = stages.inputs(db, agent, version)
            active = _active(db, agent, version)
            return {**preview, 'active_id': active[0] if active else None}

    def create_full(self, agent, version, revision, name, pauses, config):
        from tracelens.storage.sqlite import now
        task_id = uuid.uuid4().hex
        with self.write() as db:
            if _active(db, agent, version):
                raise ValueError('此版本已有完整分析正在执行或等待确认，请打开已有任务。')
            items, preview = stages.inputs(db, agent, version)
            if preview['revision'] != revision:
                raise ValueError('轨迹或业务记录已更改，请刷新后确认分析范围。')
            ids = [item['trace_id'] for item in items]
            if db.execute("""SELECT 1 FROM (SELECT trace_id,status FROM jobs UNION ALL
                SELECT trace_id,status FROM inspection_items) WHERE status IN ('queued','running')
                AND trace_id IN (SELECT value FROM json_each(?)) LIMIT 1""", (json.dumps(ids),)).fetchone():
                raise ValueError('此版本仍有正在执行的质检或诊断，请在完成后启动。')
            if stages.releases.activity(db, agent, version).get('active_id'):
                raise ValueError('该版本正在挖掘，请完成后启动。')
            name = name.strip() or f"{preview['agent_name']} · {version or '未标版本'} · 完整分析"[:100]
            state = dict(**preview, id=task_id, name=name, pauses=sorted(set(pauses)), stage=0,
                         model=config['model'], diagnosis_mode=config['diagnosis_mode'], status='running',
                         steps=[dict(key=k, status='pending', children=[]) for k in stages.STAGES],
                         issues=[], suggestions=[], selected=[], advice_limit=stages.ADVICE_LIMIT)
            state.pop('revision')
            db.execute("""INSERT INTO analysis_tasks
                (id,name,kind,agent,version,goal,prompt_language,created_at,diagnosis_mode,model_connection_id)
                VALUES (?,?,'full',?,?,'',?,?,?,?)""", (task_id, name, preview['agent_name'], version,
                config['prompt_language'], now(), config['diagnosis_mode'], config.get('model_connection_id')))
            db.executemany('INSERT INTO task_traces VALUES (?,?,?)',
                           [(task_id, trace_id, index) for index, trace_id in enumerate(ids)])
            db.execute("INSERT INTO full_analyses VALUES (?,?,?,'running',?,?)",
                       (task_id, agent, version, json.dumps(config), json.dumps(state)))
            _start(self, db, state, config, state['steps'][0])
            _save(db, state)
        return task_id

    def advance_full_analyses(self):
        with self.connect() as db:
            tasks = list(db.execute("SELECT id,state FROM full_analyses WHERE status='running'"))
            for row in tasks:
                try:
                    state = json.loads(row['state'])
                    step = state['steps'][state['stage']]
                    try:
                        if step['status'] == 'running' and _progress(db, step):
                            continue
                    except ScopeChanged:
                        pass  # Recheck under the write lock before marking the stage.
                    self._advance_full(row['id'])
                except Exception as exc:
                    # One broken run must not starve other versions on every poll.
                    log_exception('analysis.poll_failed', exc, task_id=row['id'])

    def _advance_full(self, task_id):
        # Repeat the readiness check under the same lock as the enqueue.
        with self.write() as db:
            if not db.execute("SELECT 1 FROM full_analyses WHERE id=? AND status='running'", (task_id,)).fetchone():
                return
            state, config = _read(db, task_id)
            step = state['steps'][state['stage']]
            db.execute('SAVEPOINT transition')
            try:
                if step['status'] == 'pending':
                    _start(self, db, state, config, step)
                elif not _progress(db, step):
                    _finish(self, db, state, step)
                else:
                    return
            except Exception as exc:
                if busy(exc):
                    raise  # Roll back the complete transition and recheck on the next poll.
                db.execute('ROLLBACK TO transition')
                state, _ = _read(db, task_id)
                state['restart_required'] = isinstance(exc, ScopeChanged)
                state.update(status='failed', error=str(exc) if isinstance(exc, ValueError)
                             else '阶段调度失败，请检查服务日志后重试。')
                if not isinstance(exc, ValueError):
                    log_exception('analysis.advance_failed', exc, task_id=task_id)
            _save(db, state)

    def full_summaries(self):
        with self.connect() as db:
            result = {}
            for row in db.execute("""SELECT id,status,json_extract(state,'$.count') input_count,
                json_extract(state,'$.stage') stage,json_array_length(state,'$.issues') issues,
                json_array_length(state,'$.suggestions') suggestions FROM full_analyses"""):
                result[row['id']] = dict(row, counts={}, runs=[])
            return result

    def full_detail(self, task_id):
        with self.connect() as db:
            db.execute('BEGIN')
            state, config = _read(db, task_id)
            for key in ('jobs', 'reused_jobs'):
                state['steps'][1].pop(key, None)
            reused = {ref['id']: ref for step in state['steps'] if len(step['children']) > 1
                      for ref in step['children'] if ref['reused']}
            if reused:
                for row in db.execute('SELECT id,name FROM analysis_tasks WHERE id IN (SELECT value FROM json_each(?))',
                                      (json.dumps(list(reused)),)):
                    reused[row['id']]['name'] = row['name']
            state.update(prompt_language=config['prompt_language'], model_connection_id=config.get('model_connection_id'))
            if state['status'] in ('running', 'waiting'):
                step = state['steps'][state['stage']]
                if step['status'] in ('running', 'waiting'):
                    try:
                        _progress(db, step)
                    except ScopeChanged as exc:
                        state.update(status='failed', restart_required=True, error=str(exc))
                if step['status'] == 'waiting' and step['key'] == 'inspection':
                    state['assessments'] = list(stages.assessments(db, step))
                    step['eligible'] = sum(item['status'] == 'eligible' for item in state['assessments'])
            if state['status'] == 'failed':
                state['steps'][state['stage']]['status'] = 'failed'
            state['adoptions'] = [{k: row[k] for k in ('trace_id', 'title', 'accepted', 'analysis', 'undone', 'current')}
                                  for row in stages.adoptions(db, task_id)]
            return state

    def full_stage_rows(self, task_id, stage, page, page_size):
        with self.connect() as db:
            db.execute('BEGIN')
            state, _ = _read(db, task_id)
            step = state['steps'][stages.STAGES.index(stage)]
            offset = (page - 1) * page_size
            if stage == 'diagnosis':
                return stages.diagnosis_page(self, db, state, step, page_size, offset)
            children = [child['id'] for child in step['children']]
            total = db.execute("""SELECT COUNT(*) FROM inspection_items WHERE status!='skipped'
                AND task_id IN (SELECT value FROM json_each(?))""", (json.dumps(children),)).fetchone()[0]
            return dict(items=list(stages.assessments(db, step, page=(page_size, offset))), total=total)

    def resume_full(self, task_id, stage, adopt, issue_keys):
        with self.write() as db:
            state, _ = _read(db, task_id)
            if state['status'] != 'waiting' or stages.STAGES[state['stage']] != stage:
                raise ValueError('任务已继续或当前阶段已变化，请刷新。')
            try:
                _members(db, state)
            except ScopeChanged as exc:
                # Release the active lock instead of leaving an impossible-to-resume pause.
                state.update(status='failed', restart_required=True, error=str(exc))
            else:
                _continue(self, db, state, adopt=adopt, issue_keys=issue_keys)
            _save(db, state)

    def retry_full(self, task_id):
        with self.write() as db:
            state, _ = _read(db, task_id)
            if state.get('restart_required'):
                raise ValueError('请按当前版本重新发起完整分析。')
            if state['status'] != 'failed' or _active(db, state['agent'], state['agent_version']):
                raise ValueError('当前无法重试，请检查是否已有运行中的完整分析。')
            _members(db, state)
            step = state['steps'][state['stage']]
            if step['status'] == 'failed':
                for child in step['children']:
                    if child['reused']:
                        continue
                    if step['key'] == 'inspection':
                        db.execute("""UPDATE inspection_items SET status='queued',error=NULL
                            WHERE task_id=? AND status='failed'""", (child['id'],))
                    elif step['key'] == 'diagnosis':
                        for row in db.execute('SELECT trace_id FROM run_items WHERE run_id=?', (child['run_id'],)):
                            self._enqueue_item(db, child['run_id'], row[0])
                    else:
                        self.retry_improvement(child['id'], db=db)
                step.update(status='running', failed=0)
                step.pop('last_error', None)
            state.update(status='running')
            state.pop('error', None)
            _save(db, state)

    def undo_full(self, task_id, trace_id):
        with self.write() as db:
            state, _ = _read(db, task_id)
            if state['status'] in ('running', 'waiting'):
                raise ValueError('请在任务结束后撤销。')
            stages.undo(self, db, task_id, trace_id)
            if state['status'] == 'failed':
                state.update(restart_required=True, error='已撤销采纳，请按最新业务记录重新分析。')
                _save(db, state)
