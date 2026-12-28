"""One bounded, independent recheck for a supported subset of a rejected proposal."""

from uuid import uuid4

from tracelens.model_runtime.errors import ModelError
from tracelens.observability import log_event

from .grouping import group_order
from .scope import clipped
from .verification import verification_stamp, verify, window_limit


async def verify_subsets(model, cases, groups, unassigned, objections, tested, signals, counterexamples):
    """A dissenting member must not make other, consistent observations disappear.

    Never salvage by majority vote. Discard the original label, priority and basis.
    Only consider ungrouped members with explicit positive votes, and require a
    new unanimous check on the exact subset. Never move an established member.
    """
    available = set(unassigned)
    capacity = window_limit(model)
    candidates = []
    used = {g['id'] for g in groups}
    for check in objections:
        if check.get('kind') == 'individual' or not check.get('conflict'):
            continue
        refs = [i for i in check['ids'] if check['roles'].get(i) == 'cause']
        if not (2 <= len(refs) <= capacity and set(refs) <= available):
            continue
        # A raw outlier can be the only non-diagnostic member. The supported
        # diagnoses still deserve an independent check after that outlier leaves.
        if (len({cases[i]['trace_id'] for i in refs}) != len(refs)
                or not any(cases[i]['source'] == 'raw' for i in check['ids'])):
            continue
        # Fresh report-local and persistent IDs. No inference of a match to
        # an earlier release from a rejected historical label.
        local = 'G' + str(len(used) + 1)
        while local in used:
            local = 'G' + str(int(local[1:]) + 1)
        used.add(local)
        candidates.append({'id': local, 'issue_key': 'issue-' + uuid4().hex,
                           'label': '', 'priority': 'medium', 'member_ids': refs, 'representative_ids': []})
        capacity -= len(refs)
        available.difference_update(refs)
        if capacity < 2:
            break
    if not candidates:
        return
    try:
        _, rejected = await verify(model, cases, candidates, [], signals, {}, check_events=False,
                                   counterexamples=counterexamples)
    except ModelError:
        # This optional recheck can never replace or undo a prior rejection on error.
        log_event('discovery.subset_check_failed', level='WARNING', candidate_count=len(candidates))
        return
    objections.extend(rejected)
    for group in candidates:
        proof = group['verification']
        group['label'] = clipped(proof['behavior'], 100)
        proof['stamp'] = verification_stamp(group, cases, signals, counterexamples)
        for ref in group['member_ids']:
            unassigned.remove(ref)
            tested.setdefault(ref, []).append(group['issue_key'])
        groups.append(group)
    groups.sort(key=lambda g: group_order(g, cases))
