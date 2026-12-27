"""Read the same completed result as the library, or pin an explicit diagnosis run."""

from functools import partial

from tracelens.storage.business_results import outdated_business_sql
from tracelens.storage.tasks import LATEST_TRACE_JOB, LATEST_TRACE_RESULT, review_input
from tracelens.workflows.discovery.scope import PROMPT_VERSION, snapshot_for_rows, source_version


def selection(db, task_id, run_id, trace_ids):
    ids = list(dict.fromkeys(trace_ids or []))
    if run_id:
        run = db.execute("""SELECT t.name FROM analysis_runs r JOIN analysis_tasks t ON t.id=r.task_id
            WHERE r.id=? AND r.task_id=? AND t.kind='diagnosis'""", (run_id, task_id)).fetchone()
        if not run:
            raise ValueError('来源诊断记录已不存在，请重新选择。')
        members = [r[0] for r in db.execute('SELECT trace_id FROM run_items WHERE run_id=? ORDER BY position', (run_id,))]
        if not set(ids) <= set(members):
            raise ValueError('所选轨迹不属于来源轨迹诊断任务。')
        ids = ids or members
    if not 1 <= len(ids) <= 500:
        raise ValueError('请选择 1 至 500 条轨迹。')
    return ids


def input_rows(db, run_id, ids, *, details, require_current=False):
    # A task uses its own last attempt, never a job from a different task. The library
    # displays the last completed diagnosis even if a later attempt is running or failed.
    business = 'COALESCE(j.business_input,x.business_input,t.data)' if run_id else 't.data'
    outdated = '0' if run_id and not require_current else outdated_business_sql('j.business_input', 't.data')
    job = ("""SELECT a.job_id FROM run_attempts a WHERE a.run_id=x.run_id AND a.trace_id=x.trace_id
              ORDER BY a.attempt DESC LIMIT 1""" if run_id else LATEST_TRACE_RESULT)
    outcome = f"json_extract({business},'$.outcome')"
    eligible = f"j.status='completed' AND j.mode='live' AND {outcome}='failed' AND NOT ({outdated})"
    previous = '0' if run_id else f"j.id IS NOT NULL AND j.id!=({LATEST_TRACE_JOB})"
    fields = f""", t.title, task.name task_name, json_extract(t.data,'$.agent_identity.name') agent_name,
        json_extract(t.data,'$.agent_identity.key') agent_key,
        v.data AS review, {previous} AS using_previous,
        CASE WHEN v.id IS NULL AND j.id IS NOT NULL THEN EXISTS (
            SELECT 1 FROM jobs old WHERE old.trace_id=t.id AND old.rowid<j.rowid AND
              (SELECT json_extract(rr.data,'$.decision') FROM reviews rr WHERE rr.job_id=old.id
               ORDER BY rr.created_at DESC,rr.rowid DESC LIMIT 1) IN ('confirmed','modified')
        ) ELSE 0 END earlier_review,
        CASE WHEN {eligible} THEN json_object(
            'agent_identity',json_extract(t.data,'$.agent_identity'),
            'task_description',json_extract(t.data,'$.task_description'),
            'outcome_deviation',json_extract({business},'$.outcome_deviation'),
            'messages',CASE WHEN json_type(j.result,'$.input_snapshot.messages') IS NULL
                            THEN json_extract(t.data,'$.messages') END) END AS data,
        CASE WHEN {eligible} THEN j.result END AS report""" if details else ''
    # Stream one trace at a time in selection order. Sorting a joined result can
    # materialize hundreds of full diagnosis payloads in SQLite's temporary store.
    sql = f"""SELECT t.id trace_id,j.id job_id,j.status,j.mode,j.updated_at,v.id review_id,
            r.task_id task_id, {outcome} outcome,{outdated} outdated,
            COALESCE(json_extract(t.data,'$.agent_version'),'') agent_version,
            json_extract({business},'$.business_revision') revision {fields}
        FROM traces t LEFT JOIN run_items x ON x.run_id=? AND x.trace_id=t.id
        LEFT JOIN jobs j ON j.id=({job})
        LEFT JOIN run_attempts a ON a.job_id=j.id LEFT JOIN analysis_runs r ON r.id=COALESCE(x.run_id,a.run_id)
        LEFT JOIN analysis_tasks task ON task.id=r.task_id
        LEFT JOIN reviews v ON v.rowid=(SELECT rev.rowid FROM reviews rev WHERE rev.job_id=j.id
            ORDER BY rev.created_at DESC,rev.rowid DESC LIMIT 1)
            AND json_extract(v.data,'$.decision') IS NOT 'reset'
        WHERE t.id=?"""
    for trace_id in ids:
        yield from db.execute(sql, (run_id, trace_id))


def revision_key(row):
    return tuple(row[k] for k in ('trace_id', 'job_id', 'status', 'mode', 'updated_at', 'review_id', 'task_id',
                                  'outcome', 'outdated', 'revision', 'agent_version'))


def scope_revision(run_id, keys):
    # Invalidate previews made under the old rule that excluded review warnings.
    return source_version([PROMPT_VERSION, 'step-evidence-v2', run_id, *keys])


def revision(db, run_id, ids, *, require_current=False):
    keys = [revision_key(row) for row in input_rows(db, run_id, ids, details=False, require_current=require_current)]
    if len(keys) != len(ids):
        raise ValueError('部分轨迹已删除，请重新选择。')
    return scope_revision(run_id, keys)


def evidence_snapshot(db, rows, goal, *, inventory=False, include_path=False):
    return snapshot_for_rows(rows, goal, inventory=inventory, include_path=include_path,
                             load_trace=partial(review_input, db))


def build_scope(db, task_id, run_id, trace_ids, goal='', *, require_current=False):
    ids = selection(db, task_id, run_id, trace_ids)
    keys = []

    def rows():
        for row in input_rows(db, run_id, ids, details=True, require_current=require_current):
            keys.append(revision_key(row))
            yield row

    scope = evidence_snapshot(db, rows(), goal, inventory=True, include_path=require_current)
    if len(keys) != len(ids):
        raise ValueError('部分轨迹已删除，请重新选择。')
    token = scope_revision(run_id, keys)
    return {**scope, 'revision': token, 'source_task_id': task_id, 'source_run_id': run_id}


def preview(scope):
    extra = {'existing': scope['existing']} if scope.get('existing') else {}
    if 'discovery_id' in scope:
        extra = {'discovery_id': scope['discovery_id'], 'discovery_name': scope['discovery_name'],
                 'issues': [{'key': g['issue_key'], 'agent': agent['agent']['name'], 'label': g['label'],
                             'count': len(g['member_ids']), 'priority': g['priority'], 'agent_version': agent.get('agent_version', '')}
                            for agent in scope['agents'] for g in agent['issues']]}
    return {**extra, **{k: scope[k] for k in ('version', 'total', 'failed', 'included', 'exclusions', 'revision')},
            'records': [{k: v for k, v in record.items() if k not in ('summary', 'outcome_deviation')}
                        for record in scope['records']],
            'agents': [{'key': group['key'], 'name': group['agent']['name'], 'count': group['count'],
                        'human': group['human'], 'agent_version': group.get('agent_version', ''),
                        'versions': group.get('versions', [])} for group in scope['agents']]}
