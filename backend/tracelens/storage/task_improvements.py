"""Independent discovery and advice tasks. The optional run_id supports legacy task URLs only."""

import json
import uuid

from tracelens.workflows.discovery.scope import PROMPT_VERSION, source_key, source_version
from tracelens.storage.recovery import unreadable
from tracelens.storage.improvement_inputs import build_scope, evidence_snapshot, input_rows
from tracelens.storage import discovery, discovery_raw, discovery_releases as releases
from tracelens.workflows.discovery.task import DISCOVERY, ADVICE


class TaskImprovementStore:
    def migrate_task_improvements(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(task_improvements)')}
            legacy = columns and 'config' not in columns
            if legacy:
                db.execute('ALTER TABLE task_improvements RENAME TO legacy_improvements')
            db.execute("""CREATE TABLE IF NOT EXISTS task_improvements (
                id TEXT PRIMARY KEY REFERENCES analysis_tasks(id) ON DELETE CASCADE,
                run_id TEXT, status TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL,
                config TEXT NOT NULL, snapshot TEXT NOT NULL, results TEXT NOT NULL DEFAULT '{}', error TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS improvement_sources (
                task_id TEXT REFERENCES task_improvements(id) ON DELETE CASCADE,
                job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
                PRIMARY KEY(task_id,job_id)
            )""")
            db.execute('CREATE INDEX IF NOT EXISTS improvement_source_job ON improvement_sources(job_id)')
            if legacy:
                # Keep report IDs, snapshots, completed groups and queue state. Do not infer
                # non-sampled membership from today's reviews.
                for row in db.execute("""SELECT i.*,r.config,t.name FROM legacy_improvements i
                        JOIN analysis_runs r ON r.id=i.run_id JOIN analysis_tasks t ON t.id=r.task_id"""):
                    self._insert_improvement(db, row['id'], row['name'] + ' · 改进建议', row['created_at'],
                                             json.loads(row['config']), json.loads(row['snapshot']), row['status'],
                                             json.loads(row['results']), run_id=row['run_id'], error=row['error'],
                                             model=row['model'])
                db.execute('DROP TABLE legacy_improvements')
            db.execute('CREATE INDEX IF NOT EXISTS task_improvement_reports ON task_improvements(run_id,created_at DESC)')
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS task_improvement_active ON task_improvements(run_id)
                          WHERE status IN ('queued','running')""")
        with self.connect() as db:
            db.executescript(discovery.SCHEMA + releases.SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            if not any(r['name'] == 'agent_version' for r in db.execute('PRAGMA table_info(discovery_members)')):
                db.execute("ALTER TABLE discovery_members ADD COLUMN agent_version TEXT NOT NULL DEFAULT ''")

            releases.migrate(db)

    @staticmethod
    def _insert_improvement(db, task_id, name, stamp, config, scope, status, results, *, run_id=None, error=None, model=None):
        db.execute("""INSERT INTO analysis_tasks
            (id,name,kind,agent,version,goal,prompt_language,created_at,model_connection_id)
            VALUES (?,?,?,'','',?,?,?,?)""",
                   (task_id, name, 'discovery' if scope.get('version') == DISCOVERY else 'improvement',
                    scope.get('goal', ''), config.get('prompt_language', 'en'),
                    stamp, config.get('model_connection_id')))
        db.execute("""INSERT INTO task_improvements(id,run_id,status,model,created_at,config,snapshot,results,error)
                      VALUES (?,?,?,?,?,?,?,?,?)""",
                   (task_id, run_id, status, model or config.get('model', ''), stamp, json.dumps(config),
                    json.dumps(scope, ensure_ascii=False, sort_keys=True), json.dumps(results, ensure_ascii=False), error))
        records = scope.get('records')
        if records is None:
            records = [s for group in scope['agents'] for s in group['samples']]
        # A version preview lists every exclusion. Only admitted evidence should
        # attach this task to a trace or prevent deleting an unrelated success.
        ids = dict.fromkeys(item['trace_id'] for item in records if 'plan' not in scope or not item.get('reason'))
        db.executemany("""INSERT INTO task_traces(task_id,trace_id,position)
            SELECT ?,id,? FROM traces WHERE id=?""", ((task_id, i, tid) for i, tid in enumerate(ids)))

        db.executemany('INSERT OR IGNORE INTO improvement_sources SELECT ?,id FROM jobs WHERE id=? AND trace_id=?',
                       ((task_id, r.get('job_id'), r['trace_id']) for r in records if not r.get('reason')))

    def discovery_input(self, trace_id):
        with self.connect() as db:
            return discovery_raw.read(db, trace_id)

    def discovery_scope(self, agent, agent_version, mode='update', regroup_keys=None, include_raw=False):
        with self.connect() as db:
            db.execute('BEGIN')
            return releases.release_scope(db, agent, agent_version, mode, regroup_keys, include_raw)

    def publish_discovery(self, task_id, expected):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return releases.publish(db, task_id, expected)

    def improvement_scope(self, task_id, run_id, trace_ids, goal='', *, discovery_id=None, issue_keys=None):
        with self.connect() as db:
            db.execute('BEGIN')
            if discovery_id:
                return discovery.advice_scope(db, discovery_id, issue_keys, goal)
            return build_scope(db, task_id, run_id, trace_ids, goal)

    def create_improvement(self, name, config, scope, expected, *, start=True, db=None):
        from tracelens.storage.sqlite import now
        task_id = uuid.uuid4().hex
        scope = {k: v for k, v in scope.items() if k != 'activity'}
        with self.write(db) as db:
            if plan := scope.get('plan'):
                releases.verify(db, scope, expected)
                if not plan['affected']:
                    if plan['base_id'] and plan['mode'] == 'update':
                        return plan['base_id']
                    raise ValueError('当前版本暂无可挖掘的轨迹证据。')
                local = not plan['model_count']
                seed = scope.pop('seed')
                agent = scope['agents'][0]
                results = {agent['key']: {**seed, 'status': 'completed' if local else 'pending', 'retrying': not local}}
                status = 'completed' if local else 'queued' if start else 'draft'
                self._insert_improvement(db, task_id, name, now(), config, scope, status, results)
                db.execute("INSERT INTO discovery_editions VALUES (?,?,?,'pending')", (task_id, *releases.identity(scope)))
                if local:
                    releases.activate(db, task_id, scope, results)
            else:
                discovery.verify_scope(db, scope, expected)
                if not scope['agents']:
                    raise ValueError('没有符合条件的失败轨迹，请调整选择。')
                self._insert_improvement(db, task_id, name, now(), config, scope, 'queued' if start else 'draft', {})
        return task_id

    def start_improvement(self, task_id, config, *, restart):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,run_id,snapshot FROM task_improvements WHERE id=?', (task_id,)).fetchone()
            allowed = {'completed', 'partial', 'failed'} if restart else {'draft'}
            if not row or row['status'] not in allowed:
                raise ValueError('当前任务状态不允许此操作，请刷新后重试。')
            if row['run_id']:
                raise ValueError('历史报告请复制为独立任务后再生成。')
            scope = json.loads(row['snapshot'])
            if scope.get('version') == DISCOVERY and restart:
                raise ValueError('挖掘结果已固定，请从版本清单选择局部重新归组或全量重建。')
            if scope.get('version') == DISCOVERY:
                releases.verify(db, scope, scope['revision'])
            elif scope.get('version') == ADVICE:
                discovery.verify_scope(db, scope, scope['revision'])
            db.execute("""UPDATE task_improvements SET status='queued',error=NULL,
                          results=CASE WHEN ? THEN results ELSE '{}' END,model=?,config=? WHERE id=?""",
                       (scope.get('version') == DISCOVERY, config['model'], json.dumps(config), task_id))
            db.execute('UPDATE analysis_tasks SET model_connection_id=? WHERE id=?',
                       (config['model_connection_id'], task_id))

    def improvement_summaries(self):
        with self.connect() as db:
            return {row['id']: {**{k: row[k] for k in row.keys() if k != 'versions_json'},
                                'agent_versions': json.loads(row['versions_json'])}
                    for row in db.execute("""SELECT i.id,i.status,i.model,
                (SELECT state FROM discovery_editions WHERE task_id=i.id ORDER BY state='current' DESC LIMIT 1) publication,
                json_extract(snapshot,'$.total') input_count,json_extract(snapshot,'$.included') included,
                (SELECT json_group_array(json_object('name',json_extract(value,'$.agent.name'),
                    'key',json_extract(value,'$.tracking_agent'),
                    'agent_version',COALESCE(json_extract(value,'$.agent_version'),'')))
                    FROM json_each(snapshot,'$.agents')) versions_json,
                json_array_length(snapshot,'$.agents') agent_count,
                (SELECT group_concat(json_extract(value,'$.agent.name'),' ') FROM json_each(snapshot,'$.agents')) agent_names,
                (SELECT COUNT(*) FROM json_each(i.results) WHERE json_extract(value,'$.retrying') IS NOT 1) processed,
                (SELECT COALESCE(sum(json_array_length(value,'$.suggestions')),0) FROM json_each(i.results)) suggestions,
                (SELECT COUNT(*) FROM discovery_groups WHERE task_id=i.id AND member_count>1) repeated,
                (SELECT COUNT(*) FROM discovery_groups WHERE task_id=i.id AND member_count=1) singletons
                FROM task_improvements i""")}

    def improvement_detail(self, task_id):
        with self.connect() as db:
            db.execute('BEGIN')
            row = db.execute("""SELECT i.*,t.name,t.kind FROM task_improvements i JOIN analysis_tasks t ON t.id=i.id
                                WHERE i.id=?""", (task_id,)).fetchone()
            if not row:
                return None
            result = self._improvement_record(row)
            if result['kind'] == 'discovery':
                for outcome in result['results'].values():
                    outcome.pop('_discovery', None)
                if result['status'] in ('failed', 'partial', 'running', 'cancelled'):
                    discovery_raw.materialize(result['snapshot'], result['results'], partial=True)
                result['publication'] = releases.publication(db, task_id, result['snapshot'], result['results'])
                from tracelens.quality.call_evidence import for_report
                for_report(result)
                result['advice'] = discovery.advice_links(db, [task_id])[task_id]
                pending = [r['job_id'] for r in result['snapshot']['records'] if r.get('reason') == 'pending_review']
                result['reviewable_jobs'] = [r[0] for r in db.execute(
                    'SELECT id FROM jobs WHERE id IN (SELECT value FROM json_each(?))', (json.dumps(pending),))]
            elif source := result['snapshot'].get('discovery_id'):
                result['has_discovery'] = bool(db.execute(
                    "SELECT 1 FROM analysis_tasks WHERE id=? AND kind='discovery'", (source,)).fetchone())
            result['available_jobs'] = [r[0] for r in db.execute(
                'SELECT job_id FROM improvement_sources WHERE task_id=?', (task_id,))]
            # Never expose provider credentials, URL or custom request parameters in the report.
            result['config'] = {k: result['config'][k] for k in
                ('prompt_language','timeout','max_tokens','max_retries','model_connection_id') if k in result['config']}
            return result

    def discovery_for_run(self, run_id):
        """Link to the latest discovery created from this round, including its frozen evidence."""
        with self.connect() as db:
            row = db.execute("""SELECT i.id,t.name FROM task_improvements i
                JOIN analysis_tasks t ON t.id=i.id
                WHERE json_extract(i.snapshot,'$.source_run_id')=? AND t.kind='discovery'
                AND i.status IN ('completed','partial','queued','running')
                ORDER BY i.rowid DESC LIMIT 1""", (run_id,)).fetchone()
            return dict(row) if row else None

    def improvement_config(self, task_id, kind='improvement'):
        with self.connect() as db:
            row = db.execute("""SELECT i.config FROM task_improvements i JOIN analysis_tasks t ON t.id=i.id
                WHERE i.id=? AND t.kind=?""", (task_id, kind)).fetchone()
            return json.loads(row[0]) if row else None

    def retry_improvement(self, task_id, db=None):
        with self.write(db) as db:
            row = db.execute("""SELECT results,run_id,snapshot FROM task_improvements
                WHERE id=? AND status IN ('partial','failed')""", (task_id,)).fetchone()
            if not row:
                raise ValueError('只能重试失败或部分完成的任务。')
            if row['run_id'] and db.execute("""SELECT 1 FROM task_improvements
                    WHERE run_id=? AND status IN ('queued','running')""", (row['run_id'],)).fetchone():
                raise ValueError('该历史分析已有建议正在生成，请稍后重试。')
            scope = json.loads(row['snapshot'])
            if scope.get('version') == DISCOVERY:
                releases.verify(db, scope, scope['revision'])
            elif scope.get('version') == ADVICE:
                discovery.verify_scope(db, scope, scope['revision'])
            results = json.loads(row['results'])
            for result in results.values():
                if result['status'] != 'completed':
                    result['retrying'] = True
            db.execute("UPDATE task_improvements SET status='queued',error=NULL,results=? WHERE id=?",
                       (json.dumps(results, ensure_ascii=False), task_id))

    @staticmethod
    def _improvement_rows(db, run_id, *, details):
        ids = [row[0] for row in db.execute('SELECT trace_id FROM run_items WHERE run_id=? ORDER BY position', (run_id,))]
        return input_rows(db, run_id, ids, details=details)

    def task_improvement_snapshot(self, run_id, goal):
        with self.connect() as db:
            return evidence_snapshot(db, self._improvement_rows(db, run_id, details=True), goal)

    def enqueue_task_improvement(self, task_id, run_id, model, snapshot):
        from tracelens.storage.sqlite import now
        frozen = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            latest = db.execute('SELECT id FROM analysis_runs WHERE task_id=? ORDER BY number DESC LIMIT 1', (task_id,)).fetchone()
            if not latest or latest['id'] != run_id:
                raise ValueError('请在最新分析轮次生成任务改进建议。')
            prior = db.execute('''SELECT * FROM task_improvements WHERE run_id=?
                ORDER BY created_at DESC,rowid DESC LIMIT 1''', (run_id,)).fetchone()
            if prior and prior['status'] in {'queued', 'running'}:
                return {'id': prior['id'], 'status': prior['status']}
            status = 'queued' if snapshot['agents'] else 'insufficient'
            if prior and status == 'insufficient' and prior['status'] == status and prior['snapshot'] == frozen:
                return {'id': prior['id'], 'status': prior['status']}
            # A retry against identical evidence can reuse completed Agent groups.
            results = {}
            if prior and prior['status'] in {'failed', 'partial'} and prior['snapshot'] == frozen and prior['model'] == model:
                results = {key: result for key, result in json.loads(prior['results']).items() if result['status'] == 'completed'}
            report_id = uuid.uuid4().hex
            source = db.execute('''SELECT t.name,r.config FROM analysis_runs r JOIN analysis_tasks t ON t.id=r.task_id
                                   WHERE r.id=?''', (run_id,)).fetchone()
            self._insert_improvement(db, report_id, source['name'] + ' · 改进建议', now(), json.loads(source['config']),
                                     snapshot, status, results, run_id=run_id, model=model)
            return {'id': report_id, 'status': status}

    def task_improvements(self, run_id, report_id=None):
        with self.connect() as db:
            db.execute('BEGIN')
            reports = [dict(row) for row in db.execute('''SELECT id,status,model,created_at FROM task_improvements
                WHERE run_id=? ORDER BY created_at DESC,rowid DESC''', (run_id,))]
            selected_id = report_id or (reports[0]['id'] if reports else None)
            row = db.execute('SELECT * FROM task_improvements WHERE run_id=? AND id=?', (run_id, selected_id)).fetchone()
            report = self._improvement_record(row) if row else None
            stale = False
            preview = None
            if report:
                report.pop('config', None)
                metadata = self._improvement_rows(db, run_id, details=False)
                current = source_version(source_key(r) for r in metadata if r['outcome'] == 'failed')
                saved = report['snapshot']
                stale = saved.get('version') != PROMPT_VERSION or saved.get('source_version') != current
            if not report or stale:
                scope = evidence_snapshot(db, self._improvement_rows(db, run_id, details=True), '')
                preview = {k: scope[k] for k in ('total', 'failed', 'included', 'exclusions')}
                preview['agents'] = [
                    {'key': group['key'], 'name': group['agent']['name'], 'count': group['count'],
                     'human': group['human'], 'sampled': len(group['samples'])} for group in scope['agents']
                ]
            return {'reports': reports, 'report': report, 'stale': stale, 'preview': preview}

    def claim_task_improvement(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT i.*,i.id task_id FROM task_improvements i
                WHERE i.status='queued' ORDER BY i.created_at,i.rowid LIMIT 1''').fetchone()
            if not row:
                return None
            try:
                job = self._improvement_record(row)
            except (ValueError, TypeError, RecursionError) as exc:
                unreadable(db, 'task_improvement', row['id'], exc)
                return None
            db.execute("UPDATE task_improvements SET status='running' WHERE id=?", (row['id'],))
            return job

    def update_task_improvement(self, report_id, results, *, status='running', error=None):
        with self.connect() as db:
            updated = db.execute("""UPDATE task_improvements SET status=?,results=?,error=?
                WHERE id=? AND status='running'""", (status, json.dumps(results, ensure_ascii=False), error, report_id))
            if updated.rowcount and status in ('completed', 'partial'):
                row = db.execute("""SELECT i.snapshot FROM task_improvements i JOIN analysis_tasks t ON t.id=i.id
                    WHERE i.id=? AND t.kind='discovery'""", (report_id,)).fetchone()
                if row and status == 'completed':
                    scope = json.loads(row[0])
                    if 'plan' in scope:
                        if any(a.get('raw_sources') for a in scope['agents']):
                            discovery_raw.materialize(scope, results)
                            db.execute('UPDATE task_improvements SET snapshot=?,results=? WHERE id=?',
                                       (json.dumps(scope, ensure_ascii=False), json.dumps(results, ensure_ascii=False), report_id))
                        releases.finish(db, report_id, scope, results)
            return bool(updated.rowcount)

    @staticmethod
    def _improvement_record(row):
        record = dict(row)
        for field in ('snapshot', 'results', 'config'):
            if field in record:
                record[field] = json.loads(record[field])
        if record.get('status') == 'cancelled':
            for result in record.get('results', {}).values():
                result.pop('retrying', None)
                if result.get('status') == 'pending':
                    result['status'] = 'cancelled'
        return record
