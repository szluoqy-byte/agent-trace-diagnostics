"""Published diagnosis groups, cross-version identities, and immutable advice inputs."""

import json
from collections import defaultdict

from tracelens.quality.standards import agent_key
from tracelens.storage.improvement_inputs import evidence_snapshot, input_rows, revision
from tracelens.workflows.discovery.incremental import bindings, fingerprint
from tracelens.workflows.discovery.scope import HUMAN, source_version
from tracelens.workflows.discovery.task import ADVICE

SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_groups (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    issue_key TEXT NOT NULL, agent TEXT NOT NULL, agent_name TEXT NOT NULL,
    local_id TEXT NOT NULL, label TEXT NOT NULL, priority TEXT NOT NULL, member_count INTEGER NOT NULL,
    advice_digest TEXT, PRIMARY KEY(task_id, issue_key), UNIQUE(task_id, agent, local_id));
CREATE INDEX IF NOT EXISTS issue_history ON discovery_groups(agent, issue_key);
CREATE INDEX IF NOT EXISTS issue_versions ON discovery_groups(issue_key);
CREATE TABLE IF NOT EXISTS discovery_members (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL, job_id TEXT NOT NULL, review_id TEXT, issue_key TEXT, tested TEXT NOT NULL,
    agent_version TEXT NOT NULL DEFAULT '', evidence_digest TEXT,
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
            db.execute('INSERT INTO discovery_groups VALUES (?,?,?,?,?,?,?,?,NULL)',
                       (task_id, key, agent_key(agent['agent']), agent['agent']['name'], group['id'],
                        group['label'], group['priority'], len(group['member_ids'])))
            members.update(dict.fromkeys(group['member_ids'], key))
        index_digests(db, task_id, agent, result)
        unassigned = set(result.get('unassigned_ids', []))
        for case in agent['samples']:
            ref = case['id']
            if ref not in members and ref not in unassigned:
                continue
            db.execute('INSERT INTO discovery_members VALUES (?,?,?,?,?,?,?,?)',
                       (task_id, case['trace_id'], case['job_id'], case.get('review_id'), members.get(ref),
                        json.dumps(result.get('tested', {}).get(ref, [])), agent.get('agent_version', ''), fingerprint(case)))


def index_digests(db, task_id, agent, result):
    samples = {s['id']: (s['trace_id'], fingerprint(s), s.get('outcome_deviation', '')) for s in agent['samples']}
    for g in result.get('groups', []):
        digest = source_version([g['label'], g['priority'], g.get('basis'),
                                 sorted(samples[ref] for ref in g['member_ids'])])
        db.execute('UPDATE discovery_groups SET advice_digest=? WHERE task_id=? AND issue_key=?',
                   (digest, task_id, g['issue_key']))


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
        if not db.execute("""SELECT 1 FROM discovery_editions WHERE task_id=? AND agent=? AND state='current'""",
                          (discovery_id, agent_key(agent['agent']))).fetchone():
            raise ValueError('请从当前生效的共性问题清单生成建议。')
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
    records = [{k: v for k, v in r.items() if k != 'handling'}
               for r in origin['records'] if r['trace_id'] in members]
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
    ids = [s['trace_id'] for a in scope['agents'] for s in a['samples']]
    rows = input_rows(db, None, ids, details=True, require_current=True)
    latest = evidence_snapshot(db, rows, '', inventory=True, include_path=True)
    versions = {r['trace_id']: r['agent_version'] for r in latest['records']}
    actual = {a['key']: bindings(a) for a in latest['agents']}
    if all(actual.get(a['key']) == bindings(a) and all(versions.get(s['trace_id']) == a.get('agent_version', '')
           for s in a['samples']) for a in scope['agents']):
        return
    raise ValueError('Agent 版本、原诊断、复核或业务结果已变化，请重新进行共性挖掘。')


def verify_scope(db, scope, expected):
    ids = [r['trace_id'] for r in scope['records']]
    if scope['version'] == ADVICE:
        latest = advice_scope(db, scope['discovery_id'], scope['issue_keys'], scope['goal'])['revision']
    else:
        latest = revision(db, scope['source_run_id'], ids)
    if scope['revision'] != expected or latest != expected:
        raise ValueError('Agent 版本、问题、诊断、复核或业务结果已更新，请刷新分析范围后重新确认。')


def advice_links(db, task_ids):
    """Reuse recommendations only when the inputs of this particular issue are unchanged."""
    pairs = list(db.execute("""SELECT current.task_id target, old.task_id origin, current.issue_key,
            current.advice_digest=old.advice_digest same
        FROM discovery_groups current
        JOIN discovery_editions d ON d.task_id=current.task_id AND d.agent=current.agent
        JOIN discovery_groups old ON old.agent=current.agent AND old.issue_key=current.issue_key
        JOIN discovery_editions e ON e.task_id=old.task_id AND e.agent=old.agent AND e.agent_version=d.agent_version
        WHERE current.task_id IN (SELECT value FROM json_each(?))
            AND (d.state='current' OR current.task_id=old.task_id)
        ORDER BY current.task_id=old.task_id DESC, old.rowid DESC""", (json.dumps(list(task_ids)),)))
    direct = direct_links(db, {r['origin'] for r in pairs})
    links = defaultdict(dict)
    for r in pairs:
        key, tasks = r['issue_key'], links[r['target']]
        link = direct[r['origin']].get(key)
        if not link:
            continue
        if not r['same']:
            if link['suggested']:
                tasks.setdefault(key, {**link, 'stale': True})
        elif key not in tasks or tasks[key].get('stale') or (link['suggested'] and not tasks[key]['suggested']):
            tasks[key] = link
    return links


def direct_links(db, task_ids):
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
