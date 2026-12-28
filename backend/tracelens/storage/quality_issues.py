"""Resolve quality tracking against current diagnoses and checked raw execution evidence."""

import json

from tracelens.quality.comparison import issue_groups
from tracelens.storage.discovery import advice_links


def _attach_raw(db, row, data):
    from tracelens.workflows.discovery.raw import digest
    entries = list(db.execute("""SELECT m.*,g.label,g.priority,g.member_count FROM discovery_observations m
        JOIN discovery_editions d ON d.task_id=m.task_id AND d.agent=? AND d.agent_version=? AND d.state='current'
        LEFT JOIN discovery_groups g ON g.task_id=m.task_id AND g.issue_key=m.issue_key
        WHERE m.trace_id=? ORDER BY m.ref""", (row['agent'], row['agent_version'], row['id'])))
    if not entries or entries[0]['source_digest'] != digest(data, row.get('evidence_digest')):
        return
    row.update(discovery_id=entries[0]['task_id'], raw_observations=sum(bool(e['ref']) for e in entries))
    tested = set(row.get('tested', []))
    assigned = {issue['key'] for issue in row['issues']}
    for e in entries:
        if e['issue_key']:
            tested.update(json.loads(e['tested']))
            if e['issue_key'] in assigned:
                continue
            assigned.add(e['issue_key'])
            row['issues'].append({'key': e['issue_key'], 'label': e['label'], 'priority': e['priority'],
                                  'member_count': e['member_count'], 'discovery_id': e['task_id'],
                                  'source': '原文补充' if row['eligible'] else '原始轨迹',
                                  'raw': True, 'detail': e['summary'], 'step': e['step']})
    row['tested'] = sorted(tested)


def attach_issue(db, row, review_id, data):
    if not row['eligible']:
        _attach_raw(db, row, data)
        return
    # A user may have reset a review, changed the business assessment or
    # re-diagnosed this trace. Never bind another job by title or category.
    found = db.execute("""SELECT m.task_id, m.issue_key, m.tested, g.label, g.priority, g.member_count
        FROM discovery_members m JOIN discovery_editions d
            ON d.task_id=m.task_id AND d.agent_version=m.agent_version AND d.agent=? AND d.state='current'
        LEFT JOIN discovery_groups g
            ON g.task_id=m.task_id AND g.issue_key=m.issue_key
        WHERE m.trace_id=? AND m.job_id=? AND m.review_id IS ? AND m.agent_version=? AND m.evidence_digest=?
            AND (g.agent=? OR m.issue_key IS NULL)
        ORDER BY m.rowid DESC LIMIT 1""",
        (row['agent'], row['id'], row['job_id'], review_id, row['agent_version'], row['evidence_digest'], row['agent'])).fetchone()
    if not found:
        return
    row['discovery_id'] = found['task_id']
    if found['issue_key']:
        row['tested'] = json.loads(found['tested'])
        row['issues'] = [{'key': found['issue_key'], 'label': found['label'], 'priority': found['priority'],
                          'member_count': found['member_count'], 'discovery_id': found['task_id'],
                          'source': row['conclusion_source'], 'detail': row['summary'], 'step': row['step']}]
    _attach_raw(db, row, data)


def tracking_issues(db, current, previous, agent):
    followed = {r['issue_key']: {'label': r['label'], 'discovery_id': r['task_id'], 'agent': r['agent'],
                                 'agent_name': r['agent_name'], 'priority': r['priority'],
                                 'member_count': r['member_count']}
                for r in db.execute("""SELECT g.* FROM quality_follows f JOIN discovery_groups g
                    ON g.rowid=(SELECT MAX(rowid) FROM discovery_groups WHERE issue_key=f.signal)
                    WHERE f.agent=g.agent AND (?='all' OR f.agent=?)""", (agent, agent))}
    issues = issue_groups(current, previous, followed)
    advice = advice_links(db, {i['discovery_id'] for i in issues})
    for item in issues:
        source = item['discovery_id']
        item['advice'] = None if item['needs_refresh'] or not item['count'] else advice[source].get(item['key'])
    return issues


def follow_issue(db, agent, signal, follow):
    item = db.execute("""SELECT agent,label FROM discovery_groups WHERE issue_key=?
        ORDER BY rowid DESC LIMIT 1""", (signal,)).fetchone()
    if not item or agent not in ('all', item['agent']):
        raise ValueError('请选择当前 Agent 已发现的问题。')
    if follow:
        db.execute('INSERT OR IGNORE INTO quality_follows VALUES (?,?,?)', (item['agent'], signal, item['label']))
    else:
        db.execute('DELETE FROM quality_follows WHERE agent=? AND signal=?', (item['agent'], signal))
    return {'followed': follow}
