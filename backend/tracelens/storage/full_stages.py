"""Version-scoped inputs and outputs for the four existing task types."""

from collections import Counter
from hashlib import sha256
import json
import uuid

from tracelens.diagnosis import inspection
from tracelens.storage import discovery, discovery_releases as releases, inspections, tasks
from tracelens.storage.business_results import outdated_business_sql
from tracelens.storage.versions import KEY, VERSION
from tracelens.workflows.improvements.task import ADVICE_LIMIT

STAGES = ('inspection', 'diagnosis', 'discovery', 'improvement')
LABELS = ('结果质检', '轨迹诊断', '共性挖掘', '改进建议')


def chunks(ids):
    for offset in range(0, len(ids), 500):
        yield ids[offset:offset + 500]


def members(db, key, version):
    return [r[0] for r in db.execute(f"""SELECT t.id FROM traces t
        WHERE agent_key({KEY})=? AND {VERSION}=? ORDER BY t.rowid""", (key, version))]


def inputs(db, key, version):
    ids = members(db, key, version)
    if not ids or key == 'unknown':
        raise ValueError('请选择轨迹库中已识别的 Agent 和版本。')
    scopes = [inspections._scope(db, part, False) for part in chunks(ids)]
    items = [item for scope in scopes for item in scope['items']]
    revision = sha256(''.join(scope['revision'] for scope in scopes).encode()).hexdigest()
    return items, dict(agent=key, agent_name=items[0]['agent_name'], agent_version=version, revision=revision,
                       count=len(ids), assessed=sum(item['skipped'] for item in items),
                       outcomes=dict(Counter(item['outcome'] for item in items)))


def link(db, state, step, child, *, owned=True, **details):
    if any(ref['id'] == child for ref in step['children']):
        return
    step['children'].append(dict(id=child, reused=not owned, **details))
    db.execute('INSERT INTO full_children VALUES (?,?,?)', (child, state['id'], int(owned)))


def inspect(store, db, state, step, name, config, ids):
    step['input_count'] = len(ids)
    config = {**config, 'engine': inspection.ENGINE_VERSION}
    config.pop('upstream_commit', None)
    for part in chunks(ids):
        scope = inspections._scope(db, part, False)
        step['skipped'] += scope['skipped']
        if scope['included']:
            child = store.create_inspection(name, part, scope['revision'], lambda: config, start=True, db=db)
            link(db, state, step, child)
            step['total'] += scope['included']
    if not step['total']:
        step.update(status='skipped', note='全部轨迹已有业务分析，沿用原记录。')


def assessments(db, step, *, page=None):
    """Explain the write decision using the same inputs as bulk adoption."""
    children = [r['id'] for r in step['children']]
    # Adoption always considers completed proposals only. The paged preview also shows work in progress.
    condition = "i.status='completed'" if page is None else "i.status!='skipped'"
    limit, offset = page or (-1, 0)
    rows = db.execute(f"""SELECT i.id,i.task_id,i.trace_id,t.title,i.status,i.error,i.snapshot,
        v.decision,a.outcome accepted,a.analysis,{inspections.BUSINESS},
        q.standard,q.revision,json_extract(i.result,'$.inspection.assessment') proposal
        FROM inspection_items i JOIN traces t ON i.trace_id=t.id {inspections.LATEST_REVIEW}
        LEFT JOIN inspection_adoptions a ON a.review_id=v.id
        LEFT JOIN quality_standards q ON q.agent=json_extract(i.snapshot,'$.standard_agent')
        WHERE i.task_id IN (SELECT value FROM json_each(?)) AND {condition}
        ORDER BY i.rowid LIMIT ? OFFSET ?""", (json.dumps(children), limit, offset))
    for row in rows:
        identity = dict(id=row['id'], task_id=row['task_id'], trace_id=row['trace_id'], title=row['title'])
        if row['status'] != 'completed':
            yield dict(identity, status=row['status'], analysis=row['error'] or '', outcome='unknown')
            continue
        proposal = json.loads(row['proposal'] or '{}')
        snapshot = json.loads(row['snapshot'])
        status = 'eligible'
        if row['decision']:
            status = row['decision']
        elif (inspections._analysis(row) or row['outcome'] != snapshot['outcome']
              or row['business_revision'] != snapshot['business_revision']
              or (row['standard'] or '') != snapshot.get('acceptance_standard', '')
              or (row['standard'] and row['revision'] != snapshot.get('standard_revision'))):
            status = 'changed'
        elif proposal.get('conflict') or (proposal.get('outcome') in ('failed', 'succeeded')
                                         and row['outcome'] not in ('unknown', proposal['outcome'])):
            status = 'conflict'
        elif not proposal.get('adoptable'):
            status = 'uncertain'
        yield dict(identity, status=status, outcome=row['accepted'] or proposal.get('outcome', 'unknown'),
                   analysis=row['analysis'] or proposal.get('analysis', ''))


