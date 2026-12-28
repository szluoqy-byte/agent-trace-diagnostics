"""Read one Agent release at a time. Recommendations, discovery and tracking share evidence."""

import json
import re
from hashlib import sha256

from tracelens.quality.observations import recurrences
from tracelens.quality.comparison import compare, overview
from tracelens.storage.quality_issues import attach_issue, follow_issue, tracking_issues
from tracelens.quality.projection import project
from tracelens.quality.standards import agent_key, standard_for
from tracelens.storage.business_results import outdated_business_sql
from tracelens.storage.versions import KEY, VERSION, catalog
from tracelens.storage.tasks import LATEST_TRACE_JOB, LATEST_TRACE_RESULT, _TRACE_FORMAT

SCHEMA = """
CREATE TABLE IF NOT EXISTS quality_standards (
    agent TEXT PRIMARY KEY, standard TEXT NOT NULL, revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS quality_follows (
    agent TEXT NOT NULL, signal TEXT NOT NULL, label TEXT NOT NULL, PRIMARY KEY (agent, signal));
"""


def _origin(db, source, trace_ids):
    if source == 'library':
        return None
    if source == 'selection':
        ids = list(dict.fromkeys(trace_ids))
        if not ids:
            raise ValueError('请从轨迹库重新选择轨迹。')
    elif source.startswith('task:'):
        ids = [r[0] for r in db.execute('SELECT trace_id FROM task_traces WHERE task_id=?', (source[5:],))]
        if not ids:
            raise ValueError('来源任务已删除或没有轨迹。')
    else:
        raise ValueError('请从轨迹库或分析任务选择 Agent 版本。')
    choices = catalog(db, ids)
    if sum(a['count'] for a in choices) != len(ids):
        raise ValueError('所选轨迹已删除，请返回轨迹库重新选择。')
    return choices


# Read a single trace at a time. Do not sort or persist whole trace/model payloads.
_LIVE = f"""SELECT t.data,{_TRACE_FORMAT} input_format,j.id job_id,
    active.status latest_status, j.result, j.mode, {outdated_business_sql('j.business_input', 't.data')} outdated,
    v.id review_id, v.data decision, i.task_id inspection_id, i.snapshot, json_extract(i.result,'$.inspection') inspection,
    ir.decision inspection_decision, a.business_revision accepted_revision, a.analysis accepted_analysis,
    a.outcome accepted_outcome
    FROM traces t LEFT JOIN jobs active ON active.id=({LATEST_TRACE_JOB})
    LEFT JOIN jobs j ON j.id=({LATEST_TRACE_RESULT})
    LEFT JOIN reviews v ON v.rowid=(SELECT rowid FROM reviews WHERE job_id=j.id ORDER BY created_at DESC,rowid DESC LIMIT 1)
        AND json_extract(v.data,'$.decision') IS NOT 'reset'
    LEFT JOIN inspection_items i ON i.rowid=(SELECT ii.rowid FROM inspection_items ii
        WHERE ii.trace_id=t.id AND ii.status='completed' ORDER BY ii.rowid DESC LIMIT 1)
    LEFT JOIN inspection_reviews ir ON ir.rowid=(SELECT rowid FROM inspection_reviews WHERE item_id=i.id ORDER BY rowid DESC LIMIT 1)
    LEFT JOIN inspection_adoptions a ON a.review_id=ir.id WHERE t.id=?"""


