"""Compare cohorts, distinguish duplicate executions, and pair only unambiguous cases."""

from collections import Counter, defaultdict
from statistics import fmean


def overview(rows):
    outcomes = Counter(r['outcome'] for r in rows)
    suggestions = Counter(r['suggestion'] for r in rows if r['outcome'] == 'unknown' and r['suggestion'])
    confirmed = outcomes['failed'] + outcomes['succeeded']
    measures = {}
    for key in ('duration_ms', 'tokens', 'tools', 'efficiency', 'recovery'):
        values = [r['metrics'][key] for r in rows if key in r['metrics']]
        measures[key] = {'value': round(fmean(values), 2) if values else None, 'count': len(values)}
    return {'total': len(rows), 'succeeded': outcomes['succeeded'], 'failed': outcomes['failed'],
            'unknown': outcomes['unknown'], 'covered': sum(r['covered'] for r in rows),
            'suggestions': dict(suggestions), 'metrics': measures,
            'success_rate': round(100 * outcomes['succeeded'] / confirmed, 1) if confirmed else None}


def paired(current, baseline):
    """Never pair by display title, approximate semantic similarity or arbitrary position."""
    taken = {r['id'] for r in current} & {r['id'] for r in baseline}
    pairs = []

    def group(items, key):
        groups = defaultdict(list)
        for row in items:
            if row['agent'] != 'unknown' and row.get(key):
                groups[row['agent'], row[key]].append(row)
        return groups

    for field in ('case_key', 'task_key', 'goal_key'):
        previous = group(baseline, field)
        for key, group_rows in group(current, field).items():
            if len(group_rows) != 1 or len(previous[key]) != 1:
                continue
            new, old = group_rows[0], previous[key][0]
            if new['id'] in taken or old['id'] in taken:
                continue
            if field != 'case_key' and (new['case_key'] or old['case_key']):
                continue
            if field == 'task_key' and (not new['goal_key'] or new['goal_key'] != old['goal_key']):
                continue
            pairs.append({'current': new['id'], 'baseline': old['id'], 'basis': field})
            taken.update((new['id'], old['id']))
    return pairs


def compare(current, baseline):
    rows, previous = current['rows'], baseline['rows']
    overlap = len({r['id'] for r in rows} & {r['id'] for r in previous})
    agents = {r['agent'] for r in rows + previous}
    reasons = []
    if not rows or not previous:
        reasons.append('所选版本缺少该 Agent 的轨迹')
    if overlap:
        reasons.append(f'两个版本共用 {overlap} 条轨迹，重复分析不能代表版本变化')
    if len(agents) != 1 or 'unknown' in agents:
        reasons.append('请选择同一个已识别的 Agent')
    if not current.get('agent_version') or not baseline.get('agent_version'):
        reasons.append('请先为两个版本标注名称')
    elif current['agent_version'] == baseline['agent_version']:
        reasons.append('请选择两个不同的 Agent 版本')
    if any(len(b.get('standards') or ()) > 1 for b in (current, baseline)):
        reasons.append('同一版本混用了多种验收标准')
    elif current.get('standards') != baseline.get('standards'):
        reasons.append('质检采用的验收标准不同')
    pairs = [] if reasons else paired(rows, previous)
    if not reasons and not pairs:
        reasons.append('没有可唯一配对的用例，无法判断版本变化')
    return {'overlap': overlap, 'comparable': not reasons, 'reasons': reasons,
            'pairs': pairs}


def issue_groups(current, baseline, followed):
    """Count assigned diagnoses within an Agent. Missing or untested is never zero hits."""
    meta = dict(followed)
    tasks = defaultdict(set)
    evidence = defaultdict(set)
    scopes = [current['rows'], baseline['rows'] if baseline else []]
    for rows in reversed(scopes):
        for row in rows:
            for item in row['issues']:
                key = item['key']
                tasks[row['agent'], item['discovery_id']].add(key)
                evidence[row.get('agent_version'), key].add(item['discovery_id'])
                meta[key] = {k: item[k] for k in ('label', 'priority', 'discovery_id', 'member_count')}
                meta[key].update(agent=row['agent'], agent_name=row['agent_name'], source_version=row.get('agent_version', ''))
    hits, coverage = [], []
    for rows in scopes:
        counts, observed = Counter(), Counter()
        for row in rows:
            for item in row['issues']:
                counts[item['key']] += 1
                # Count a miss only for a grouped diagnosis that took part in
                # this discovery, or actually saw the historical candidate.
                known = tasks[row['agent'], item['discovery_id']]
                observed.update(known.union(row.get('tested', [])))
        hits.append(counts)
        coverage.append(observed)
    keys = sorted(meta, key=lambda k: (k not in followed, -hits[0][k], -hits[1][k], meta[k]['label']))
    for key, item in meta.items():
        # A release can receive evidence from several discoveries, or lose members after
        # corrections. Never represent one historical recommendation as covering the union.
        actual = hits[0][key] or hits[1][key]
        sources = evidence[item.get('source_version'), key]
        item['needs_refresh'] = bool(actual and (len(sources) != 1 or item['member_count'] != actual))
    return [{**meta[key], 'key': key, 'count': hits[0][key], 'previous': hits[1][key],
             'observed': coverage[0][key], 'previous_observed': coverage[1][key],
             'followed': key in followed} for key in keys]