def write_results(store, db, state, step, adopt):
    step['adopted'] = 0
    records = list(assessments(db, step))
    step['assessments'] = dict(Counter(r['status'] for r in records))
    if adopt:
        for row in records:
            if row['status'] != 'eligible':
                continue
            try:
                store.adopt_inspection(row['task_id'], row['trace_id'], db=db)
            except ValueError:
                step['blocked'] = step.get('blocked', 0) + 1
                continue
            note = '完整分析批量采纳' if 'inspection' in state['pauses'] else '完整分析自动采纳'
            db.execute("""UPDATE inspection_reviews SET notes=? WHERE rowid=(
                SELECT MAX(rowid) FROM inspection_reviews WHERE item_id=?)""", (note, row['id']))
            db.execute("""INSERT INTO full_adoptions(parent_id,review_id)
                SELECT ?,id FROM inspection_reviews WHERE item_id=? ORDER BY rowid DESC LIMIT 1""",
                       (state['id'], row['id']))
            step['adopted'] += 1


def adoptions(db, parent):
    rows = db.execute(f"""SELECT i.id item_id,i.trace_id,t.title,i.snapshot,v.id review_id,
        a.outcome accepted,a.business_revision revision,a.analysis,{inspections.BUSINESS},f.undone
        FROM full_adoptions f JOIN inspection_reviews v ON v.id=f.review_id
        JOIN inspection_items i ON i.id=v.item_id JOIN traces t ON t.id=i.trace_id
        JOIN inspection_adoptions a ON a.review_id=v.id WHERE f.parent_id=?""", (parent,))
    for row in rows:
        yield dict(row, current=not row['undone'] and row['business_revision'] == row['revision']
                   and row['accepted'] == row['outcome'] and inspections._analysis(row) == row['analysis'])


def undo(store, db, parent, trace_id):
    from tracelens.storage.sqlite import now
    item = next((r for r in adoptions(db, parent) if r['trace_id'] == trace_id and r['current']), None)
    if not item:
        raise ValueError('业务记录已变更或已撤销，不能覆盖后续修改。')
    old = inspections.inspection_business(json.loads(item['snapshot']))
    store._fill_trace_outcome(db, trace_id, old['outcome'], old['outcome_deviation'], edit_existing=True,
                              expected_revision=item['revision'], business_analysis=old['business_analysis'],
                              restoring=True)
    db.execute('UPDATE full_adoptions SET undone=1 WHERE review_id=?', (item['review_id'],))
    db.execute("INSERT INTO inspection_reviews VALUES (?,?, 'deferred','已撤销完整分析采纳',?)",
               (uuid.uuid4().hex, item['item_id'], now()))


