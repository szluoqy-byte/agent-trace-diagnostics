"""Persistent task scopes and analysis rounds; diagnosis artifacts stay in jobs."""
import json
from base64 import b64decode
from functools import partial
import uuid
from pydantic import ValidationError
from tracelens.diagnosis.modes import DEFAULT_MODE
from tracelens.diagnosis.lightweight import needs_explanation
from tracelens.diagnosis.engines.trace import ANALYSIS_KIND as PROCESS_QUALITY
from tracelens.diagnosis.review_policy import review_issue, review_label, valid_review_step
from tracelens.diagnosis.synthesis import review_target
from tracelens.contracts import Review
from tracelens.trajectories.models import LEGACY_SOURCES, Trajectory
from tracelens.trajectories.identity import fingerprint, has_source
from tracelens.storage.trace_identity import matching_source
from tracelens.storage.versions import KEY, VERSION, catalog
from tracelens.storage.business_results import business_snapshot_sql, job_input_sql, outdated_business_sql, with_analysis_business


# Match trajectory_format without decoding large captures or relying on currently installed plugins.
_LEGACY_FORMATS = " ".join(
    f"WHEN json_type(t.data,'$.{key}')='object' THEN '{format_id}'" for key, format_id in LEGACY_SOURCES
)
_TRACE_FORMAT = f"COALESCE(json_extract(t.data,'$.input_format'), CASE {_LEGACY_FORMATS} ELSE 'messages' END)"


def _review_fields(source, prefix):
    # These are the only engine fields used by review_target and root_evidence.
    return ", ".join(f"'{key}', json_extract({source},'{prefix}.{key}')"
                     for key in ('attribution', 'evidence', 'triggers', 'instances', 'root_selection'))


# Keep official outputs, compression views and full message arrays out of task lists.
# The primary report is stored at the top level, unlike other completed engines.
_REVIEW_REPORT = f"""
    json_object({_review_fields('j.result', '$')},
        'comparison', json_extract(j.result,'$.comparison'),
        'attribution_check', json_extract(j.result,'$.attribution_check'),
        'synthesis', json_extract(j.result,'$.synthesis'),
        'engine_runs', json((SELECT json_group_object(key, json_object(
            'status', json_extract(value,'$.status'),
            'report', json_object({_review_fields('value', '$.report')})))
            FROM json_each(j.result,'$.engine_runs'))))
"""
_REVIEW_STEP = """CASE WHEN json_type(j.result,'$.comparison.state')='text'
    THEN json_extract(j.result,'$.synthesis.critical_step') ELSE json_extract(j.result,'$.attribution.critical_step') END"""


# Both the task list and full analysis preview use the same evidence and latest review.
DIAGNOSIS_FIELDS = f"""
    json_extract(j.result,'$.analysis_kind') analysis_kind,
    json_extract(j.result,'$.attribution.critical_step') critical_step,
    json_extract(j.result,'$.attribution.category') category,
    json_extract(j.result,'$.attribution.summary') summary,
    json_extract(v.data,'$.decision') review_status,
    CASE WHEN j.status='completed' AND v.id IS NULL AND (
        json_type(j.result,'$.comparison.state')='text' OR json_type(j.result,'$.attribution')='object')
         THEN {_REVIEW_REPORT} END review_report,
    CASE WHEN j.status='completed' AND v.id IS NULL AND typeof({_REVIEW_STEP})='integer'
               AND {_REVIEW_STEP}>=0 THEN
       CASE WHEN json_type(j.result,'$.input_snapshot.messages')='array'
            THEN json_extract(j.result,'$.input_snapshot.messages[' || {_REVIEW_STEP} || ']')
            ELSE json_extract(t.data,'$.messages[' || {_REVIEW_STEP} || ']') END
    END review_message,
    json_array_length(j.result,'$.input_snapshot.messages') review_count,
    v.data review_data
"""
LATEST_REVIEW = """
    LEFT JOIN reviews v ON v.rowid=(SELECT rowid FROM reviews WHERE job_id=j.id ORDER BY created_at DESC,rowid DESC LIMIT 1)
        AND json_extract(v.data,'$.decision') IS NOT 'reset'
"""


def review_input(db, job_id):
    # Only the evidence exceptions need the full sequence or native execution links.
    row = db.execute("""
        SELECT COALESCE(json_extract(j.result,'$.input_snapshot.messages'),json_extract(t.data,'$.messages')),
               json_extract(t.data,'$.deepagent')
        FROM jobs j JOIN traces t ON t.id=j.trace_id WHERE j.id=?
        """, (job_id,)).fetchone()
    if not row or not row[0]:
        return {}
    return {'messages': json.loads(row[0]), 'deepagent': json.loads(row[1]) if row[1] else None}


SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS analysis_tasks (
 id TEXT PRIMARY KEY, name TEXT, agent TEXT, version TEXT, goal TEXT, prompt_language TEXT NOT NULL DEFAULT 'en', created_at TEXT);
CREATE TABLE IF NOT EXISTS task_traces (
 task_id TEXT REFERENCES analysis_tasks(id), trace_id TEXT REFERENCES traces(id), position INTEGER,
 PRIMARY KEY(task_id,trace_id));
CREATE TABLE IF NOT EXISTS analysis_runs (
 id TEXT PRIMARY KEY, task_id TEXT REFERENCES analysis_tasks(id), number INTEGER,
 config TEXT, auto_feedback INTEGER, created_at TEXT, UNIQUE(task_id,number));
CREATE TABLE IF NOT EXISTS run_items (
 run_id TEXT REFERENCES analysis_runs(id), trace_id TEXT REFERENCES traces(id), position INTEGER, business_input TEXT,
 PRIMARY KEY(run_id,trace_id));
CREATE TABLE IF NOT EXISTS run_attempts (
 run_id TEXT, trace_id TEXT, job_id TEXT UNIQUE REFERENCES jobs(id), attempt INTEGER,
 fresh_cache INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(run_id,trace_id,attempt),
 FOREIGN KEY(run_id,trace_id) REFERENCES run_items(run_id,trace_id));
