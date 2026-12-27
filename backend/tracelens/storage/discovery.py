"""Published diagnosis groups, cross-version identities, and immutable advice inputs."""

import json
from collections import defaultdict

from tracelens.quality.standards import agent_key
from tracelens.storage.improvement_inputs import build_scope, input_rows, revision
from tracelens.workflows.discovery.grouping import CATALOG_SIZE
from tracelens.workflows.discovery.scope import HUMAN, source_version
from tracelens.workflows.discovery.task import ADVICE, DISCOVERY

SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_groups (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    issue_key TEXT NOT NULL, agent TEXT NOT NULL, agent_name TEXT NOT NULL,
    local_id TEXT NOT NULL, label TEXT NOT NULL, priority TEXT NOT NULL, member_count INTEGER NOT NULL,
    PRIMARY KEY(task_id, issue_key), UNIQUE(task_id, agent, local_id));
CREATE INDEX IF NOT EXISTS issue_history ON discovery_groups(agent, issue_key);
CREATE INDEX IF NOT EXISTS issue_versions ON discovery_groups(issue_key);
CREATE TABLE IF NOT EXISTS discovery_members (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL, job_id TEXT NOT NULL, review_id TEXT, issue_key TEXT, tested TEXT NOT NULL,
    agent_version TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(task_id, trace_id),
    FOREIGN KEY(task_id, issue_key) REFERENCES discovery_groups(task_id, issue_key) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS discovery_evidence ON discovery_members(trace_id, job_id, review_id);
CREATE INDEX IF NOT EXISTS discovery_advice ON task_improvements(json_extract(snapshot,'$.discovery_id'));
CREATE INDEX IF NOT EXISTS discovery_inputs ON task_improvements(json_extract(snapshot,'$.evidence_key'));
CREATE INDEX IF NOT EXISTS discovery_source_run ON task_improvements(json_extract(snapshot,'$.source_run_id'));
"""


def publish(db, task_id, scope, results):
    """Atomically replace the searchable index after a run/partial retry. Reports own the evidence."""
    db.execute('DELETE FROM discovery_members WHERE task_id=?', (task_id,))
    db.execute('DELETE FROM discovery_groups WHERE task_id=?', (task_id,))
    for agent in scope['agents']:
        result = results.get(agent['key'], {})
        # A retry can still add members and change priorities within an unfinished
        # Agent. Only completed Agents are immutable enough to hand off.
        if result.get('status') != 'completed':
            continue
        members = {}
        for group in result.get('groups', []):
            key = group['issue_key']
            db.execute('INSERT INTO discovery_groups VALUES (?,?,?,?,?,?,?,?)',
                       (task_id, key, agent_key(agent['agent']), agent['agent']['name'], group['id'],
                        group['label'], group['priority'], len(group['member_ids'])))
            members.update(dict.fromkeys(group['member_ids'], key))
        for case in agent['samples']:
            ref = case['id']
            if ref not in members and ref not in result.get('unassigned_ids', []):
                continue
            db.execute('INSERT INTO discovery_members VALUES (?,?,?,?,?,?,?)',
                       (task_id, case['trace_id'], case['job_id'], case.get('review_id'), members.get(ref),
                        json.dumps(result.get('tested', {}).get(ref, [])), agent.get('agent_version', '')))


def candidates(db, identity):
    """Only known labels are candidates. Same names in different Agents never share a key."""
    rows = db.execute("""SELECT g.issue_key, g.label FROM discovery_groups g
        WHERE g.agent=? GROUP BY g.issue_key
        ORDER BY EXISTS(SELECT 1 FROM quality_follows f WHERE f.signal=g.issue_key) DESC,
            MAX(g.rowid) DESC LIMIT ?""", (agent_key(identity), CATALOG_SIZE))
    return [{'id': 'H' + str(n), **dict(r)} for n, r in enumerate(rows, 1)]


def discovery_revision(db, scope, evidence):
    catalogs = [candidates(db, agent['agent']) for agent in scope['agents']]
    return source_version([DISCOVERY, evidence, catalogs]), catalogs


def discovery_scope(db, task_id, run_id, trace_ids):
    scope = build_scope(db, task_id, run_id, trace_ids, require_current=True)
    token, catalogs = discovery_revision(db, scope, scope['revision'])
    versions = {r['trace_id']: r['agent_version'] for r in scope['records']}
    for agent, catalog in zip(scope['agents'], catalogs):
        values = sorted({versions[s['trace_id']] for s in agent['samples']})
        if len(values) > 1:
            # Expose the choice in preview. Do not send combined evidence to a model.
            agent['versions'] = values
        else:
            agent['agent_version'] = values[0]
        agent['catalog'] = catalog
        agent['tracking_agent'] = agent_key(agent['agent'])
    # Evidence order and excluded successes may differ between the library and
    # the diagnosis task. Reuse is safe for the exact same set of job/review IDs.
    evidence = source_version(sorted((s['trace_id'], s['job_id'], s['review_id'], versions[s['trace_id']])
                                     for agent in scope['agents'] for s in agent['samples']))
    return {**scope, 'version': DISCOVERY, 'revision': token, 'evidence_key': evidence}


def previous_discovery(db, key):
    row = db.execute("""SELECT i.id,t.name,i.status FROM task_improvements i JOIN analysis_tasks t ON t.id=i.id
        WHERE json_extract(i.snapshot,'$.evidence_key')=? AND t.kind='discovery'
        AND i.status IN ('completed','partial','running','queued')
        ORDER BY i.rowid DESC LIMIT 1""", (key,)).fetchone()
    return dict(row) if row else None


def advice_scope(db, discovery_id, keys, goal):
    row = db.execute("""SELECT i.snapshot,i.results,i.status,t.name FROM task_improvements i
        JOIN analysis_tasks t ON t.id=i.id WHERE i.id=? AND t.kind='discovery'""", (discovery_id,)).fetchone()
    if not row or row['status'] not in ('completed', 'partial'):
        raise ValueError('请选择已完成归组的共性挖掘任务。')
    origin, results = json.loads(row['snapshot']), json.loads(row['results'])
    selected = set(keys or [])
    agents, chosen, members = [], [], set()
    for agent in origin['agents']:
        result = results.get(agent['key'], {})
        groups = [g for g in result.get('groups', [])
                  if not selected or g['issue_key'] in selected]
        if result.get('status') != 'completed' and (groups or not selected):
            raise ValueError('请先重试未完成的归组，或单独选择已完成归组的 Agent 下的问题。')
        if not groups:
            continue
        chosen.extend(g['issue_key'] for g in groups)
        refs = {ref for g in groups for ref in g['member_ids']}
        samples = [s for s in agent['samples'] if s['id'] in refs]
        members.update(s['trace_id'] for s in samples)
        agents.append({'key': agent['key'], 'agent': agent['agent'], 'count': len(samples),
                       'discovery_count': agent['count'], 'agent_version': agent.get('agent_version', ''),
                       'human': sum(s['source'] in HUMAN for s in samples), 'samples': samples, 'issues': groups,
                       'tracking_agent': agent_key(agent['agent'])})
    if not agents or (keys and (selected != set(chosen) or len(selected) != len(keys))):
        raise ValueError('问题不存在、重复或不属于本次共性挖掘，请重新选择。')
    records = [r for r in origin['records'] if r['trace_id'] in members]
    count = len(records)
    token = source_version([ADVICE, discovery_id, origin['revision'], [a['issues'] for a in agents]])
    scope = {'version': ADVICE, 'discovery_id': discovery_id, 'discovery_name': row['name'], 'issue_keys': chosen,
             'goal': goal, 'total': count, 'included': count, 'failed': count, 'exclusions': {}, 'agents': agents,
             'source_task_id': origin['source_task_id'], 'source_run_id': origin['source_run_id'],
             'records': records, 'revision': token}
    verify_evidence(db, scope)
    return scope


def verify_evidence(db, scope):
    """A new hand-off must not revive a superseded verdict, review or missing diagnosis."""
    expected = {r['trace_id']: (r['job_id'], r['review_id'], r.get('agent_version', '')) for r in scope['records'] if not r.get('reason')}
    for row in input_rows(db, scope['source_run_id'], list(expected), details=False, require_current=True):
        if (row['outdated'] or row['outcome'] != 'failed' or row['status'] != 'completed' or row['mode'] != 'live'
                or expected.pop(row['trace_id']) != (row['job_id'], row['review_id'], row['agent_version'])):
            break
    else:
        if not expected:
            return
    raise ValueError('Agent 版本、原诊断、复核或业务结果已变化，请重新进行共性挖掘。')


def verify_scope(db, scope, expected):
    if any(len(agent.get('versions', [])) > 1 for agent in scope['agents']):
        raise ValueError('同一 Agent 下有多个版本。请先选择一个版本，再进行共性挖掘。')
    ids = [r['trace_id'] for r in scope['records']]
    if scope['version'] == ADVICE:
        latest = advice_scope(db, scope['discovery_id'], scope['issue_keys'], scope['goal'])['revision']
    else:
        discovery = scope['version'] == DISCOVERY
        latest = revision(db, scope['source_run_id'], ids, require_current=discovery)
        if discovery:
            latest, _ = discovery_revision(db, scope, latest)
    if scope['revision'] != expected or latest != expected:
        raise ValueError('Agent 版本、问题、诊断、复核或业务结果已更新，请刷新分析范围后重新确认。')


def advice_links(db, task_ids):
    links = defaultdict(dict)
    if not task_ids:
        return links
    for r in db.execute("""SELECT i.id,t.name,i.status,json_extract(i.snapshot,'$.discovery_id') origin,
            json_extract(i.snapshot,'$.issue_keys') keys,
            (SELECT json_group_array(json_extract(s.value,'$.issue_key')) FROM json_each(i.results) a
                JOIN json_each(a.value,'$.suggestions') s) generated
        FROM task_improvements i JOIN analysis_tasks t ON t.id=i.id
        WHERE json_extract(i.snapshot,'$.discovery_id') IN (SELECT value FROM json_each(?))
        ORDER BY i.rowid DESC""", (json.dumps(list(task_ids)),)):
        generated = set(json.loads(r['generated']))
        tasks = links[r['origin']]
        for issue in json.loads(r['keys']):
            # A later draft, an insufficient result or a group beyond the advice
            # budget must not hide a previously generated recommendation.
            if issue not in tasks or (not tasks[issue]['suggested'] and issue in generated):
                tasks[issue] = {'id': r['id'], 'name': r['name'], 'status': r['status'], 'suggested': issue in generated}
    return links