def diagnose(store, db, state, step, name, config, ids):
    rows = list(db.execute(f"""SELECT t.id,json_extract(t.data,'$.outcome') outcome,
        json_extract(t.data,'$.linear_error') unsupported,j.id job_id,j.mode,r.task_id,r.id run_id,
        json_extract(v.data,'$.decision') decision,
        {outdated_business_sql('j.business_input', 't.data')} outdated
        FROM json_each(?) x JOIN traces t ON t.id=x.value
        LEFT JOIN jobs j ON j.id=({tasks.LATEST_TRACE_RESULT})
        LEFT JOIN run_attempts a ON a.job_id=j.id LEFT JOIN analysis_runs r ON r.id=a.run_id
        {tasks.LATEST_REVIEW}""", (json.dumps(ids),)))
    state['outcomes'] = dict(Counter(r['outcome'] for r in rows))
    # A reused task can cover other versions, or the result may not belong to any task.
    step['reused_jobs'] = []
    pending = []
    for row in rows:
        if row['outcome'] == 'unknown' or (row['unsupported'] and row['outcome'] == 'failed'):
            step['skipped'] += 1
        elif (row['decision'] in ('confirmed', 'modified', 'rejected') and row['mode'] == 'live'
              and not row['outdated']):
            # Keep explicit human decisions. Automatic diagnoses always run on the current engines.
            step['reused'] += 1
            step['reused_jobs'].append(row['job_id'])
            if row['task_id']:
                link(db, state, step, row['task_id'], owned=False, run_id=row['run_id'])
        else:
            pending.append(row['id'])
    step['total'] = len(pending)
    fields = dict(name=name, agent='', version='', goal='', prompt_language=config['prompt_language'],
                  diagnosis_mode=config['diagnosis_mode'], model_connection_id=config.get('model_connection_id'))
    for part in chunks(pending):
        child, run_id = store.create_task(fields, trace_ids=part, config=config, reject_active=True, db=db)
        link(db, state, step, child, run_id=run_id)
    if not pending and not step['reused']:
        step.update(status='skipped', note='没有可诊断的已知业务结果，继续用原始轨迹挖掘。')


def diagnosis_jobs(db, parent, step):
    if 'jobs' in step:
        return step['jobs']
    runs = [child['run_id'] for child in step['children'] if not child['reused']]
    if step['status'] == 'completed':
        # Completed legacy tasks do not identify which attempt was used.
        rows = db.execute("""SELECT MIN(job_id) FROM run_attempts WHERE run_id IN (SELECT value FROM json_each(?))
            GROUP BY trace_id HAVING COUNT(*)=1""", (json.dumps(runs),))
    else:
        rows = db.execute("""SELECT (SELECT job_id FROM run_attempts
            WHERE run_id=i.run_id AND trace_id=i.trace_id ORDER BY attempt DESC LIMIT 1)
            FROM json_each(?) r JOIN run_items i ON i.run_id=r.value""", (json.dumps(runs),))
    jobs = [row[0] for row in rows if row[0]]
    if 'reused_jobs' in step or not step.get('reused'):
        return jobs + step.get('reused_jobs', [])

    # Legacy reports linked runs, not individual reused jobs. Only accept a unique match
    # for the full reused set within the original membership, excluding newly diagnosed rows.
    sources = [child['run_id'] for child in step['children'] if child['reused'] and child.get('run_id')]
    linked = list(db.execute("""SELECT a.trace_id,a.job_id FROM run_attempts a
        JOIN task_traces x ON x.trace_id=a.trace_id AND x.task_id=?
        JOIN jobs j ON j.id=a.job_id AND j.status='completed' AND j.mode='live'
        WHERE a.run_id IN (SELECT value FROM json_each(?))
          AND a.trace_id NOT IN (SELECT trace_id FROM run_items WHERE run_id IN (SELECT value FROM json_each(?)))""",
                             (parent, json.dumps(sources), json.dumps(runs))))
    if len(linked) == len({row['trace_id'] for row in linked}) == step['reused']:
        jobs.extend(row['job_id'] for row in linked)
    return jobs