def _live(db, trace_id):
    r = db.execute(_LIVE, (trace_id,)).fetchone()
    if not r:
        raise ValueError('所选轨迹已删除，请返回轨迹库重新选择。')
    data = json.loads(r['data'])
    snap = json.loads(r['snapshot'] or '{}')
    revision = data.get('business_revision', 0)
    analysis = (data.get('outcome_deviation') or data.get('business_analysis') or '').strip()
    adopted = (r['accepted_revision'] == revision and r['accepted_analysis'] == analysis
               and r['accepted_outcome'] == data.get('outcome'))
    unchanged = (snap.get('business_revision') == revision and snap.get('outcome') == data.get('outcome')
                 and not analysis)
    inspected = bool(r['inspection_id'] and r['inspection_decision'] != 'rejected' and (adopted or unchanged))
    usable = r['mode'] == 'live' and not r['outdated']
    status = r['latest_status'] or 'pending'
    if status == 'completed' and r['outdated']:
        status = 'outdated'
    row = project(trace_id, data, inspection=json.loads(r['inspection'] or '{}') if inspected else {},
                  inspection_id=r['inspection_id'] if inspected else None,
                  report=json.loads(r['result']) if usable else {}, decision=json.loads(r['decision'] or '{}') if usable else {},
                  job_id=r['job_id'] if usable else None, diagnosis=status, input_format=r['input_format'],
                  inspection_decision=r['inspection_decision'] if inspected else None)
    criteria = snap.get('acceptance_standard', '') if inspected else ''
    row['standard_key'] = (sha256(criteria.encode()).hexdigest() if criteria else '') if inspected else None
    row['adopted'] = adopted
    attach_issue(db, row, r['review_id'], data)
    return row


def _scope(db, agent, version):
    # Filter *before* reading reports. A later import for another release cannot evict or
    # replace members. A task/selection chooses a release, never the success-rate denominator.
    ids = db.execute(f"""SELECT t.id FROM traces t WHERE agent_key({KEY})=? AND {VERSION}=?
        ORDER BY t.created_at DESC,t.rowid DESC""", (agent, version))
    rows = [_live(db, row[0]) for row in ids]
    # Unassessed records and business-authored analyses carry no model standard. A mix
    # of default and explicit criteria among inspected records needs manual alignment.
    standards = sorted({r['standard_key'] for r in rows if r['standard_key'] is not None})
    if standards == ['']:
        standards = []
    return {'agent_version': version, 'name': version or '未标注', 'rows': rows,
            'stats': overview(rows), 'standards': standards}


def _public_scope(scope):
    # Matching and criterion digests are server-only. The browser only needs the pair basis.
    private = {'case_key', 'task_key', 'goal_key', 'standard_key', 'observed', 'tested', 'evidence_digest', '_profile'}
    public = {k: v for k, v in scope.items() if k != 'standards'}
    public['rows'] = [{k: v for k, v in row.items() if k not in private} for row in scope['rows']]
    return public


def _signals(db, agent, current, previous, issues):
    if agent == 'unknown':
        return []
    followed = {key: json.loads(meta) for key, meta in db.execute(
        "SELECT signal,label FROM quality_follows WHERE agent=? AND signal LIKE 'event-%'", (agent,))}
    signals = recurrences(current['rows'], previous['rows'] if previous else None, followed)
    if signals or any(i['count'] > 1 for i in issues):
        from tracelens.storage.discovery_releases import current_candidates, current_id, read_report, stale_verifications
        head = current_id(db, agent, current['agent_version'])
        frozen, report = read_report(db, head, agent)
        if frozen and any(g.get('verification') for g in report.get('groups', [])):
            active = {r['id'] for r in current['rows'] if r.get('discovery_id') == head and 'raw_observations' in r}
            live = {**frozen, 'raw_sources': [s for s in frozen.get('raw_sources', []) if s['trace_id'] in active]}
            changed = stale_verifications(live, report['groups'], current_candidates(current['rows'], frozen))
            for issue in issues:
                if issue['key'] in changed and issue['count']:
                    issue.update(needs_refresh=True, advice=None)
        reviews = report.get('signal_reviews', {})
        for item in signals:
            review = reviews.get(item['key'])
            if not review:
                continue
            # Only describe the published check if its member evidence and controls are still current.
            members = {m['id'] for m in item['current']['members']}
            live = {r['id'] for r in current['rows'] if r['id'] in members and r['eligible']}
            indexed = {r['id'] for r in current['rows'] if r.get('discovery_id') == head}
            original = {s['trace_id'] for s in frozen.get('samples', []) if s['id'] in review['ids']}
            if original == live and live <= indexed and all(item['current'][k] == v for k, v in review['counts'].items()):
                numbers = {m['id']: str(i) for i, m in enumerate(item['current']['members'], 1)}
                refs = {s['id']: numbers[s['trace_id']] for s in frozen['samples'] if s['id'] in review['ids']}
                reason = re.sub(r'(?<![a-zA-Z0-9])E\d+(?![a-zA-Z0-9])',
                                lambda m: '执行 ' + refs[m[0]] if m[0] in refs else m[0], review['reason'])
                item['review'] = {'reason': reason, 'issue_key': review.get('issue_key')}
                item['review']['roles'] = {s['trace_id']: review['roles'][s['id']] for s in frozen['samples']
                                           if s['id'] in review['roles']}
    return signals


