"""Published evidence groups, cross-version identities, and immutable advice inputs."""

import json
from collections import defaultdict

from tracelens.quality.standards import agent_key
from tracelens.workflows.discovery.raw import digest
from tracelens.storage.discovery_raw import read
from tracelens.storage.improvement_inputs import evidence_snapshot, input_rows, revision
from tracelens.workflows.discovery.incremental import bindings, fingerprint
from tracelens.workflows.discovery.scope import HUMAN, clipped, source_version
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
CREATE TABLE IF NOT EXISTS discovery_observations (
    task_id TEXT NOT NULL REFERENCES task_improvements(id) ON DELETE CASCADE,
    trace_id TEXT NOT NULL, ref TEXT NOT NULL, source_digest TEXT NOT NULL, issue_key TEXT,
    step INTEGER, summary TEXT, tested TEXT NOT NULL, PRIMARY KEY(task_id, trace_id, ref),
    FOREIGN KEY(task_id, issue_key) REFERENCES discovery_groups(task_id, issue_key) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS raw_source ON discovery_observations(trace_id,source_digest);
CREATE INDEX IF NOT EXISTS discovery_advice ON task_improvements(json_extract(snapshot,'$.discovery_id'));
CREATE INDEX IF NOT EXISTS discovery_inputs ON task_improvements(json_extract(snapshot,'$.evidence_key'));
CREATE INDEX IF NOT EXISTS discovery_source_run ON task_improvements(json_extract(snapshot,'$.source_run_id'));
"""


def publish(db, task_id, scope, results):
    """Atomically replace the searchable index after a run/partial retry. Reports own the evidence."""
    db.execute('DELETE FROM discovery_members WHERE task_id=?', (task_id,))
    db.execute('DELETE FROM discovery_observations WHERE task_id=?', (task_id,))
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
        observations = defaultdict(list)
        for case in agent['samples']:
            ref = case['id']
            if case['source'] == 'raw':
                observations[case['trace_id']].append(case)
                continue
            if ref not in members and ref not in unassigned:
                continue
            db.execute('INSERT INTO discovery_members VALUES (?,?,?,?,?,?,?,?)',
                       (task_id, case['trace_id'], case['job_id'], case.get('review_id'), members.get(ref),
                        json.dumps(result.get('tested', {}).get(ref, [])), agent.get('agent_version', ''), fingerprint(case)))

        for src in agent.get('raw_sources', []):
            # An inspected execution with no findings has coverage but no positive or negative issue vote.
            for case in observations[src['trace_id']] or [{}]:
                ref = case.get('id', '')
                db.execute('INSERT INTO discovery_observations VALUES (?,?,?,?,?,?,?,?)',
                           (task_id, src['trace_id'], ref, src['digest'], members.get(ref),
                            case.get('step'), case.get('summary'), json.dumps(result.get('tested', {}).get(ref, []))))


def index_digests(db, task_id, agent, result):
    samples = {s['id']: (s['trace_id'], fingerprint(s), s.get('outcome_deviation', '')) for s in agent['samples']}
    for g in result.get('groups', []):
        digest = source_version([g['label'], g['priority'], g.get('basis'),
                                 sorted(samples[ref] for ref in g['member_ids']), *([g['verification']] if g.get('verification') else [])])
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
        if any(g.get('verification') for g in groups):
            from tracelens.storage.discovery_releases import execution_candidates, stale_verifications
            from tracelens.storage.versions import KEY, VERSION
            ids = [r[0] for r in db.execute(f"""SELECT t.id FROM traces t
                WHERE agent_key({KEY})=? AND {VERSION}=? ORDER BY t.rowid""",
                (agent_key(agent['agent']), agent.get('agent_version', '')))]
            checked = agent
            if any(s.get('control') for s in agent.get('raw_sources', [])):
                # Negative examples can change without changing positive issue members.
                from tracelens.storage.discovery_releases import evidence
                _, live = evidence(db, agent_key(agent['agent']), agent.get('agent_version', ''), include_raw=True)
                current = {s['trace_id']: s['digest'] for s in live['raw_sources']}
                checked = {**agent, 'raw_sources': [s for s in agent['raw_sources']
                                                    if current.get(s['trace_id']) == s['digest']]}
            if stale_verifications(checked, groups, execution_candidates(db, ids, agent)):
                raise ValueError('共同原因的执行证据或对照已变化，请先更新共性问题。')
        chosen.extend(g['issue_key'] for g in groups)
        refs = {ref for g in groups for ref in g['member_ids']}
        samples = [s for s in agent['samples'] if s['id'] in refs]
        members.update(s['trace_id'] for s in samples)
        agents.append({'key': agent['key'], 'agent': agent['agent'], 'count': len({s['trace_id'] for s in samples}),
                       'discovery_count': agent['count'], 'agent_version': agent.get('agent_version', ''),
                       'human': sum(s['source'] in HUMAN for s in samples), 'samples': samples, 'issues': groups,
                       'tracking_agent': agent_key(agent['agent'])})
    if not agents or (keys and (selected != set(chosen) or len(selected) != len(keys))):
        raise ValueError('问题不存在、重复或不属于本次共性挖掘，请重新选择。')
    records = [{k: v for k, v in r.items() if k != 'handling'}
               for r in origin['records'] if r['trace_id'] in members]
    included = defaultdict(list)
    for agent in agents:
        for item in agent['samples']:
            included[item['trace_id']].append(item)
    for record in records:
        selected_cases = included[record['trace_id']]
        raw = [s for s in selected_cases if s['source'] == 'raw']
        record.pop('fusion', None)
        if raw:
            record['observations'] = len(raw)
        else:
            for field in ('observations', 'excerpted', 'supplement'):
                record.pop(field, None)
        if raw and len(raw) == len(selected_cases):
            # A supplement can be selected without also sending the root issue to advice.
            # Keep the binding to the underlying diagnosis for the freshness check.
            record.pop('review_reasons', None)
            record.update(source='raw', step=raw[0]['step'], summary=raw[0]['summary'])
    count = len(records)
    token = source_version([ADVICE, discovery_id, origin['revision'], [a['issues'] for a in agents]])
    scope = {'version': ADVICE, 'discovery_id': discovery_id, 'discovery_name': row['name'], 'issue_keys': chosen,
             'goal': goal, 'total': count, 'included': count, 'failed': sum(r['outcome'] == 'failed' for r in records),
             'exclusions': {}, 'agents': agents,
             'source_task_id': origin['source_task_id'], 'source_run_id': origin['source_run_id'],
             'records': records, 'revision': token}
    bind_evidence(db, scope, included)
    return scope


def bind_turns(samples, data):
    """A conversation's overall task can refer to a different request than the observed action."""
    turns = [(step, message['content']) for step, message in enumerate(data['messages'])
             if message['role'] == 'user' and message['content'].strip()]
    if len(turns) < 2:
        return
    for sample in samples:
        local = [(step, text) for step, text in turns if step <= sample['step']]
        sample['turn_context'] = [{'step': step, 'text': clipped(text, 160)} for step, text in local[-3:]]
        sample['task_description'] = ''


def bind_evidence(db, scope, included):
    """A new hand-off must not revive a superseded verdict, review or missing diagnosis."""
    rows = input_rows(db, None, list(included), details=True, require_current=True)
    latest = evidence_snapshot(db, rows, '', inventory=True, include_path=True)
    owners = {r['trace_id']: (r.get('agent_key'), r['agent_version']) for r in latest['records']}
    actual = {a['key']: bindings(a) for a in latest['agents']}
    conflict = 'Agent 版本、原诊断、复核或业务结果已变化，请重新进行共性挖掘。'
    records = {r['trace_id']: r for r in scope['records']}
    for agent in scope['agents']:
        owner = agent['key'], agent.get('agent_version', '')
        expected = {b[0]: b for b in bindings(agent)}
        live = {b[0]: b for b in actual.get(agent['key'], [])}
        for sample in agent['samples']:
            tid = sample['trace_id']
            if sample.get('supplement_check'):
                record = records[tid]
                binding = live.get(tid)
                if not binding or binding[2:] != (record.get('job_id'), record.get('review_id')):
                    raise ValueError(conflict)
                expected.setdefault(tid, binding)
        if (live != expected
                or any(owners.get(s['trace_id']) != owner for s in agent['samples'])):
            raise ValueError(conflict)
        for tid in {s['trace_id'] for s in agent['samples'] if s['source'] == 'raw'}:
            raw = [s for s in included[tid] if s['source'] == 'raw']
            data = read(db, tid)
            current = digest(data, live[tid][1] if tid in live else None)
            if not data or any(s['source_digest'] != current for s in raw):
                raise ValueError(conflict)
            bind_turns(raw, data)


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