CREATE TABLE IF NOT EXISTS import_previews (id TEXT PRIMARY KEY, data TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS task_run_order ON analysis_runs(task_id,number DESC);
CREATE INDEX IF NOT EXISTS jobs_trace_created ON jobs(trace_id,created_at DESC);
CREATE INDEX IF NOT EXISTS traces_by_created_at ON traces(created_at DESC,id);
CREATE INDEX IF NOT EXISTS feedback_job_order ON feedback_runs(job_id,created_at DESC);
CREATE INDEX IF NOT EXISTS review_job_order ON reviews(job_id,created_at DESC);
CREATE INDEX IF NOT EXISTS task_membership_by_trace ON task_traces(trace_id,task_id);
CREATE INDEX IF NOT EXISTS jobs_by_trace_status ON jobs(trace_id,status);
DROP INDEX IF EXISTS one_active_job;
"""

TRACE_JOB_ORDER = "j.created_at DESC,j.rowid DESC"
LATEST_TRACE_JOB = f"""SELECT j.id FROM jobs j WHERE j.trace_id=t.id
    ORDER BY (j.status IN ('queued','running')) DESC,{TRACE_JOB_ORDER} LIMIT 1"""
LATEST_TRACE_RESULT = f"""SELECT j.id FROM jobs j
    WHERE j.trace_id=t.id AND j.status='completed' AND j.result IS NOT NULL
    ORDER BY {TRACE_JOB_ORDER} LIMIT 1"""
TRACE_HISTORY_ROWS = """SELECT j.id AS job_id,r.task_id,a.run_id,r.number,j.status,j.created_at,
    j.stage,j.progress,j.error,task.name AS task_name,
    COALESCE(json_extract(r.config,'$.model'),json_extract(j.result,'$.model')) AS model,
    json_extract(r.config,'$.diagnosis_mode') AS diagnosis_mode
    FROM jobs j LEFT JOIN run_attempts a ON a.job_id=j.id
    LEFT JOIN analysis_runs r ON r.id=a.run_id LEFT JOIN analysis_tasks task ON task.id=r.task_id"""


class TaskStore:
    def migrate_tasks(self):
        from tracelens.storage.sqlite import now
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            task_columns = {row['name'] for row in db.execute('PRAGMA table_info(analysis_tasks)')}
            if 'draft_auto_feedback' not in task_columns:
                db.execute('ALTER TABLE analysis_tasks ADD COLUMN draft_auto_feedback INTEGER NOT NULL DEFAULT 0')
            if 'prompt_language' not in task_columns:
                db.execute("ALTER TABLE analysis_tasks ADD COLUMN prompt_language TEXT NOT NULL DEFAULT 'en'")
            if 'diagnosis_mode' not in task_columns:
                db.execute("ALTER TABLE analysis_tasks ADD COLUMN diagnosis_mode TEXT NOT NULL DEFAULT 'trajdebug'")
            if 'model_connection_id' not in task_columns:
                db.execute('ALTER TABLE analysis_tasks ADD COLUMN model_connection_id TEXT')
            if not any(row['name'] == 'fresh_cache' for row in db.execute('PRAGMA table_info(run_attempts)')):
                db.execute('ALTER TABLE run_attempts ADD COLUMN fresh_cache INTEGER NOT NULL DEFAULT 0')
            if db.execute("SELECT 1 FROM workspace_meta WHERE key='task_migration_v1'").fetchone():
                return
            traces = db.execute('SELECT id FROM traces ORDER BY created_at,id').fetchall()
            if traces:
                task_id, stamp = uuid.uuid4().hex, now()
                db.execute('INSERT INTO analysis_tasks (id,name,agent,version,goal,prompt_language,created_at) VALUES (?,?,?,?,?,?,?)',
                           (task_id, '历史轨迹 · 已有数据', '', '', '重构前导入的轨迹与分析结果，原始记录完整保留。', 'en', stamp))
                for i, trace in enumerate(traces):
                    db.execute('INSERT INTO task_traces VALUES (?,?,?)', (task_id, trace['id'], i))
                groups = {t['id']: db.execute('SELECT id,result,created_at FROM jobs WHERE trace_id=? ORDER BY created_at,rowid', (t['id'],)).fetchall() for t in traces}
                count = max((len(g) for g in groups.values()), default=0)
                for index in range(count):
                    run_id = uuid.uuid4().hex
                    attached = [g[index-(count-len(g))] for g in groups.values() if index >= count-len(g)]
                    models = sorted({(json.loads(j['result'] or '{}').get('model') or '') for j in attached} - {''})
                    config = {'legacy': True, 'model': ' / '.join(models) or '历史配置', 'note': '迁移已有诊断；缺失的执行配置不作推断。'}
                    db.execute('INSERT INTO analysis_runs VALUES (?,?,?,?,?,?)',
                               (run_id, task_id, index+1, json.dumps(config, ensure_ascii=False), 0, min(j['created_at'] for j in attached)))
                    for i, trace in enumerate(traces):
                        db.execute('INSERT INTO run_items (run_id,trace_id,position) VALUES (?,?,?)', (run_id, trace['id'], i))
                        group = groups[trace['id']]
                        offset = index-(count-len(group))
                        if offset >= 0:
                            db.execute('INSERT INTO run_attempts (run_id,trace_id,job_id,attempt) VALUES (?,?,?,1)',
                                       (run_id, trace['id'], group[offset]['id']))
            db.execute("INSERT INTO workspace_meta VALUES ('task_migration_v1', '1')")

    def migrate_run_business_inputs(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not any(row['name'] == 'business_input' for row in db.execute('PRAGMA table_info(run_items)')):
                db.execute('ALTER TABLE run_items ADD COLUMN business_input TEXT')
            db.execute(f'''UPDATE run_items AS x SET business_input=COALESCE(
                (SELECT j.business_input FROM run_attempts a JOIN jobs j ON j.id=a.job_id
                 WHERE a.run_id=x.run_id AND a.trace_id=x.trace_id ORDER BY a.attempt DESC LIMIT 1),
                CASE WHEN json_extract(t.data,'$.outcome')!='unknown' THEN {business_snapshot_sql('t.data')} END)
                FROM traces t WHERE t.id=x.trace_id AND x.business_input IS NULL''')

    def task(self, task_id):
        with self.connect() as db:
            return self.row(db.execute('SELECT * FROM analysis_tasks WHERE id=?', (task_id,)).fetchone())

    def freeze_legacy_runs(self, config):
        if not config.get('base_url') or not config.get('model'):
            return
        with self.connect() as db:
            for row in db.execute('SELECT id,config FROM analysis_runs').fetchall():
                old = json.loads(row['config'])
                if old.get('legacy') and (not old.get('base_url') or not old.get('model')):
                    frozen = {**old, **config, 'legacy_model':old.get('model'),
                              'note':'迁移前的配置未完整保留；已有报告以原始记录为准，未运行项使用迁移时保存的系统配置。'}
                    db.execute('UPDATE analysis_runs SET config=? WHERE id=?', (json.dumps(frozen,ensure_ascii=False),row['id']))

    def tasks(self, kind='diagnosis'):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM analysis_tasks t WHERE kind=? OR
                   (?='all' AND NOT EXISTS (SELECT 1 FROM full_children c WHERE c.id=t.id AND c.owned=1))
                   ORDER BY created_at DESC,id""", (kind,kind))]

    def runs(self, task_id, *, latest_only=False):
        with self.connect() as db:
            result = [dict(row) for row in db.execute('''SELECT r.*,
                EXISTS (SELECT 1 FROM task_improvements i WHERE i.run_id=r.id AND i.status IN ('queued','running'))
                    AS improvement_active FROM analysis_runs r WHERE r.task_id=? ORDER BY r.number DESC LIMIT ?''',
                    (task_id, 1 if latest_only else -1))]
        for row in result:
            row['config'] = json.loads(row['config'])
            row.pop('auto_feedback', None)
            row['improvement_active'] = bool(row['improvement_active'])
        return result

    def task_inputs(self, task_id, *, frozen=False):
        with self.connect() as db:
            rows = [self.row(row) for row in db.execute('''SELECT t.*,i.business_input FROM task_traces x
                JOIN traces t ON t.id=x.trace_id LEFT JOIN run_items i ON i.trace_id=x.trace_id
                AND i.run_id=(SELECT id FROM analysis_runs WHERE task_id=x.task_id ORDER BY number DESC LIMIT 1)
                AND ? WHERE x.task_id=? ORDER BY x.position''', (frozen, task_id))]
        inputs = []
        for row in rows:
            business_input = row.pop('business_input')
            inputs.append(with_analysis_business(row, {'business_input': business_input}))
        return inputs

    def run_business_input(self, run_id, trace_id):
        with self.connect() as db:
            return self.row(db.execute('SELECT business_input FROM run_items WHERE run_id=? AND trace_id=?',
                                       (run_id, trace_id)).fetchone())

    def trace_library(self, page, page_size, search, diagnosis, business, input_format, *,
                      created_from=None, created_before=None, selection=False, review="all", agent=None, agent_version=None):
        outdated = outdated_business_sql('current.business_input', 't.data')
        review_filter = ''
        if review != 'all':
            review_filter = f"""AND json_extract(t.data,'$.outcome')='failed'
                AND EXISTS (SELECT 1 FROM jobs saved JOIN reviews v ON v.rowid=(
                    SELECT rowid FROM reviews WHERE job_id=saved.id ORDER BY created_at DESC,rowid DESC LIMIT 1)
                  WHERE saved.id=({LATEST_TRACE_RESULT}) AND json_extract(saved.result,'$.schema_version')=2
                    AND NOT {outdated_business_sql('saved.business_input', 't.data')}
                    AND json_extract(v.data,'$.decision') IN (SELECT value FROM json_each(?)))"""
        query = f"""
        WITH library AS (
            SELECT t.id,t.title,t.created_at,
                json_extract(t.data,'$.dataset') AS dataset,
                json_extract(t.data,'$.source') AS source,
                json_extract(t.data,'$.task_id') AS source_task_id,
                json_extract(t.data,'$.outcome') AS outcome,
                json_extract(t.data,'$.linear_error') AS linear_error,
                json_extract(t.data,'$.agent_identity.name') AS agent_name,
                agent_key({KEY}) AS agent, {VERSION} AS agent_version,
                json_array_length(t.data,'$.messages') AS steps,
                {_TRACE_FORMAT} AS input_format,
                CASE WHEN current.status='completed' AND {outdated} THEN 'outdated'
                     ELSE COALESCE(current.status,'pending') END AS diagnosis
            FROM traces t
            LEFT JOIN jobs current ON current.id=({LATEST_TRACE_JOB}) WHERE 1=1 {review_filter}
        )
        """
        conditions, args = [], []
        if review_filter:
            args.append(json.dumps(['confirmed', 'modified'] if review == 'human' else [review]))
        if search:
            conditions.append('(' + ' OR '.join(f'instr(lower({field}), lower(?))>0'
                              for field in ('title', 'id', 'source', 'dataset', 'source_task_id', 'agent_name')) + ')')
            args.extend([search] * 6)
        if diagnosis == 'active':
            conditions.append("diagnosis IN ('queued','running')")
        for field, value in (('diagnosis', 'all' if diagnosis == 'active' else diagnosis), ('outcome', business), ('input_format', input_format)):
            if value != 'all':
                conditions.append(f'{field}=?')
                args.append(value)
        if agent is not None:
            conditions.append('agent=?')
            args.append(agent)
        if agent_version is not None:
            conditions.append('agent_version=?')
            args.append(agent_version)
        if created_from is not None:
            conditions.append('created_at>=?')
            args.append(created_from)
        if created_before is not None:
            conditions.append('created_at<?')
            args.append(created_before)
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        with self.connect() as db:
            if selection:
                items = db.execute(query + 'SELECT id,title,outcome,input_format,diagnosis,linear_error,agent,agent_name,agent_version FROM library' + where
                                   + ' ORDER BY created_at DESC,id', args)
                return {'items': [{key: row[key] for key in row.keys() if key != 'linear_error' or row[key]} for row in items]}
            db.execute('BEGIN')
            agents = catalog(db)
            total = db.execute(query + 'SELECT COUNT(*) FROM library' + where, args).fetchone()[0]
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            rows = db.execute(query + ', page AS (SELECT * FROM library' + where
                              + ' ORDER BY created_at DESC,id LIMIT ? OFFSET ?)'
                              + f'''SELECT p.*, j.id job_id, json_extract(j.result,'$.schema_version') schema_version,
                {DIAGNOSIS_FIELDS},
                {outdated_business_sql('j.business_input', 't.data')} AS saved_outdated,
                COALESCE(json_extract(t.data,'$.outcome_deviation'),'') AS outcome_deviation,
                COALESCE(json_extract(t.data,'$.business_analysis'),'') AS business_analysis,
                COALESCE(json_extract(t.data,'$.business_revision'),0) AS business_revision,
                (SELECT COUNT(*) FROM task_traces WHERE trace_id=t.id) AS task_count
                FROM page p JOIN traces t ON t.id=p.id
                LEFT JOIN jobs j ON j.id=({LATEST_TRACE_RESULT})
                {LATEST_REVIEW}
                ORDER BY p.created_at DESC,p.id''', [*args, page_size, (page - 1) * page_size])
            items = []
            for raw in rows:
                row = dict(raw)
                # The last completed result stays visible while a newer attempt runs.
                has_result = bool(row['job_id']) and not row.pop('saved_outdated')
                valid = has_result and row['schema_version'] == 2 and row['outcome'] == 'failed'
                decision = row['review_status'] if valid else None
                if valid:
                    self._project_conclusion(db, row)
                else:
                    row.update(critical_step=None, review_status=None)
                for field in ('job_id', 'schema_version', 'analysis_kind', 'review_data', 'review_report',
                              'review_message', 'review_count', 'summary', 'category', 'saved_outdated'):
                    row.pop(field, None)
                items.append({**row, 'has_result': has_result, 'review_decision': decision})
        return {'items': items, 'total': total, 'page': page, 'page_size': page_size, 'pages': pages, 'agents': agents}

    def trace_library_diagnosis(self, trace_id, job_id=None):
        with self.connect() as db:
            db.execute('BEGIN')
            row = db.execute(f"""SELECT ({LATEST_TRACE_JOB}) AS latest_id,({LATEST_TRACE_RESULT}) AS result_id,
                (SELECT COUNT(*) FROM task_traces WHERE trace_id=t.id) AS task_count
                FROM traces t WHERE t.id=?""", (trace_id,)).fetchone()
            if row is None:
                return None
            selected_id = job_id or row['result_id'] or row['latest_id']
            diagnoses = {item['job_id']: dict(item) for item in db.execute(
                TRACE_HISTORY_ROWS + ' WHERE j.trace_id=? AND j.id IN (?,?)',
                (trace_id, row['latest_id'], selected_id))}
            return {'latest':diagnoses.get(row['latest_id']), 'selected':diagnoses.get(selected_id),
                    'current_job_id':row['result_id'] or row['latest_id'], 'task_count':row['task_count']}

    def fill_trace_outcome(self, trace_id, outcome, outcome_deviation=None, expected_revision=None, *,
                           business_analysis=None, expected_business_analysis=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._fill_trace_outcome(db, trace_id, outcome, outcome_deviation, edit_existing=True,
                                     expected_revision=expected_revision, business_analysis=business_analysis,
                                     expected_business_analysis=expected_business_analysis)

    def fill_trace_outcomes(self, trace_ids, outcome, outcome_deviation=None):
        updated, skipped = [], []
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for trace_id in dict.fromkeys(trace_ids):
                try:
                    changed = self._fill_trace_outcome(db, trace_id, outcome, outcome_deviation)
                except (LookupError, ValueError) as exc:
                    skipped.append({'id':trace_id, 'reason':str(exc)})
                else:
                    if changed:
                        updated.append(trace_id)
                    else:
                        skipped.append({'id':trace_id, 'reason':'此轨迹已设置为所选业务结果。'})
        return {'updated_ids':updated, 'skipped':skipped}

    @staticmethod
    def _fill_trace_outcome(db, trace_id, outcome, outcome_deviation=None, *, edit_existing=False,
                            expected_revision=None, business_analysis=None, expected_business_analysis=None, restoring=False):
        row = db.execute('SELECT hash,data FROM traces WHERE id=?', (trace_id,)).fetchone()
        if row is None:
            raise LookupError('轨迹不存在')
        trace = Trajectory.model_validate_json(row['data'])
        if expected_revision is not None and expected_revision != trace.business_revision:
            raise ValueError('业务结果已被修改，请刷新页面后再编辑。')
        if expected_business_analysis is not None and expected_business_analysis != trace.business_analysis:
            raise ValueError('业务结果分析已被修改，请刷新页面后再编辑。')
        if outcome == 'unknown' and trace.outcome != 'unknown' and not restoring:
            raise ValueError('已填写的业务结果不能改回未知。')
        if not edit_existing and trace.outcome == outcome:
            return False
        if not edit_existing and trace.outcome != 'unknown':
            raise ValueError('此轨迹已填写业务结果，请刷新后查看。')
        if outcome == 'failed':
            if trace.business_analysis and (not edit_existing or outcome_deviation is None):
                raise ValueError('该轨迹已有业务结果分析，请单条核对偏差说明后再标记失败。')
            deviation = trace.outcome_deviation if outcome_deviation is None else outcome_deviation
            analysis = ''
            if trace.outcome == outcome:
                return TaskStore._update_outcome_deviation(db, trace_id, trace.outcome_deviation, deviation)
        else:
            deviation = ''
            analysis = trace.business_analysis if business_analysis is None else business_analysis
        if trace.outcome == outcome:
            if analysis == trace.business_analysis:
                return False
            TaskStore._assert_business_editable(db, trace_id)
            # Editing the business team's note alone does not invalidate a TRACE-S assessment.
            db.execute("UPDATE traces SET data=json_set(data,'$.business_analysis',?) WHERE id=?", (analysis, trace_id))
            return True
        TaskStore._assert_business_editable(db, trace_id)
        digest = row['hash']
        if not has_source(trace):
            # Only historical message-only imports still encode the verdict in their hash.
            digest = fingerprint(trace.model_copy(update={'outcome':outcome}))
            if db.execute("""SELECT 1 FROM traces WHERE hash=? AND id!=?
                UNION ALL SELECT 1 FROM trace_import_aliases WHERE hash=? AND trace_id!=? LIMIT 1""",
                          (digest, trace_id, digest, trace_id)).fetchone():
                raise ValueError('相同轨迹已按目标业务结果入库，请在轨迹库核对重复记录。')
            db.execute('INSERT OR IGNORE INTO trace_import_aliases VALUES (?,?)', (row['hash'], trace_id))
        db.execute("""UPDATE traces SET hash=?,data=json_set(data,'$.outcome',?,'$.outcome_deviation',?,'$.business_analysis',?,
                        '$.business_revision',?) WHERE id=?""",
                   (digest, outcome, deviation, analysis, trace.business_revision + 1, trace_id))
        return True

    @staticmethod
    def _assert_business_editable(db, trace_id):
        if db.execute("SELECT 1 FROM jobs WHERE trace_id=? AND status IN ('queued','running') LIMIT 1",
                      (trace_id,)).fetchone():
            raise ValueError('该轨迹正在排队或分析，请在分析结束后修改业务结果。')
        if db.execute("SELECT 1 FROM inspection_items WHERE trace_id=? AND status='running' LIMIT 1",
                      (trace_id,)).fetchone():
            raise ValueError('该轨迹正在进行结果质检，请在质检结束后编辑业务结果。')

    @staticmethod
    def _update_outcome_deviation(db, trace_id, previous, value):
        if previous == value:
            return False
        TaskStore._assert_business_editable(db, trace_id)
        db.execute("""UPDATE traces SET data=json_set(data,'$.outcome_deviation',?,
                '$.business_revision',COALESCE(json_extract(data,'$.business_revision'),0)+1) WHERE id=?""",
                   (value, trace_id))
        return True

    def trace_library_history(self, trace_id, *, latest_only=False):
        with self.connect() as db:
            db.execute('BEGIN')
            if not db.execute('SELECT 1 FROM traces WHERE id=?', (trace_id,)).fetchone():
                return None
            tasks = db.execute('''SELECT t.id,t.name,t.agent,t.version,t.kind FROM task_traces x
                JOIN analysis_tasks t ON t.id=x.task_id WHERE x.trace_id=? ORDER BY t.created_at DESC,t.id''', (trace_id,))
            diagnoses = db.execute(TRACE_HISTORY_ROWS + f'''
                WHERE j.trace_id=? AND (?=0 OR r.id IS NULL OR r.number=(SELECT MAX(number) FROM analysis_runs WHERE task_id=r.task_id))
                AND (?=0 OR a.job_id IS NULL OR a.attempt=(SELECT MAX(attempt) FROM run_attempts
                    WHERE run_id=a.run_id AND trace_id=a.trace_id)) ORDER BY {TRACE_JOB_ORDER}''', (trace_id, latest_only, latest_only))
            return {'tasks': [dict(row) for row in tasks], 'diagnoses': [dict(row) for row in diagnoses]}

    @staticmethod
    def _assert_latest(db, run_id):
        run = db.execute('SELECT * FROM analysis_runs WHERE id=?', (run_id,)).fetchone()
        if not run or db.execute('SELECT MAX(number) FROM analysis_runs WHERE task_id=?', (run['task_id'],)).fetchone()[0] != run['number']:
            raise ValueError('历史分析记录只读，请切换到最新分析')

    def assert_job_writable(self, job_id, db=None):
        if db is None:
            with self.connect() as connection:
                return self.assert_job_writable(job_id, connection)
        if not db.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone():
            raise ValueError('诊断记录已删除，请刷新后重试')
        mapping = db.execute('SELECT * FROM run_attempts WHERE job_id=?', (job_id,)).fetchone()
        if mapping:
            self._assert_latest(db, mapping['run_id'])
            newest = db.execute('SELECT MAX(attempt) FROM run_attempts WHERE run_id=? AND trace_id=?', (mapping['run_id'], mapping['trace_id'])).fetchone()[0]
            if mapping['attempt'] != newest:
                raise ValueError('这是已保留的历史请求，请操作当前最新请求')

    def job_config(self, job_id):
        with self.connect() as db:
            row = db.execute('SELECT r.config FROM analysis_runs r JOIN run_attempts a ON a.run_id=r.id WHERE a.job_id=?', (job_id,)).fetchone()
            if row is None:
                row = db.execute('SELECT config FROM standalone_job_configs WHERE job_id=?', (job_id,)).fetchone()
            return json.loads(row['config']) if row else None

    def runtime_settings(self, defaults, fields):
        """Read persisted workspace runtime settings with safe defaults."""
        with self.connect() as db:
            row = db.execute("SELECT value FROM workspace_meta WHERE key='runtime_settings_v1'").fetchone()
        stored = {}
        if row:
            try:
                value = json.loads(row['value'])
                if isinstance(value, dict):
                    stored = value
            except (TypeError, ValueError):
                pass
        return {key: stored.get(key, getattr(defaults, key)) for key in fields}

    def save_runtime_settings(self, values):
        with self.connect() as db:
            db.execute("INSERT INTO workspace_meta(key,value) VALUES('runtime_settings_v1', ?)"
                       " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(values, ensure_ascii=False),))

    def save_preview(self, data):
        from tracelens.storage.sqlite import now
        token = uuid.uuid4().hex
        archives = {}
        files = []
        for file in data:
            traces = []
            for trace in file["traces"]:
                source = trace.get("gdeclaw")
                archive = source.get("archive") if source else None
                if archive and archive.get("indexed") and archive.get("content_base64"):
                    archives[archive["sha256"]] = archive["content_base64"]
                    trace = {**trace, "gdeclaw": {**source, "archive": {**archive, "content_base64": None}}}
                traces.append(trace)
            files.append({**file, "traces": traces})
        with self.connect() as db:
            db.execute("DELETE FROM import_previews WHERE julianday(created_at)<julianday('now','-1 day')")
            db.execute('INSERT INTO import_previews VALUES (?,?,?)',
                       (token, json.dumps({"files": files, "archives": archives}, ensure_ascii=False), now()))
        return token

    def preview(self, token):
        with self.connect() as db:
            row = db.execute("SELECT data FROM import_previews WHERE id=? AND julianday(created_at)>=julianday('now','-1 day')", (token,)).fetchone()
            if not row:
                return None
            saved = json.loads(row['data'])
            if isinstance(saved, list):
                return saved
            for file in saved["files"]:
                for trace in file["traces"]:
                    archive = (trace.get("gdeclaw") or {}).get("archive")
                    if archive and archive.get("indexed"):
                        archive["content_base64"] = saved["archives"].get(archive["sha256"])
            return saved["files"]

    @staticmethod
    def _insert_trace(db, trace, *, conflicts=None):
        trace_id = TaskStore._store_trace(db, trace, conflicts=conflicts)
        if original := trace.original_file:
            # A later import with the same capture can have a different wrapper or verdict.
            db.execute("""INSERT INTO trace_originals VALUES (?,?,?)
                       ON CONFLICT(trace_id) DO NOTHING""",
                       (trace_id, original.extension, original.content))
        return trace_id

    @staticmethod
    def _store_trace(db, trace, *, conflicts=None):
        from tracelens.storage.sqlite import now
        digest = fingerprint(trace)
        captured = has_source(trace)
        if captured:
            if existing := matching_source(db, digest, trace):
                if trace.outcome != 'unknown' and existing['outcome'] != trace.outcome:
                    if (existing['outcome'] == 'unknown' and trace.outcome == 'failed' and conflicts is not None
                            and db.execute("SELECT json_extract(data,'$.business_analysis') FROM traces WHERE id=?",
                                           (existing['id'],)).fetchone()[0]):
                        conflicts.append(existing['id'])
                    elif existing['outcome'] == 'unknown':
                        TaskStore._fill_trace_outcome(db, existing['id'], trace.outcome, trace.outcome_deviation)
                    elif conflicts is None:
                        raise ValueError('重复轨迹的业务结果与轨迹库不一致，请核对后再创建任务。')
                    else:
                        conflicts.append(existing['id'])
                return existing['id']
        else:
            alias = db.execute("""SELECT a.trace_id FROM trace_import_aliases a
                JOIN trace_sources s ON s.trace_id=a.trace_id WHERE a.hash=? AND s.digest IS NULL""",
                               (digest,)).fetchone()
            if alias:
                return alias['trace_id']
            if trace.outcome == 'unknown':
                labelled = [fingerprint(trace.model_copy(update={'outcome':outcome})) for outcome in ('failed','succeeded')]
                existing = {row['hash'] for row in db.execute(
                    """SELECT t.hash FROM traces t JOIN trace_sources s ON s.trace_id=t.id
                       WHERE t.hash IN (?,?,?) AND s.digest IS NULL""", (digest, *labelled))}
                if len(existing) == 1:
                    # Reuse a legacy trace whose missing outcome was filled in the library.
                    digest = existing.pop()
            if existing := db.execute('SELECT id FROM traces WHERE hash=?', (digest,)).fetchone():
                return existing['id']
        trace_id = uuid.uuid4().hex
        archive = trace.gdeclaw.archive if trace.gdeclaw else None
        exclude = {"gdeclaw": {"archive": {"content_base64"}}} if archive and archive.indexed else None
        db.execute('INSERT INTO traces VALUES (?,?,?,?,?)',
                   (trace_id, digest, trace.title, trace.model_dump_json(exclude=exclude), now()))
        db.execute('INSERT INTO trace_sources VALUES (?,?)', (trace_id, digest if captured else None))
        if archive and archive.indexed:
            if archive.content_base64:
                db.execute('INSERT OR IGNORE INTO gdeclaw_archives VALUES (?,?)',
                           (archive.sha256, b64decode(archive.content_base64)))
            db.execute('INSERT INTO gdeclaw_trace_archives VALUES (?,?)', (trace_id, archive.sha256))
        return trace_id

    def create_task(self, fields, *, traces=None, trace_ids=None, config=None, reject_active=False, db=None):
        from tracelens.storage.sqlite import now
        with self.write(db) as db:
            if trace_ids is None:
                trace_ids_to_use = []
                for trace in traces:
                    trace_id = self._insert_trace(db, trace)
                    if trace.agent_version and trace.agent_version != db.execute(
                            f"SELECT {VERSION} FROM traces t WHERE t.id=?", (trace_id,)).fetchone()[0]:
                        raise ValueError('重复轨迹的 Agent 版本与库中记录不一致，请在轨迹库核对。')
                    if trace.outcome_deviation:
                        saved = db.execute("""SELECT json_extract(data,'$.outcome') AS outcome,
                            COALESCE(json_extract(data,'$.outcome_deviation'),'') AS deviation FROM traces WHERE id=?""",
                                           (trace_id,)).fetchone()
                        if saved['outcome'] != 'failed':
                            raise ValueError('有重复轨迹的业务结果已调整，请在轨迹库核对后重试。')
                        existing = saved['deviation']
                        if existing and existing != trace.outcome_deviation:
                            raise ValueError('有重复轨迹已填写不同的业务结果偏差分析，请在轨迹库中核对后重试。')
                        self._update_outcome_deviation(db, trace_id, existing, trace.outcome_deviation)
                    trace_ids_to_use.append(trace_id)
            else:
                trace_ids_to_use = trace_ids
            ids = list(dict.fromkeys(trace_ids_to_use))
            if trace_ids is not None and len(ids) != db.execute(
                'SELECT COUNT(*) FROM traces WHERE id IN (SELECT value FROM json_each(?))', (json.dumps(ids),)
            ).fetchone()[0]:
                raise ValueError('所选轨迹已删除，请刷新后重试')
            if inspection_id := fields.get('inspection_task_id'):
                self.check_inspection_adoptions(db, inspection_id, ids)
            if reject_active and config is not None:
                active = db.execute("""SELECT COUNT(DISTINCT trace_id) FROM jobs
                    WHERE trace_id IN (SELECT value FROM json_each(?)) AND status IN ('queued','running')""",
                    (json.dumps(ids),)).fetchone()[0]
                if active:
                    raise ValueError(f'所选轨迹中有 {active} 条已在排队或分析，请返回轨迹库调整选择。')
            task_id = uuid.uuid4().hex
            db.execute('''INSERT INTO analysis_tasks
                (id,name,agent,version,goal,prompt_language,created_at,diagnosis_mode,model_connection_id)
                VALUES (?,?,?,?,?,?,?,?,?)''',
                (task_id, *(fields[k] for k in ('name','agent','version','goal','prompt_language')),
                 now(), fields.get('diagnosis_mode', DEFAULT_MODE), fields.get('model_connection_id')))
            for i, trace_id in enumerate(ids):
                db.execute('INSERT INTO task_traces VALUES (?,?,?)', (task_id, trace_id, i))
            run_id = self._start_run(db, task_id, config) if config is not None else None
        return task_id, run_id

    def start_run(self, task_id, config, *, model_connection_id=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            run_id = self._start_run(db, task_id, config)
            if model_connection_id is not None:
                db.execute('UPDATE analysis_tasks SET model_connection_id=? WHERE id=?', (model_connection_id, task_id))
            return run_id

    def _start_run(self, db, task_id, config):
        from tracelens.storage.sqlite import now
        if not db.execute('SELECT 1 FROM analysis_tasks WHERE id=?', (task_id,)).fetchone():
            raise ValueError('分析任务已删除，请刷新后重试')
        active = db.execute("""SELECT 1 FROM run_attempts a JOIN analysis_runs r ON r.id=a.run_id
          JOIN jobs j ON j.id=a.job_id
          WHERE r.task_id=? AND j.status IN ('queued','running')
          UNION ALL SELECT 1 FROM task_improvements i JOIN analysis_runs r ON r.id=i.run_id
          WHERE r.task_id=? AND i.status IN ('queued','running') LIMIT 1""", (task_id, task_id)).fetchone()
        if active:
            raise ValueError('当前任务仍在处理，请完成后再重新分析')
        previous = db.execute('SELECT id,number FROM analysis_runs WHERE task_id=? ORDER BY number DESC LIMIT 1',
                              (task_id,)).fetchone()
        number = previous['number'] + 1 if previous else 1
        run_id = uuid.uuid4().hex
        config = {**config, 'latest_only': True}
        if 'diagnosis_mode' in config:
            db.execute('UPDATE analysis_tasks SET diagnosis_mode=? WHERE id=?', (config['diagnosis_mode'], task_id))
        db.execute('INSERT INTO analysis_runs VALUES (?,?,?,?,?,?)', (run_id, task_id, number, json.dumps(config, ensure_ascii=False), 0, now()))
        db.execute(f'''INSERT INTO run_items (run_id,trace_id,position,business_input)
            SELECT ?,x.trace_id,x.position,COALESCE(i.business_input,{business_snapshot_sql('t.data')})
            FROM task_traces x JOIN traces t ON t.id=x.trace_id
            LEFT JOIN run_items i ON i.run_id=? AND i.trace_id=x.trace_id WHERE x.task_id=?''',
                   (run_id, previous['id'] if previous else None, task_id))
        for row in db.execute('SELECT trace_id FROM run_items WHERE run_id=? ORDER BY position', (run_id,)).fetchall():
            self._enqueue_item(db, run_id, row['trace_id'])
        return run_id

    @staticmethod
    def _insert_job(db, job_id, trace_id, mode, stamp, item):
        if item['linear_error'] and json.loads(item['business_input'])['outcome'] == 'failed':
            raise ValueError(item['linear_error'])
        db.execute("""INSERT INTO jobs(id,trace_id,mode,status,stage,progress,attempts,created_at,updated_at,business_input)
            VALUES (?,?,?,'queued','等待调度',0,0,?,?,?)""",
                   (job_id, trace_id, mode, stamp, stamp, item['business_input']))

    @staticmethod
    def _enqueue_item(db, run_id, trace_id, *, regenerate=False):
        from tracelens.storage.sqlite import now
        latest = db.execute('SELECT j.status,a.attempt,a.fresh_cache FROM run_attempts a JOIN jobs j ON j.id=a.job_id WHERE a.run_id=? AND a.trace_id=? ORDER BY a.attempt DESC LIMIT 1', (run_id, trace_id)).fetchone()
        if latest and latest['status'] != ('completed' if regenerate else 'failed'):
            return None
        job_id, stamp = uuid.uuid4().hex, now()
        item = db.execute(f"""SELECT json_extract(t.data,'$.kind') AS kind, x.business_input IS NULL AS pending,
            {job_input_sql('t.data','x.business_input')} FROM run_items x
            JOIN traces t ON t.id=x.trace_id WHERE x.run_id=? AND x.trace_id=?""", (run_id, trace_id)).fetchone()
        TaskStore._insert_job(db, job_id, trace_id, 'demo' if item['kind']=='demo' else 'live', stamp, item)
        if item['pending']:
            # A pending item from a legacy run may only have been labeled after migration.
            db.execute('UPDATE run_items SET business_input=? WHERE run_id=? AND trace_id=?',
                       (item['business_input'], run_id, trace_id))
        db.execute('INSERT INTO run_attempts (run_id,trace_id,job_id,attempt,fresh_cache) VALUES (?,?,?,?,?)',
                   (run_id, trace_id, job_id, latest['attempt']+1 if latest else 1,
                    int(regenerate or bool(latest and latest['fresh_cache']))))
        return job_id

    def regenerate_attempt(self, job_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.assert_job_writable(job_id, db)
            attempt = db.execute('''SELECT a.run_id,a.trace_id,j.status,j.mode FROM run_attempts a
                JOIN jobs j ON j.id=a.job_id WHERE a.job_id=?''', (job_id,)).fetchone()
            if not attempt or attempt['status'] != 'completed' or attempt['mode'] != 'live':
                raise ValueError('仅已完成的正式轨迹诊断可重新生成')
            return self._enqueue_item(db, attempt['run_id'], attempt['trace_id'], regenerate=True)

    def uses_fresh_diagnosis_cache(self, job_id):
        with self.connect() as db:
            row = db.execute('SELECT fresh_cache FROM run_attempts WHERE job_id=?', (job_id,)).fetchone()
            return bool(row and row['fresh_cache'])

    def enqueue_items(self, run_id, trace_ids, action):
        created = []
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_latest(db, run_id)
            members = {r['trace_id'] for r in db.execute('SELECT trace_id FROM run_items WHERE run_id=?', (run_id,))}
            if not set(trace_ids) <= members:
                raise ValueError('所选轨迹不属于当前分析记录')
            for trace_id in dict.fromkeys(trace_ids):
                latest = db.execute("""SELECT j.status FROM run_attempts a JOIN jobs j ON j.id=a.job_id
                    WHERE a.run_id=? AND a.trace_id=? ORDER BY a.attempt DESC LIMIT 1""", (run_id, trace_id)).fetchone()
                if action=='retry_failed' and (not latest or latest['status']!='failed'):
                    continue
                if action=='pending' and latest:
                    continue
                job_id = self._enqueue_item(db, run_id, trace_id)
                if job_id:
                    created.append(job_id)
        return created

    def batch_review(self, run_id, trace_ids, decision, notes):
        updated, skipped = 0, []
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_latest(db, run_id)
            members = {row['trace_id'] for row in db.execute('SELECT trace_id FROM run_items WHERE run_id=?', (run_id,))}
            if not set(trace_ids) <= members:
                raise LookupError('所选轨迹不属于当前分析记录')
            rows = db.execute("""SELECT x.trace_id, t.title, t.data, j.id AS job_id, j.status, j.result, v.data AS previous_review,
                    json_extract(COALESCE(j.business_input,x.business_input),'$.outcome') AS outcome
                FROM run_items x JOIN traces t ON t.id=x.trace_id
                LEFT JOIN jobs j ON j.id=(SELECT job_id FROM run_attempts WHERE run_id=x.run_id AND trace_id=x.trace_id
                    ORDER BY attempt DESC LIMIT 1)
                LEFT JOIN reviews v ON v.rowid=(SELECT rowid FROM reviews WHERE job_id=j.id ORDER BY created_at DESC,rowid DESC LIMIT 1)
                    AND json_extract(v.data,'$.decision') IS NOT 'reset'
                WHERE x.run_id=? AND x.trace_id IN (SELECT value FROM json_each(?)) ORDER BY x.position""",
                              (run_id, json.dumps(trace_ids)))
            for row in rows:
                previous = json.loads(row['previous_review'] or '{}')
                reason, data = self._batch_review_record(row, decision, notes, previous)
                if reason:
                    skipped.append({'trace_id': row['trace_id'], 'title': row['title'], 'reason': reason})
                    continue
                self._insert_review(db, row['job_id'], data)
                updated += 1
        return {'updated': updated, 'skipped': skipped}

    @staticmethod
    def _batch_review_record(row, decision, notes, previous):
        if row['status'] != 'completed':
            return '尚未完成诊断', None
        report = json.loads(row['result'] or '{}')
        if report.get("analysis_kind") == PROCESS_QUALITY:
            return '过程质量评估不适用关键失败步骤复核', None
        if decision == 'reset':
            if not previous.get('decision'):
                return '已处于系统状态', None
            return None, {'decision': 'reset', 'notes': notes}
        if report.get('schema_version') != 2 or not report.get('attribution'):
            return '缺少可复核的诊断结论', None
        if decision == 'rejected' and previous.get('decision') == 'rejected' and (
            not notes or previous.get('notes') == notes
        ):
            return '已是所选复核状态', None
        if decision == 'confirmed':
            if needs_explanation(report):
                return '根因尚未确认，请逐条补充诊断依据', None
            trace = json.loads(row['data'])
            messages = trace['messages']
            conclusion, algorithm = review_target(report, step_count=len(messages), outcome=row['outcome'])
            if not valid_review_step(conclusion.get('critical_step'), messages, algorithm):
                return '关键步骤需要逐条核对', None
        else:
            conclusion = {'critical_step': None, 'category': '', 'summary': '批量驳回诊断结论。'}
        try:
            data = Review(
                critical_step=conclusion.get('critical_step'), summary=conclusion.get('summary'),
                category=conclusion.get('category') or '', decision=decision, notes=notes,
            ).model_dump()
        except ValidationError:
            return '诊断结论需要逐条核对', None
        if all(previous.get(key) == value for key, value in data.items() if key != 'notes') and (
            not notes or previous.get('notes') == notes
        ):
            return '已是所选复核状态', None
        return None, data

    def run_rows(self, run_id):
        with self.connect() as db:
            # A reanalysis must not mix a list row with evidence from a later update.
            db.execute("BEGIN")
            rows = [dict(r) for r in db.execute(f"""
            SELECT t.id,t.title,t.created_at,x.position,
             json_extract(t.data,'$.dataset') dataset,json_extract(t.data,'$.task_id') task_id,
             json_extract(t.data,'$.source') source,
             json_extract(COALESCE(j.business_input,x.business_input,t.data),'$.outcome') outcome,
             json_extract(t.data,'$.agent_identity.name') agent_name,
             COALESCE(json_extract(t.data,'$.agent_version'),'') agent_version,
             json_extract(t.data,'$.kind') kind,json_array_length(t.data,'$.messages') steps,
             {_TRACE_FORMAT} input_format,
             j.id job_id,COALESCE(j.status,'pending') diagnosis,j.stage,j.progress,j.error,j.updated_at,
             a.attempt attempts,j.mode,json_extract(j.result,'$.schema_version') schema_version,
             json_extract(j.result,'$.algorithm') algorithm,
             {DIAGNOSIS_FIELDS}
            FROM run_items x JOIN traces t ON t.id=x.trace_id
            LEFT JOIN run_attempts a ON a.job_id=(SELECT job_id FROM run_attempts WHERE run_id=x.run_id AND trace_id=x.trace_id ORDER BY attempt DESC LIMIT 1)
            LEFT JOIN jobs j ON j.id=a.job_id
            {LATEST_REVIEW}
            WHERE x.run_id=? ORDER BY x.position
            """, (run_id,))]
            return self._review_rows(db, rows)

    @staticmethod
    def _review_rows(db, rows):
        for row in rows:
            row['attempts'] = row['attempts'] or 0
            row['step_pending_review'] = False
            if row['diagnosis'] == 'completed':
                if row['analysis_kind'] == PROCESS_QUALITY:
                    row['review_status'] = 'not_applicable'
                elif row['outcome'] == 'failed':
                    TaskStore._project_conclusion(db, row)
            for field in ('review_report', 'review_message', 'review_count', 'review_data'):
                row.pop(field, None)
        return rows

    @staticmethod
    def _project_conclusion(db, row):
        issue = None
        if row['review_data']:
            chosen = json.loads(row['review_data'])
        elif row['review_report']:
            report = json.loads(row['review_report'])
            message = json.loads(row['review_message'] or '{}')
            count = row['review_count'] if row['review_count'] is not None else row['steps']
            issue = review_issue(report, step_count=count, content=message.get('content', ''), role=message.get('role'),
                                 load_trace=partial(review_input, db, row['job_id']))
            chosen, _ = review_target(report, step_count=count, outcome=row['outcome'])
            if issue:
                row['review_reason'] = review_label(issue)
            else:
                row['review_status'] = 'waived'
        else:
            chosen = row
            row['review_reason'] = review_label('missing_root')
        if not row['review_data'] and (chosen.get('critical_step') is None or issue == 'missing_step'):
            row['review_status'] = 'not_applicable'
            row.pop('review_reason', None)
        row.update({key: chosen.get(key) for key in ('critical_step', 'category', 'summary')})

    def item_attempts(self, run_id, trace_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT j.id,j.status,j.stage,j.error,j.created_at,a.attempt FROM run_attempts a JOIN jobs j ON j.id=a.job_id WHERE a.run_id=? AND a.trace_id=? ORDER BY a.attempt DESC', (run_id, trace_id))]