def _follow_event(db, agent, key, follow):
    if not follow:
        db.execute('DELETE FROM quality_follows WHERE agent=? AND signal=?', (agent, key))
        return {'followed': False}
    for item in catalog(db):
        if item['key'] == agent and agent != 'unknown':
            for version in item['versions']:
                rows = _scope(db, agent, version['name'])['rows']
                for event in recurrences(rows):
                    if event['key'] == key:
                        meta = {k: event[k] for k in ('key', 'op', 'label', 'family')}
                        db.execute('INSERT OR IGNORE INTO quality_follows VALUES (?,?,?)',
                                   (agent, key, json.dumps(meta, ensure_ascii=False)))
                        return {'followed': True}
    raise ValueError('请选择当前 Agent 版本中重复出现的现象。')


class QualityStore:
    def migrate_quality(self):
        with self.connect() as db:
            db.executescript(SCHEMA)
            # Preserve pre-upgrade summaries without keeping stale trace deletion locks.
            # A historical display name is not proof of a release and must not be assigned.
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quality_members'").fetchone():
                if db.execute("SELECT 1 FROM quality_batches LIMIT 1").fetchone():
                    db.execute('CREATE TABLE retired_quality_headers AS SELECT * FROM quality_batches')
                    db.execute('CREATE TABLE retired_quality_rows AS SELECT * FROM quality_members')
                db.execute('DROP TABLE quality_members')
                db.execute('DROP TABLE quality_batches')

    def quality_report(self, source='library', baseline=None, trace_ids=(), agent='all', agent_version=None):
        with self.connect() as db:
            db.execute('BEGIN')
            agents = catalog(db)
            origin = _origin(db, source, trace_ids)
            choices = origin or agents
            if agent == 'all':
                agent = choices[0]['key'] if choices else 'unknown'
            selected = next((a for a in choices if a['key'] == agent), None)
            if not selected and (choices or agent != 'unknown'):
                raise ValueError('该 Agent 已无轨迹，请重新选择。')
            if agent_version is None:
                agent_version = selected['versions'][0]['name'] if selected else ''
            if selected and not any(v['name'] == agent_version for v in selected['versions']):
                raise ValueError('所选 Agent 版本已无轨迹，请重新选择。')
            current = _scope(db, agent, agent_version)
            previous = _scope(db, agent, baseline) if baseline is not None else None
            issues = tracking_issues(db, current, previous, agent)
            signals = _signals(db, agent, current, previous, issues)
            return {'agents': agents, 'current': _public_scope(current), 'origin': origin,
                    'baseline': _public_scope(previous) if previous else None, 'agent': agent,
                    'comparison': compare(current, previous) if previous else None,
                    'issues': issues, 'signals': signals,
                    'standard': standard_for(db, agent) if agent != 'unknown' else None}

    def follow_quality_signal(self, agent, signal, label, follow):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if signal.startswith('event-'):
                return _follow_event(db, agent, signal, follow)
            return follow_issue(db, agent, signal, follow)

    def quality_standard(self, agent):
        with self.connect() as db:
            return standard_for(db, agent)

    def set_quality_standard(self, agent, standard, revision):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            known = db.execute("SELECT DISTINCT json_extract(data,'$.agent_identity.key') FROM traces")
            if agent in ('all', 'unknown') or not any(agent_key({'key': r[0]}) == agent for r in known):
                raise ValueError('请选择一个已识别的 Agent。')
            if standard_for(db, agent)['revision'] != revision:
                raise ValueError('验收标准已更新，请刷新后再编辑。')
            db.execute("""INSERT INTO quality_standards VALUES (?,?,1) ON CONFLICT(agent) DO UPDATE
                SET standard=excluded.standard,revision=quality_standards.revision+1""", (agent, standard.strip()))
            return standard_for(db, agent)
