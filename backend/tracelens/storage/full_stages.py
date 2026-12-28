"""Version-scoped inputs and outputs for the four existing task types."""

from collections import Counter
from hashlib import sha256
import json
import uuid

from tracelens.diagnosis import inspection
from tracelens.storage import discovery, discovery_releases as releases, inspections
from tracelens.storage.business_results import outdated_business_sql
from tracelens.storage.tasks import LATEST_TRACE_RESULT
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


def assessments(db, step):
    """Explain the write decision using the same inputs as bulk adoption."""
    children = [r['id'] for r in step['children']]
    rows = db.execute(f"""SELECT i.id,i.task_id,i.trace_id,t.title,i.snapshot,v.decision,{inspections.BUSINESS},
        q.standard,q.revision,json_extract(i.result,'$.inspection.assessment') proposal
        FROM inspection_items i JOIN traces t ON i.trace_id=t.id {inspections.LATEST_REVIEW}
        LEFT JOIN quality_standards q ON q.agent=json_extract(i.snapshot,'$.standard_agent')
        WHERE i.task_id IN (SELECT value FROM json_each(?)) AND i.status='completed'
        ORDER BY i.rowid""", (json.dumps(children),))
    for row in rows:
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
        yield dict(id=row['id'], task_id=row['task_id'], trace_id=row['trace_id'], title=row['title'],
                   status=status, outcome=proposal.get('outcome', 'unknown'))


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
        {outdated_business_sql('j.business_input', 't.data')} outdated
        FROM json_each(?) x JOIN traces t ON t.id=x.value
        LEFT JOIN jobs j ON j.id=({LATEST_TRACE_RESULT})
        LEFT JOIN run_attempts a ON a.job_id=j.id LEFT JOIN analysis_runs r ON r.id=a.run_id""", (json.dumps(ids),)))
    state['outcomes'] = dict(Counter(r['outcome'] for r in rows))
    pending = []
    for row in rows:
        if row['outcome'] == 'unknown' or (row['unsupported'] and row['outcome'] == 'failed'):
            step['skipped'] += 1
        elif row['job_id'] and row['mode'] == 'live' and not row['outdated']:
            step['reused'] += 1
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
