"""Bounded, independent rechecks for supported subsets of rejected proposals."""

from uuid import uuid4

from tracelens.model_runtime.errors import ModelError
from tracelens.observability import log_event

from .grouping import group_order
from .scope import clipped
from .verification import verification_stamp, verify, window_limit


async def verify_subsets(model, cases, groups, unassigned, objections, tested, signals, counterexamples,
                         *, excluded=()):
    """A dissenting member must not make other, consistent observations disappear.

    Never salvage by majority vote. Discard the original label, priority and basis.
    Only consider ungrouped members with explicit positive votes, and require a
    new unanimous check on the exact subset. Never move an established member.
    """
    available = set(unassigned).difference(excluded)
    capacity = window_limit(model)
    proposals = []
    for check in objections:
        if check.get('kind') == 'individual':
            continue
        # An unsupported member (unknown) can also block a sound subset.
        # Exclude it just like a counterexample, without turning uncertainty
        # into a conflict or allowing any positive vote to stand on its own.
        refs = [i for i in check['ids'] if check['roles'].get(i) == 'cause']
        if not (2 <= len(refs) < len(check['ids']) and len(refs) <= capacity and set(refs) <= available):
            continue
        # A raw outlier can be the only non-diagnostic member. The supported
        # diagnoses still deserve an independent check after that outlier leaves.
        if (len({cases[i]['trace_id'] for i in refs}) != len(refs)
                or not any(cases[i]['source'] == 'raw' for i in check['ids'])):
            continue
        proposals.append((refs, len(check['ids'])))
    # A larger subset covers more candidate pairs per member. When the
    # window is full, prioritize reach, then fewer dissenters. Never trim
    # a subset to fit, and never use this ranking as evidence for a merge.
    if sum(len(refs) for refs, _ in proposals) > capacity:
        proposals.sort(key=lambda pair: (-len(pair[0]), pair[1]))
    used = {g['id'] for g in groups}
    for batch in _batches(proposals, available, capacity):
        await _recheck(model, cases, batch, groups, unassigned, objections, tested, signals,
                       counterexamples, used)
    groups.sort(key=lambda g: group_order(g, cases))


def _batches(proposals, available, limit):
    """Pack whole subsets once. A sparse overflow cannot open another window."""
    for extra in (False, True):
        space = limit
        batch = []
        for refs, total in proposals:
            if len(refs) > space or not set(refs) <= available:
                continue
            # Do not spend extra requests on heavily disputed proposals.
            if extra and len(refs) * 2 < total:
                continue
            batch.append(refs)
            available.difference_update(refs)
            space -= len(refs)
            if space < 2:
                break
        if not batch or (extra and space * 2 > limit):
            return
        yield batch


async def _recheck(model, cases, batch, groups, unassigned, objections, tested, signals,
                   counterexamples, used):
    candidates = []
    for refs in batch:
        # Fresh report-local and persistent IDs. No inference of a match to
        # an earlier release from a rejected historical label.
        local = 'G' + str(len(used) + 1)
        while local in used:
            local = 'G' + str(int(local[1:]) + 1)
        used.add(local)
        candidates.append({'id': local, 'issue_key': 'issue-' + uuid4().hex,
                           'label': '', 'priority': 'medium', 'member_ids': refs, 'representative_ids': []})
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
