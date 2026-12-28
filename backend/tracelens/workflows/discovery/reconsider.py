"""Check for a missed semantic match between incoming and retained single cases."""

from itertools import zip_longest

from .grouping import BATCH_SIZE, RANK, bigrams, discover, group_order
from .scope import HUMAN

SECOND_LOOK = {
    'zh': ('\n这是独立的漏合并检查。先忽略任务主题和分类，按引文和行为还原发生偏差的具体操作。跨业务对象寻找'
           '相同的数据流、决策条件、状态变化或恢复策略。能用相同改动同时避免的问题应提出合并，概括到最具体的共同操作。'
           '同一结果、不同出错环节应分开。仅凭表面相似不能合并。'),
    'en': ('\nIndependently look for missed merges across topics. Compare concrete operations, data flow, decisions, '
           'transitions or recovery in the quotes. Propose the most specific shared action one change would address. '
           'Keep different points of failure separate even if symptoms match.'),
}


def _terms(case):
    return bigrams(' '.join(case.get(k, '') for k in ('summary', 'quote', 'support_quote', 'diagnosis_path')))


def shortlist(groups, cases, prior):
    """Reserve places on both sides of the update. Never reopen an unchanged release."""
    retained = {i for g in prior.get('groups', []) for i in g['member_ids']}
    if not retained or prior.get('status') == 'partial':
        return {}
    # One representative per group, including common issues. All members must
    # subsequently pass verification, even when only the representative matched.
    pool = {g['member_ids'][0]: g for g in groups}
    previous = [i for i in pool if i in retained]
    incoming = [i for i in pool if i not in retained]
    if not previous or not incoming:
        return {}
    # Bound work to one window. Only use textual overlap to fetch, never to join.
    sources = {cases[i]['source'] == 'raw' for i in pool}
    if True in sources:
        tokens = {i: _terms(cases[i]) for i in pool}
    else:
        tokens = {i: bigrams(cases[i]['summary'] + ' ' + cases[i].get('diagnosis_path', '')) for i in pool}
    new = set().union(*(tokens[i] for i in incoming))
    old = set().union(*(tokens[i] for i in previous))
    if not new & old and len(sources) < 2:
        return {}

    def rank(ref):
        other = new if ref in retained else old
        return -len(tokens[ref] & other) / max(1, len(tokens[ref]))
    ordered = sorted(pool, key=rank)
    picks = [min(previous, key=rank), min(incoming, key=rank), *ordered]
    return {i: pool[i] for i in list(dict.fromkeys(picks))[:BATCH_SIZE]}


async def reconsider(model, name, cases, groups, unassigned, prior, rules, *, history=()):
    """A second view with no labels or old/new markers. Verified matches keep the existing identity."""
    selected = shortlist(groups, cases, prior)
    # A second pass on the same raw facts can erase a valid separation.
    # Reopen an initial partition only to look across evidence sources.
    initial = not prior.get('groups') and prior.get('status') != 'partial' and len(groups) > 1
    mixed = len({c['source'] == 'raw' for c in cases.values()}) > 1
    if initial and mixed and any(len(g['member_ids']) == 1 for g in groups):
        ordered = sorted(groups, key=lambda g: len(g['member_ids']) != 1)
        # A diagnosis can be the missed singleton even when all raw items already
        # belong to groups. Reserve representatives from both kinds of evidence.
        pool = {g['member_ids'][0]: g for g in ordered}
        sides = [[i for i in pool if (cases[i]['source'] == 'raw') == raw] for raw in (True, False)]
        ranked = [i for pair in zip_longest(*sides) for i in pair if i]
        selected = {i: pool[i] for i in ranked[:BATCH_SIZE]}
        rules += SECOND_LOOK[model.language]
    if len({cases[i].get('trace_id', i) for i in selected}) < 2:
        return {}
    subset = {i: cases[i] for i in selected}
    proposals, unknown, failed, _ = await discover(model, name, subset, {}, rules=rules)
    if failed:
        # This supplementary check cannot invalidate a previously supported partition.
        return {}
    saved = {g['issue_key'] for g in prior.get('groups', [])}
    historical = {g['issue_key'] for g in history}
    fallback = {}
    for proposal in proposals:
        ids = proposal['member_ids']
        if len(ids) < 2:
            continue
        originals = [selected[i] for i in ids]
        anchors = [g for g in originals if g['issue_key'] in saved]
        # A second opinion cannot silently collapse two durable identities.
        owned = [g for g in originals if g['issue_key'] in historical]
        if len(owned) > 1:
            continue
        combined = [i for g in originals for i in g['member_ids']]
        if len({cases[i].get('trace_id', i) for i in combined}) != len(combined):
            continue
        if initial:
            if len({cases[i]['source'] == 'raw' for i in ids}) < 2:
                continue
            anchors = [g for g in originals if len(g['member_ids']) > 1]
            if not anchors:
                anchors = owned or [{**originals[0], 'label': proposal['label']}]
        if len(anchors) != 1:
            continue
        anchor, = anchors
        if owned and owned[0]['issue_key'] != anchor['issue_key']:
            continue
        merged = {**anchor, 'member_ids': combined, 'basis': proposal.get('basis', ''),
                  'priority': min((g['priority'] for g in originals), key=RANK.get)}
        fallback[anchor['issue_key']] = originals
        for item in originals:
            groups.remove(item)
        groups.append(merged)
    for i in unknown if not initial and not mixed else ():
        if len(selected[i]['member_ids']) == 1 and selected[i]['issue_key'] not in saved and cases[i]['source'] not in HUMAN:
            groups.remove(selected[i])
            unassigned.append(i)
    groups.sort(key=lambda g: group_order(g, cases))
    return fallback
