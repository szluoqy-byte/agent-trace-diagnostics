"""Independent inspections share library membership, never diagnosis jobs or reviews."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
import uuid

from tracelens.diagnosis import inspection
from tracelens.quality.standards import agent_key, standard_for
from tracelens.storage.business_results import outdated_business_sql
from tracelens.storage.recovery import unreadable
from tracelens.storage.tasks import LATEST_TRACE_JOB, _TRACE_FORMAT
from tracelens.storage.versions import task_versions


ENGINE_UNAVAILABLE = '原质检引擎版本不可用，请使用「复制任务」按当前版本重新质检。'


def _config_error(config):
    if config.get('engine') != inspection.ENGINE_VERSION:
        return ENGINE_UNAVAILABLE
    # Never let an incomplete historical snapshot fall back to today's default.
    if not config.get('base_url') or not config.get('model'):
        return '原质检模型配置不完整，请使用「复制任务」重新质检。'
    return None


SCHEMA = """
CREATE TABLE IF NOT EXISTS inspection_tasks (
    id TEXT PRIMARY KEY REFERENCES analysis_tasks(id) ON DELETE CASCADE,
    revision TEXT NOT NULL, config TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inspection_items (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES inspection_tasks(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL REFERENCES traces(id), snapshot TEXT NOT NULL,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
    result TEXT, input_snapshot TEXT, verdict TEXT, UNIQUE(task_id, trace_id));
CREATE INDEX IF NOT EXISTS inspection_queue ON inspection_items(status);
CREATE INDEX IF NOT EXISTS inspection_trace ON inspection_items(trace_id,status);
CREATE TABLE IF NOT EXISTS inspection_reviews (
    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES inspection_items(id) ON DELETE CASCADE,
    decision TEXT NOT NULL, notes TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS inspection_review_history ON inspection_reviews(item_id);
CREATE TABLE IF NOT EXISTS inspection_adoptions (
    review_id TEXT PRIMARY KEY REFERENCES inspection_reviews(id) ON DELETE CASCADE,
    outcome TEXT NOT NULL, analysis TEXT NOT NULL, business_revision INTEGER NOT NULL);
"""

BUSINESS = """json_extract(t.data,'$.outcome') AS outcome,
    COALESCE(json_extract(t.data,'$.business_revision'),0) AS business_revision,
    COALESCE(json_extract(t.data,'$.outcome_deviation'),'') AS outcome_deviation,
    COALESCE(json_extract(t.data,'$.business_analysis'),'') AS business_analysis"""
DIAGNOSIS = f"COALESCE((SELECT status FROM jobs WHERE id=({LATEST_TRACE_JOB})),'pending') AS diagnosis"
LATEST_REVIEW = """LEFT JOIN inspection_reviews v ON v.rowid=(
    SELECT rowid FROM inspection_reviews WHERE item_id=i.id ORDER BY rowid DESC LIMIT 1)
    AND v.decision!='reset'"""
ADOPTION_FIELDS = """a.outcome accepted_outcome,a.analysis accepted_analysis,a.business_revision accepted_revision"""


def _review(row, trace_id):
    review = {'id': row['review_id'], 'trace_id': trace_id, 'decision': row['decision'],
              'notes': row['notes'], 'created_at': row['created_at']}
    if row['accepted_outcome']:
        review['adoption'] = {'outcome': row['accepted_outcome'], 'analysis': row['accepted_analysis'],
                              'business_revision': row['accepted_revision']}
    return review


def inspection_business(snapshot):
    """Restore exactly the criteria chosen at creation, even after reclassification."""
    failed = snapshot['outcome'] == 'failed'
    return {'outcome': snapshot['outcome'], 'business_revision': snapshot['business_revision'],
            'outcome_deviation': snapshot['business_analysis'] if failed else '',
            'business_analysis': '' if failed else snapshot['business_analysis']}


def _analysis(row):
    # Also check both fields on legacy records, including whitespace-only values.
    return row['outcome_deviation'].strip() or row['business_analysis'].strip()


def _skip_assessed(db, row, reason):
    analysis = _analysis(row)
    if not analysis:
        return False
    # Preserve the original scope and retain the later reason for exclusion.
    db.execute("""UPDATE inspection_items SET status='skipped',error=NULL,
        snapshot=json_set(snapshot,'$.skipped',json('true'),'$.skip_reason',?,'$.skipped_business_analysis',?)
        WHERE id=?""", (reason, analysis, row['id']))
    return True


def _scope(db, trace_ids, allow_demo):
    ids = list(dict.fromkeys(trace_ids))
    rows = db.execute(f"""SELECT t.id trace_id,t.title,{_TRACE_FORMAT} input_format,
        json_extract(t.data,'$.kind') kind,json_extract(t.data,'$.agent_identity.name') agent_name,
        json_extract(t.data,'$.agent_identity.key') identity_key,
        COALESCE(json_extract(t.data,'$.agent_version'),'') agent_version,
        COALESCE(json_extract(t.data,'$.linear_error'),'') linear_error,{BUSINESS},{DIAGNOSIS}
        FROM json_each(?) s JOIN traces t ON t.id=s.value ORDER BY s.key""", (json.dumps(ids),))
    items = []
    for row in rows:
        analysis = _analysis(row)
        item = {**row, 'business_analysis': analysis, 'skipped': bool(analysis),
                'skip_reason': '已有业务结果分析' if analysis else ''}
        item.pop('outcome_deviation')
        if not item['agent_version']:
            item.pop('agent_version')
        key = agent_key({'key': item.pop('identity_key')})
        if not analysis and key != 'unknown':
            item['standard_agent'] = key
            rule = standard_for(db, key)
            if rule['standard']:
                item.update(acceptance_standard=rule['standard'], standard_revision=rule['revision'])
        items.append(item)
    if not 1 <= len(items) <= 500 or len(items) != len(ids):
        raise ValueError('请选择 1 至 500 条仍在轨迹库中的轨迹。')
    if not allow_demo and any(item['kind'] == 'demo' for item in items):
        raise ValueError('历史合成轨迹仅供查看，请重新选择。')
    # A diagnosis starting or finishing cannot change inspection inputs.
    frozen = [{k: v for k, v in item.items() if k != 'diagnosis'} for item in items]
    revision = sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    skipped = sum(item['skipped'] for item in items)
    return {'revision': revision, 'items': items, 'skipped': skipped, 'included': len(items) - skipped}


def _summary(rows):
    counts = Counter(row['status'] for row in rows)
    counts.update(row['verdict'] for row in rows if row['verdict'])
    counts.update(row['decision'] for row in rows if row['decision'])
    for row in rows:
        if row['suggestion']:
            counts['assessed'] += 1
            counts['conflicts' if row['conflict'] else 'suggested_' + row['suggestion']] += 1
            if not row['decision'] and not row['outdated']:
                counts['review_pending'] += 1
                if not row['conflict'] and row['suggestion'] != 'unknown':
                    counts['ready_to_adopt'] += 1
        elif row['verdict'] in ('risk', 'insufficient') and not row['decision']:
            counts['review_pending'] += 1
    counts['adopted'] += counts['modified']
    counts.update(total=len(rows), included=len(rows) - counts['skipped'],
                  reviewed=counts['confirmed'] + counts['rejected'] + counts['adopted'] + counts['deferred'])
    if counts['draft']:
        status = 'draft'
    elif counts['running'] or counts['queued']:
        status = 'queued' if counts['queued'] == counts['included'] else 'running'
    elif counts['cancelled']:
        status = 'cancelled'
    elif counts['failed']:
        status = 'partial' if counts['completed'] else 'failed'
    else:
        status = 'completed'
    agents = dict.fromkeys(r['agent_name'] for r in rows if r['agent_name'])
    keys = ('draft', 'queued', 'running', 'failed', 'cancelled', 'completed', 'total', 'included', 'skipped', 'reviewed', 'review_pending',
            'confirmed', 'rejected', 'risk', 'clear', 'insufficient', 'assessed', 'suggested_succeeded',
            'suggested_failed', 'suggested_unknown', 'conflicts', 'ready_to_adopt', 'adopted', 'modified', 'deferred')
    return {'counts': {k: counts[k] for k in keys}, 'status': status, 'input_count': len(rows),
            'agent_names': ' '.join(agents), 'agent_count': len(agents), 'agent_versions': task_versions(rows), 'runs': []}


class InspectionStore:
    def migrate_inspections(self):
        with self.connect() as db:
            db.executescript(SCHEMA)

    def inspection_preview(self, trace_ids, *, allow_demo=False):
        with self.connect() as db:
            return _scope(db, trace_ids, allow_demo)

    def create_inspection(self, name, trace_ids, revision, load_config, *, start, allow_demo=False, db=None):
        from tracelens.storage.sqlite import now
        task_id = uuid.uuid4().hex
        with self.write(db) as db:
            scope = _scope(db, trace_ids, allow_demo)
            if scope['revision'] != revision:
                raise ValueError('轨迹或业务分析已更新，请刷新质检范围后重新确认。')
            if not scope['included']:
                raise ValueError('所选轨迹均已有业务结果分析，无需结果质检。')
            config = load_config()
            db.execute("""INSERT INTO analysis_tasks
                (id,name,kind,agent,version,goal,prompt_language,created_at,model_connection_id)
                VALUES (?,?,'inspection','','','',?,?,?)""",
                       (task_id, name, config['prompt_language'], now(), config.get('model_connection_id')))
            db.execute("INSERT INTO inspection_tasks VALUES (?,?,?)", (task_id, revision, json.dumps(config)))
            for index, item in enumerate(scope['items']):
                item.pop('diagnosis')
                status = 'skipped' if item['skipped'] else 'queued' if start else 'draft'
                db.execute('INSERT INTO task_traces VALUES (?,?,?)', (task_id, item['trace_id'], index))
                db.execute("""INSERT INTO inspection_items (id,task_id,trace_id,snapshot,status)
                    VALUES (?,?,?,?,?)""", (uuid.uuid4().hex, task_id, item['trace_id'],
                                              json.dumps(item, ensure_ascii=False), status))
        return task_id

    def inspection_config(self, task_id):
        with self.connect() as db:
            row = db.execute('SELECT config FROM inspection_tasks WHERE id=?', (task_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def enqueue_inspection(self, task_id, load_config, *, retry=False):
        # Starting fixes the model. A retry can only reschedule failed items with that model.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            states = {row[0] for row in db.execute(
                "SELECT DISTINCT status FROM inspection_items WHERE task_id=? AND status!='skipped'", (task_id,))}
            if not retry and states != {'draft'}:
                raise ValueError('仅质检草稿可以启动。')
            if retry and ('failed' not in states or states - {'completed', 'failed'}):
                raise ValueError('只能重试已结束的结果质检任务中的失败项。')
            candidates = db.execute(f"""SELECT i.id,{BUSINESS} FROM inspection_items i
                JOIN traces t ON t.id=i.trace_id WHERE i.task_id=? AND i.status IN ('draft','failed')""",
                                    (task_id,)).fetchall()
            reason = '重试时已有业务结果分析' if retry else '启动时已有业务结果分析'
            for row in candidates:
                _skip_assessed(db, row, reason)
            queued = db.execute("""UPDATE inspection_items SET status='queued',error=NULL
                          WHERE task_id=? AND status IN ('draft','failed')""", (task_id,)).rowcount
            # A task fully covered by later business assessments needs no live connection.
            if not queued:
                if not retry:
                    db.execute("UPDATE inspection_tasks SET config=json_set(config,'$.engine',?) WHERE id=?",
                               (inspection.ENGINE_VERSION, task_id))
                return 'completed'
            if retry:
                saved = db.execute('SELECT config FROM inspection_tasks WHERE id=?', (task_id,)).fetchone()
                if error := _config_error(json.loads(saved[0])):
                    raise ValueError(error)
            config = load_config()
            if not retry:
                db.execute('UPDATE inspection_tasks SET config=? WHERE id=?', (json.dumps(config), task_id))
                db.execute('UPDATE analysis_tasks SET model_connection_id=? WHERE id=?',
                           (config.get('model_connection_id'), task_id))
            return 'queued'

    def claim_inspection(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            while True:
                row = db.execute(f"""SELECT i.id,i.task_id,i.trace_id,i.snapshot,i.attempts,x.config,{BUSINESS}
                    FROM inspection_items i JOIN inspection_tasks x ON x.id=i.task_id JOIN traces t ON t.id=i.trace_id
                    WHERE i.status='queued' ORDER BY i.rowid LIMIT 1""").fetchone()
                if not row:
                    return None
                try:
                    config = json.loads(row['config'])
                    snapshot = json.loads(row['snapshot'])
                    if not isinstance(snapshot, dict) or not isinstance(config, dict):
                        raise ValueError('Invalid inspection snapshot')
                    business_input = inspection_business(snapshot)
                except (LookupError, ValueError, TypeError, RecursionError) as exc:
                    unreadable(db, 'inspection', row['id'], exc)
                    continue
                if _skip_assessed(db, row, '排队期间已补充业务结果分析'):
                    continue
                # Queued items may have survived an upgrade. Keep their original task intact.
                if error := _config_error(config):
                    db.execute("UPDATE inspection_items SET status='failed',error=? WHERE id=?", (error, row['id']))
                    continue
                db.execute("UPDATE inspection_items SET status='running',attempts=attempts+1 WHERE id=?", (row['id'],))
                return {**{key: row[key] for key in ('id', 'task_id', 'trace_id', 'attempts')},
                        'business_input': business_input,
                        'acceptance_standard': snapshot.get('acceptance_standard', ''),
                        'config': config}

    def finish_inspection(self, job, *, result=None, error=None, skipped_analysis=''):
        # Keep large diagnostic message snapshots off list, polling and export paths.
        report = dict(result) if result is not None else None
        if report is not None and report.get('engine_version') != job['config']['engine']:
            report, error = None, ENGINE_UNAVAILABLE
        source = report.pop('input_snapshot', None) if report else None
        verdict = 'skipped' if skipped_analysis else report['inspection']['status'] if error is None else None
        with self.connect() as db:
            if verdict == 'skipped':
                # A defensive skip by the engine is not a completed, reviewable finding.
                db.execute("""UPDATE inspection_items SET status='skipped',attempts=attempts-1,
                    snapshot=json_set(snapshot,'$.skipped',json('true'),'$.skip_reason','已有业务结果分析',
                                      '$.skipped_business_analysis',?)
                    WHERE id=? AND status='running' AND attempts=?""",
                           (skipped_analysis, job['id'], job['attempts'] + 1))
                return 'skipped'
            status = 'failed' if error is not None else 'completed'
            db.execute("""UPDATE inspection_items SET status=?,result=?,input_snapshot=?,verdict=?,error=?
                WHERE id=? AND status='running' AND attempts=?""",
                       (status, json.dumps(report, ensure_ascii=False) if report else None,
                        json.dumps(source, ensure_ascii=False) if source else None, verdict, error,
                        job['id'], job['attempts'] + 1))
            return status

    def inspection_summaries(self):
        groups = defaultdict(list)
        with self.connect() as db:
            for row in db.execute(f"""SELECT i.task_id,i.status,i.verdict,v.decision,
                json_extract(i.result,'$.inspection.assessment.outcome') suggestion,
                json_extract(i.result,'$.inspection.assessment.conflict') conflict,
                CASE WHEN v.id IS NULL AND json_type(i.result,'$.inspection.assessment')='object' THEN
                    json_extract(t.data,'$.outcome') != json_extract(i.snapshot,'$.outcome')
                    OR COALESCE(json_extract(t.data,'$.business_revision'),0) != json_extract(i.snapshot,'$.business_revision')
                    OR TRIM(COALESCE(json_extract(t.data,'$.business_analysis'),''))!=''
                    OR TRIM(COALESCE(json_extract(t.data,'$.outcome_deviation'),''))!='' END outdated,
                COALESCE(json_extract(i.snapshot,'$.agent_version'),'') agent_version,
                json_extract(i.snapshot,'$.agent_name') agent_name,json_extract(x.config,'$.model') model
                FROM inspection_items i JOIN inspection_tasks x ON x.id=i.task_id
                JOIN traces t ON t.id=i.trace_id {LATEST_REVIEW}"""):
                groups[row['task_id']].append(row)
        return {key: {**_summary(rows), 'model': rows[0]['model']} for key, rows in groups.items()}

    def inspection_detail(self, task_id, *, for_export=False):
        with self.connect() as db:
            db.execute('BEGIN')
            row = db.execute("""SELECT t.id,t.kind,t.name,t.created_at,t.prompt_language,t.model_connection_id,
                x.revision,x.config FROM inspection_tasks x JOIN analysis_tasks t ON t.id=x.id
                WHERE x.id=?""", (task_id,)).fetchone()
            if not row:
                return None
            config = json.loads(row['config'])
            public = {k: config[k] for k in ('model', 'model_connection_id', 'engine', 'prompt_language',
                                             'timeout', 'max_tokens', 'max_retries') if k in config}
            # Current library values belong to the editor, never an older task's export.
            # A link describes the latest analysis of this current business record.
            # Never send users to an old attempt or add mutable links to exports.
            live_fields = '' if for_export else f""",{BUSINESS},COALESCE(j.status,'pending') AS diagnosis,
                CASE WHEN j.mode='live' AND j.business_input IS NOT NULL AND
                    j.status IN ('completed','queued','running') AND
                    NOT {outdated_business_sql('j.business_input', 't.data')}
                    THEN ar.task_id END AS diagnosis_task_id"""
            live_source = '' if for_export else f"""JOIN traces t ON t.id=i.trace_id
                LEFT JOIN jobs j ON j.id=({LATEST_TRACE_JOB})
                LEFT JOIN run_attempts ra ON ra.job_id=j.id
                LEFT JOIN analysis_runs ar ON ar.id=ra.run_id AND ar.number=(
                    SELECT MAX(number) FROM analysis_runs WHERE task_id=ar.task_id)"""
            rows = db.execute(f"""SELECT i.snapshot,i.status,i.attempts,i.error,i.result,i.verdict,
                v.id review_id,v.decision,v.notes,v.created_at,{ADOPTION_FIELDS}{live_fields}
                FROM task_traces x JOIN inspection_items i ON i.trace_id=x.trace_id AND i.task_id=x.task_id
                {live_source} {LATEST_REVIEW} LEFT JOIN inspection_adoptions a ON a.review_id=v.id
                WHERE x.task_id=? ORDER BY x.position""", (task_id,))
            items, summaries = [], []
            for r in rows:
                snapshot = json.loads(r['snapshot'])
                if not for_export:
                    current = {'outcome': r['outcome'], 'business_revision': r['business_revision'],
                               'business_analysis': _analysis(r)}
                    snapshot['outdated'] = any(snapshot[k] != v for k, v in current.items())
                    snapshot.update({f'current_{k}': v for k, v in current.items()}, diagnosis=r['diagnosis'])
                    if r['diagnosis_task_id']:
                        snapshot['diagnosis_task_id'] = r['diagnosis_task_id']
                review = _review(r, snapshot['trace_id']) if r['review_id'] else None
                report = json.loads(r['result']) if r['result'] else None
                assessment = (report or {}).get('inspection', {}).get('assessment', {})
                items.append({**snapshot, 'status': r['status'], 'error': r['error'],
                              'attempts': r['attempts'], 'result': report,
                              'review': review, 'verdict': r['verdict'], 'decision': r['decision']})
                summaries.append({**items[-1], 'outdated': snapshot.get('outdated', False),
                                  'suggestion': assessment.get('outcome'), 'conflict': assessment.get('conflict')})
            result = {**row, 'config': public, 'model': config.get('model', ''), 'items': items, **_summary(summaries)}
            if result['status'] == 'draft':
                # A draft has no engine results yet. Starting it freezes the installed version.
                public['engine'] = inspection.ENGINE_VERSION
            if for_export:
                result['review_history'] = [_review(r, r['trace_id']) for r in db.execute(f"""SELECT
                    v.id review_id,i.trace_id,v.decision,v.notes,v.created_at,{ADOPTION_FIELDS}
                    FROM inspection_reviews v JOIN inspection_items i ON i.id=v.item_id
                    LEFT JOIN inspection_adoptions a ON a.review_id=v.id
                    WHERE i.task_id=? ORDER BY v.rowid""", (task_id,))]
            return result

    def inspection_source(self, task_id, trace_id):
        with self.connect() as db:
            row = db.execute("""SELECT snapshot,input_snapshot FROM inspection_items
                WHERE task_id=? AND trace_id=?""", (task_id, trace_id)).fetchone()
            if not row:
                return None
            return {'business_input': inspection_business(json.loads(row['snapshot'])),
                    'input_snapshot': json.loads(row['input_snapshot'] or 'null')}

    def review_inspection(self, task_id, trace_id, decision, notes):
        from tracelens.storage.sqlite import now
        review = {'id': uuid.uuid4().hex, 'trace_id': trace_id, 'decision': decision,
                  'notes': notes, 'created_at': now()}
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(f"""SELECT i.id,v.decision,json_type(i.result,'$.inspection.assessment') assessment
                FROM inspection_items i {LATEST_REVIEW}
                WHERE i.task_id=? AND i.trace_id=? AND i.status='completed'""", (task_id, trace_id)).fetchone()
            if not row:
                raise ValueError('只能复核本任务中已完成的质检结论。')
            if row['decision'] in ('adopted', 'modified'):
                raise ValueError('已采纳的记录保留验收历史。如需修正，请编辑业务结果。')
            if row['assessment'] and decision not in ('deferred', 'reset'):
                raise ValueError('请采纳或编辑业务判定，也可以暂不判定。')
            if not row['assessment'] and decision == 'deferred':
                raise ValueError('旧版质检不支持暂缓业务判定。')
            db.execute('INSERT INTO inspection_reviews VALUES (?,?,?,?,?)',
                       (review['id'], row['id'], decision, notes, review['created_at']))
        return review

    def adopt_inspection(self, task_id, trace_id, *, outcome=None, analysis=None, db=None):
        """Apply exactly one reviewed proposal and its audit record in a single transaction."""
        from tracelens.storage.sqlite import now
        with self.write(db) as db:
            row = db.execute(f"""SELECT i.id,i.snapshot,i.result,v.decision,{BUSINESS}
                FROM inspection_items i JOIN traces t ON t.id=i.trace_id {LATEST_REVIEW}
                WHERE i.task_id=? AND i.trace_id=? AND i.status='completed'""", (task_id, trace_id)).fetchone()
            if not row or not (proposal := json.loads(row['result'])['inspection'].get('assessment')):
                raise ValueError('该记录没有可采纳的业务判定，请按当前版本重新质检。')
            if row['decision']:
                raise ValueError('这条质检已处理，请刷新后查看。')
            snapshot = json.loads(row['snapshot'])
            if (_analysis(row) or row['outcome'] != snapshot['outcome']
                    or row['business_revision'] != snapshot['business_revision']):
                raise ValueError('业务记录已更新，不能采纳旧建议。请刷新后核对当前业务结果。')
            if outcome is None:
                if not proposal['adoptable']:
                    raise ValueError('证据不足或与原结果冲突，请核实后填写业务判定和分析。')
                outcome, analysis = proposal['outcome'], proposal['analysis']
            if outcome not in ('failed', 'succeeded') or not analysis or not analysis.strip():
                raise ValueError('请填写明确的业务结果和分析。')
            if row['outcome'] not in ('unknown', outcome):
                raise ValueError('采纳不能覆盖已有成败标签，如需修正，请单独编辑业务结果。')
            if outcome != proposal['outcome'] and analysis == proposal['analysis']:
                raise ValueError('业务结果与建议不同，请重新填写对应的分析。')
            decision = ('adopted' if (outcome, analysis) == (proposal['outcome'], proposal['analysis'])
                        else 'modified')
            self._fill_trace_outcome(db, trace_id, outcome, analysis if outcome == 'failed' else '',
                                     edit_existing=True, expected_revision=snapshot['business_revision'],
                                     business_analysis=analysis if outcome == 'succeeded' else '')
            revision = db.execute("""SELECT COALESCE(json_extract(data,'$.business_revision'),0)
                FROM traces WHERE id=?""", (trace_id,)).fetchone()[0]
            review_id, timestamp = uuid.uuid4().hex, now()
            db.execute('INSERT INTO inspection_reviews VALUES (?,?,?,?,?)',
                       (review_id, row['id'], decision, '', timestamp))
            db.execute('INSERT INTO inspection_adoptions VALUES (?,?,?,?)', (review_id, outcome, analysis, revision))
        return {'trace_id': trace_id, 'decision': decision, 'outcome': outcome,
                'analysis': analysis, 'business_revision': revision}

    @staticmethod
    def check_inspection_adoptions(db, task_id, ids):
        # Run inside task creation, before freezing the diagnosis inputs. A success
        # note can change without incrementing the process evaluation revision.
        rows = db.execute(f"""SELECT i.trace_id,{ADOPTION_FIELDS},{BUSINESS}
            FROM inspection_items i JOIN traces t ON t.id=i.trace_id {LATEST_REVIEW}
            JOIN inspection_adoptions a ON a.review_id=v.id
            WHERE i.task_id=? AND i.trace_id IN (SELECT value FROM json_each(?))""",
                          (task_id, json.dumps(ids))).fetchall()
        if len(rows) != len(ids) or any(
            r['outcome'] != r['accepted_outcome'] or r['business_revision'] != r['accepted_revision']
            or _analysis(r) != r['accepted_analysis'] for r in rows
        ):
            raise ValueError('质检采纳记录与当前业务结果不一致，请返回结果质检任务重新核对。')
