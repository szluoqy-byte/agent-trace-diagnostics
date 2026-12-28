"""A release has one published report. Staged partitions never feed tracking or advice."""

import json

from tracelens.quality import call_evidence
from tracelens.quality.observations import candidates, profile
from tracelens.storage import discovery, discovery_raw
from tracelens.workflows.discovery.raw import controls
from tracelens.storage.improvement_inputs import evidence_snapshot, input_rows
from tracelens.storage.versions import KEY, VERSION, public_agent
from tracelens.workflows.discovery.incremental import bindings, differences, fingerprint, plan_update
from tracelens.workflows.discovery.scope import source_version
from tracelens.workflows.discovery.task import DISCOVERY
from tracelens.workflows.discovery.verification import verification_stamp


SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_editions (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    agent TEXT NOT NULL, agent_version TEXT NOT NULL, state TEXT NOT NULL,
    PRIMARY KEY (task_id,agent,agent_version));
CREATE UNIQUE INDEX IF NOT EXISTS discovery_current ON discovery_editions(agent,agent_version)
    WHERE state='current';
CREATE INDEX IF NOT EXISTS discovery_history ON discovery_editions(agent,agent_version,state);
"""


def migrate(db):
    # Only already published legacy Agents qualify. Never re-promote an archived
    # report after deletion of the current one or a restart.
    if not any(r['name'] == 'advice_digest' for r in db.execute('PRAGMA table_info(discovery_groups)')):
        db.execute('ALTER TABLE discovery_groups ADD COLUMN advice_digest TEXT')
    if not any(r['name'] == 'evidence_digest' for r in db.execute('PRAGMA table_info(discovery_members)')):
        db.execute('ALTER TABLE discovery_members ADD COLUMN evidence_digest TEXT')
    rows = db.execute("""SELECT i.id,i.snapshot,i.results FROM task_improvements i
        WHERE EXISTS (SELECT 1 FROM discovery_members m WHERE m.task_id=i.id)
        AND NOT EXISTS (SELECT 1 FROM discovery_editions d WHERE d.task_id=i.id)
        ORDER BY i.rowid DESC""")
    for row in rows:
        results = json.loads(row['results'])
        for agent in json.loads(row['snapshot'])['agents']:
            result = results.get(agent['key'], {})
            if result.get('status') != 'completed':
                continue
            release = (public_agent(agent['key']), agent.get('agent_version', ''))
            state = 'history' if current_id(db, *release) else 'current'
            db.execute('INSERT INTO discovery_editions VALUES (?,?,?,?)', (row['id'], *release, state))
            discovery.index_digests(db, row['id'], agent, result)
            db.executemany('UPDATE discovery_members SET evidence_digest=? WHERE task_id=? AND trace_id=?',
                           ((fingerprint(s), row['id'], s['trace_id']) for s in agent['samples']))


def current_id(db, agent, version):
    row = db.execute("""SELECT task_id FROM discovery_editions
        WHERE agent=? AND agent_version=? AND state='current'""", (agent, version)).fetchone()
    return row[0] if row else None


def read_report(db, task_id, key):
    if not task_id:
        return {}, {}
    row = db.execute('SELECT snapshot,results FROM task_improvements WHERE id=?', (task_id,)).fetchone()
    if not row:
        return {}, {}
    agent = next((a for a in json.loads(row['snapshot'])['agents'] if public_agent(a['key']) == key), {})
    return agent, json.loads(row['results']).get(agent.get('key'), {})


def stale_verifications(agent, groups, signals):
    cases = {s['id']: s for s in agent['samples']}
    examples = controls(agent.get('raw_sources', []))
    return {g['issue_key'] for g in groups if g.get('verification')
            and g['verification']['stamp'] != verification_stamp(g, cases, signals, examples)}


def current_candidates(rows, agent):
    if 'call_evidence' in agent:
        return call_evidence.project(call_evidence.collect(rows), agent['samples'])
    return candidates(rows, agent)


def execution_candidates(db, ids, agent):
    if len(agent['samples']) < 2:
        return []
    entries = []
    for tid in ids:
        data = json.loads(db.execute('SELECT data FROM traces WHERE id=?', (tid,)).fetchone()[0])
        entries.append({'id': tid, 'outcome': data.get('outcome', 'unknown'), '_profile': profile(data)})
    return current_candidates(entries, agent)


def evidence(db, key, version, include_raw=False, *, legacy=False):
    ids = [r[0] for r in db.execute(f"""SELECT t.id FROM traces t
        WHERE agent_key({KEY})=? AND {VERSION}=? ORDER BY t.rowid""", (key, version))]
    if not ids or key == 'unknown':
        raise ValueError('该 Agent 版本已无轨迹，请重新选择。')
    rows = input_rows(db, None, ids, details=True, require_current=True)
    scope = evidence_snapshot(db, rows, '', inventory=True, include_path=True)
    if not scope['agents']:
        row = scope['records'][0]
        identity = {'key': row['agent_key'], 'name': row['agent_name']}
        scope['agents'] = [{'key': identity['key'], 'agent': identity, 'count': 0, 'human': 0, 'samples': []}]
    agent, = scope['agents']
    agent.update(tracking_agent=key, agent_version=version)
    if not include_raw or legacy:
        agent['signals'] = execution_candidates(db, ids, agent)
    if include_raw:
        discovery_raw.include(db, scope, agent, assist=not legacy)
    return scope, agent


def token(agent):
    raw = sorted((s['trace_id'], s['digest']) for s in agent.get('raw_sources', []))
    # Older releases use diagnosis-only event keys. Preserve their publication/rollback protocol.
    signals = agent.get('signals', [])
    if 'call_evidence' in agent:
        signals = [json.dumps(agent['call_evidence'], sort_keys=True)]
    return source_version([agent['tracking_agent'], agent['agent_version'], bindings(agent), *signals, *raw])


def activity(db, key, version, evidence_key=None):
    head = current_id(db, key, version)
    result = {}
    for r in db.execute("""SELECT d.task_id,d.state,i.status,json_extract(i.snapshot,'$.evidence_key') evidence_key,
            json_extract(i.snapshot,'$.plan.base_id') base_id
        FROM discovery_editions d JOIN task_improvements i ON i.id=d.task_id
        WHERE d.agent=? AND d.agent_version=? AND d.state IN ('pending','candidate')
        AND i.status!='draft' ORDER BY i.rowid DESC""", (key, version)):
        if r['status'] in ('running', 'queued'):
            result['active_id'] = r['task_id']
        elif not evidence_key or r['base_id'] != head or r['evidence_key'] != evidence_key:
            continue
        elif r['state'] == 'candidate':
            result.setdefault('candidate_id', r['task_id'])
        elif r['status'] in ('failed', 'partial'):
            result.setdefault('retry_id', r['task_id'])
    return result


def release_scope(db, key, version, mode='update', keys=None, include_raw=False):
    keys = sorted(keys or [])
    base = current_id(db, key, version)
    old, result = read_report(db, base, key)
    # Old clients never implicitly submit raw data for model processing.
    if old.get('raw_sources') and not include_raw:
        raise ValueError('此版本已包含原始轨迹，请使用支持原始轨迹的共性挖掘入口。')
    scope, agent = evidence(db, key, version, include_raw)
    if mode != 'update' and not scope['included']:
        raise ValueError('当前版本暂无可重新归组的有效证据。')
    discovery_raw.reuse(agent, old, mode)
    discovery_raw.describe(scope, agent)
    plan, catalog, prior, actions = plan_update(agent, old, result, mode, keys)
    for row in scope['records']:
        if row['trace_id'] in actions:
            row['handling'] = actions[row['trace_id']]
    # A historical name is only a candidate, never a source of members or severity.
    seen = {g['issue_key'] for g in catalog}
    for r in db.execute("""SELECT g.issue_key,g.label FROM discovery_groups g
        JOIN discovery_editions d ON d.task_id=g.task_id AND d.agent=g.agent
        WHERE g.agent=? AND d.agent_version!=? AND d.state='current'
        ORDER BY EXISTS(SELECT 1 FROM quality_follows f WHERE f.signal=g.issue_key) DESC, g.rowid DESC""", (key, version)):
        if r['issue_key'] not in seen:
            catalog.append({'id': 'H' + str(len(catalog) + 1), **dict(r)})
            seen.add(r['issue_key'])
    agent['catalog'] = catalog
    agent['mode'] = mode
    evidence_key = token(agent)
    revision = source_version(['release-v1', base, mode, keys, evidence_key])
    return {**scope, 'version': DISCOVERY, 'source_task_id': None, 'source_run_id': None,
            'revision': revision, 'evidence_key': evidence_key, 'plan': {**plan, 'base_id': base},
            'activity': activity(db, key, version, evidence_key), 'seed': prior}


def identity(scope):
    agent, = scope['agents']
    return agent['tracking_agent'], agent['agent_version']


def verify(db, scope, expected):
    if 'plan' not in scope:
        raise ValueError('旧版挖掘任务仅供查看，请按 Agent 和版本新建任务。')
    release = identity(scope)
    if scope['revision'] != expected or current_id(db, *release) != scope['plan']['base_id'] or (
            token(evidence(db, *release, include_raw='raw_sources' in scope['agents'][0],
                           legacy='call_evidence' not in scope['agents'][0])[1]) != scope['evidence_key']):
        raise ValueError('版本范围、诊断证据或生效清单已变化，请刷新后重新确认。')
    if activity(db, *release).get('active_id'):
        raise ValueError('该 Agent 版本正在挖掘，请等待任务完成。')


def activate(db, task_id, scope, results):
    release = identity(scope)
    db.execute("""UPDATE discovery_editions SET state='history'
        WHERE agent=? AND agent_version=? AND state='current'""", release)
    db.execute("UPDATE discovery_editions SET state='current' WHERE task_id=?", (task_id,))
    if not db.execute('SELECT 1 FROM discovery_members WHERE task_id=?', (task_id,)).fetchone():
        discovery.publish(db, task_id, scope, results)


def finish(db, task_id, scope, results):
    try:
        verify(db, scope, scope['revision'])
    except ValueError:
        state = 'stale'
    else:
        if scope['plan']['mode'] == 'update':
            activate(db, task_id, scope, results)
            return
        state = 'candidate'
    db.execute('UPDATE discovery_editions SET state=? WHERE task_id=?', (state, task_id))


def publication(db, task_id, scope, results):
    row = db.execute("SELECT state FROM discovery_editions WHERE task_id=? ORDER BY state='current' DESC",
                     (task_id,)).fetchone()
    agents = scope['agents']
    if not row or len(agents) != 1 or not agents[0].get('tracking_agent') or 'agent_version' not in agents[0]:
        return {'state': row['state'] if row else 'history'}
    state = row['state']
    release = identity(scope)
    head = current_id(db, *release)
    base = scope.get('plan', {}).get('base_id') if state == 'current' else head
    info = {'state': state, 'current_id': head, 'compare_id': base}
    if state not in ('candidate', 'history', 'current') or (state == 'current' and 'plan' not in scope):
        return info
    agent = scope['agents'][0]
    old, previous = read_report(db, base, release[0])
    if base and not old:
        info['missing_base'] = True
    else:
        info['diff'] = differences(old, previous, agent, results[agent['key']])
    if state in ('candidate', 'history'):
        info['applicable'] = compatible(db, scope, state, head)
    return info


def compatible(db, scope, state, head):
    if state == 'candidate' and head != scope['plan']['base_id']:
        return False
    try:
        _, latest = evidence(db, *identity(scope), include_raw='raw_sources' in scope['agents'][0],
                             legacy='call_evidence' not in scope['agents'][0])
    except ValueError:
        return False
    return token(latest) == token(scope['agents'][0])


def publish(db, task_id, expected):
    row = db.execute("""SELECT i.snapshot,i.results,d.state FROM task_improvements i
        JOIN discovery_editions d ON d.task_id=i.id WHERE i.id=? AND i.status='completed'
        AND d.state IN ('candidate','history')""", (task_id,)).fetchone()
    scope = json.loads(row['snapshot']) if row else {}
    if (len(scope.get('agents', [])) != 1 or not scope['agents'][0].get('tracking_agent')
            or 'agent_version' not in scope['agents'][0]):
        raise ValueError('请选择已完成的候选清单或可恢复的版本记录。')
    release = identity(scope)
    head = current_id(db, *release)
    if expected != head or not compatible(db, scope, row['state'], head):
        raise ValueError('生效清单或版本证据已变化，请重新核对差异。')
    if activity(db, *release).get('active_id'):
        raise ValueError('当前版本正在挖掘，请稍后再发布。')
    activate(db, task_id, scope, json.loads(row['results']))
    return {'id': task_id, 'state': 'current'}