def diagnosis_page(store, db, state, step, limit, offset):
    jobs = diagnosis_jobs(db, state['id'], step)
    matches = list(db.execute("""SELECT j.id FROM json_each(?) ref JOIN jobs j ON j.id=ref.value
        JOIN task_traces x ON x.trace_id=j.trace_id AND x.task_id=?
        ORDER BY json_extract(j.business_input,'$.outcome')='failed' DESC,x.position""",
                              (json.dumps(jobs), state['id'])))
    page = [row[0] for row in matches[offset:offset + limit]]
    rows = [dict(r) for r in db.execute(f"""SELECT t.id,t.title,j.id job_id,j.status diagnosis,j.error,
        json_extract(j.business_input,'$.outcome') outcome,json_array_length(t.data,'$.messages') steps,
        json_extract(j.result,'$.process_quality.efficiency.score') efficiency,
        json_extract(j.result,'$.process_quality.recovery.score') recovery,
        a.attempt attempts,{tasks.DIAGNOSIS_FIELDS}
        FROM json_each(?) ref JOIN jobs j ON j.id=ref.value JOIN traces t ON t.id=j.trace_id
        LEFT JOIN run_attempts a ON a.job_id=j.id {tasks.LATEST_REVIEW} ORDER BY ref.key""", (json.dumps(page),))]
    return dict(items=store._review_rows(db, rows), total=len(matches))


def mine(store, db, state, step, name, config):
    scope = releases.release_scope(db, state['agent'], state['agent_version'], include_raw=True)
    plan = scope['plan']
    if not plan['affected'] and not plan['base_id']:
        step.update(status='skipped', note='没有可挖掘的证据。')
        return
    child = store.create_improvement(name, config, scope, scope['revision'], db=db)
    reused = child == plan['base_id']
    step.update(total=0 if reused else 1, reused=int(reused), raw=len(scope['agents'][0].get('raw_sources', [])),
                roots=len({s['trace_id'] for s in scope['agents'][0]['samples'] if s['source'] != 'raw'}))
    link(db, state, step, child, owned=not reused)


def issues(db, child):
    rows = db.execute("""SELECT issue_key,label,priority,member_count FROM discovery_groups WHERE task_id=?
        ORDER BY member_count>1 DESC, CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
        member_count DESC,rowid""", (child,))
    return [dict(r) for r in rows]


def advise(store, db, state, step, name, config):
    keys = state.get('selected', [])
    if not keys:
        step.update(status='skipped', note='未选择问题。' if state.get('issues') else '没有形成可生成建议的问题。')
        return
    origin = state['steps'][2]['children'][0]['id']
    scope = discovery.advice_scope(db, origin, keys, '')
    links = discovery.advice_links(db, [origin])[origin]
    pending = []
    for key in keys:
        old = links.get(key)
        if old and old['suggested'] and not old.get('stale'):
            link(db, state, step, old['id'], owned=False)
            step['reused'] += 1
        else:
            pending.append(key)
    if step['reused']:
        discovery.verify_scope(db, scope, scope['revision'])
    if pending:
        if pending != keys:
            scope = discovery.advice_scope(db, origin, pending, '')
        child = store.create_improvement(name, config, scope, scope['revision'], db=db)
        link(db, state, step, child)
        step['total'] = 1


def recommendations(db, state, step):
    selected = set(state.get('selected', []))
    suggestions = {}
    for ref in step['children']:
        results = json.loads(db.execute('SELECT results FROM task_improvements WHERE id=?', (ref['id'],)).fetchone()[0])
        for result in results.values():
            for item in result.get('suggestions', []):
                key = item.get('issue_key')
                if key in selected and key not in suggestions:
                    suggestions[key] = dict(issue_key=key, change=item['change'], verification=item['verification'],
                                            task_id=ref['id'])
    return list(suggestions.values())
