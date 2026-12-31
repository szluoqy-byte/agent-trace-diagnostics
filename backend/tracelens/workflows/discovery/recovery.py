"""Recheck omitted mechanisms without reopening previously resolved issues."""

from collections import defaultdict
from uuid import uuid4

from tracelens.model_runtime.errors import ModelError
from tracelens.observability import log_event
from tracelens.quality import call_evidence

from . import delivery, receipts, witness
from .dependencies import Dependencies
from .grouping import group_order
from .raw import digest
from .scope import clipped
from .verification import verification_stamp, verify, window_limit

MAX_CHECKS = 5


def candidates(sources, completed, loader, language, available):
    runs = defaultdict(dict)
    claims = delivery.Claims(language)
    dependencies = Dependencies(language, available)
    if not loader or not completed:
        return
    for source in sources:
        tid = source['trace_id']
        if not source.get('pending') or source.get('diagnosis_digest') or tid not in completed:
            continue
        data = loader(tid)
        if not data or digest(data) != source['digest']:
            raise ModelError('原始轨迹或业务分析已变化，请刷新版本范围。')
        claims.observe(source, data, completed[tid]['samples'])
        dependencies.observe(source, data, completed[tid]['samples'])
        known = {s['id'] for s in completed[tid]['samples']}
        extra = False
        for signature, steps in receipts.episodes(data['messages']):
            candidate = receipts.candidate(source, data['messages'], steps, completed[tid]['samples'], language)
            if candidate:
                if candidate['id'] not in known:
                    if extra:
                        continue
                    extra = True
                    candidate.update(task_description=clipped(data.get('task_description'), 240),
                                     outcome_deviation=clipped(data.get('outcome_deviation'), 240))
                runs[signature][tid] = candidate
    for rows in sorted(runs.values(), key=len, reverse=True):
        if len(rows) > 1:
            yield rows, receipts.FOCUS[language]
    yield from claims.proposals()
    yield from dependencies.proposals()


def _nominate(rows, groups, blocked, capacity):
    """Choose before asking. Include every member of at most one accepted issue."""
    proposed = {s['id']: s for s in rows.values() if s['id'] not in blocked}
    if capacity < 2 or len(proposed) < 2 or len({s['trace_id'] for s in proposed.values()}) != len(proposed):
        return {}, None
    overlaps = [g for g in groups if proposed.keys() & set(g['member_ids'])]
    if len(overlaps) > 1:
        return {}, None
    original = overlaps[0] if overlaps else None
    anchors = set(original['member_ids']) if original else set()
    if not anchors < proposed.keys() or len(anchors) >= capacity:
        return {}, None
    if len(proposed) > capacity:
        # Spread nominations across import order. Unseen executions get no vote.
        new = [i for i in proposed if i not in anchors]
        count = capacity - len(anchors)
        chosen = {new[j * (len(new) - 1) // max(1, count - 1)] for j in range(count)}
        proposed = {i: v for i, v in proposed.items() if i in anchors or i in chosen}
    return proposed, original


async def _extend(model, cases, additions, signals, counterexamples):
    # Reverify all members without the old label. Never mutate the accepted group on failure.
    pending = [dict(id='G1', issue_key='', priority='medium', member_ids=list(additions), label='')]
    try:
        await verify(model, cases | additions, pending, [], signals, {}, check_events=False,
                     counterexamples=counterexamples)
    except ModelError:
        log_event('discovery.extension_check_failed', level='WARNING', candidate_count=len(additions))
        return {}
    return pending[0]['verification'] if pending else {}


def _proposal(groups, original, proof, additions):
    ids = {g['id'] for g in groups}
    local = len(ids) + 1
    while f'G{local}' in ids:
        local += 1
    identity = ({k: original[k] for k in ('id', 'issue_key', 'priority')} if original else
                dict(id=f'G{local}', issue_key='issue-' + uuid4().hex, priority='medium'))
    return dict(**identity, member_ids=list(additions), representative_ids=[], verification=proof,
                label=clipped(proof['behavior'], 100),
                basis=clipped(' · '.join(proof[k] for k in ('trigger', 'behavior', 'intervention')), 240))


async def recover(model, sources, completed, loader, cases, groups, unassigned,
                  tested, signals, counterexamples, excluded, hints=None):
    episodes = candidates(sources, completed, loader, model.language, set(unassigned) - excluded)
    capacity = window_limit(model)
    remaining = MAX_CHECKS
    # One additional check per release for a twice-supported, still mixed subset.
    reserve = 1
    blocked = set(excluded)
    staged = []
    for rows, focus in episodes:
        if not remaining:
            break
        additions, original = _nominate(rows, groups, blocked, capacity)
        # Shrink only unjudged nominations. A recheck has to keep every
        # supporter, even if its counterexamples no longer fit the budget.
        while additions and not original and not witness.fits(additions, counterexamples):
            additions, original = _nominate(rows, groups, blocked, len(additions) - 1)
        if not additions:
            continue
        remaining -= 1
        if original:
            proof = await _extend(model, cases, additions, signals, counterexamples)
        else:
            proof = await witness.check(model, focus, additions, counterexamples, cases)
            for depth in range(2):
                voters = set(proof.get('supported', ()))
                if not 2 <= len(voters) < len(additions):
                    break
                if depth == 0 and remaining:
                    remaining -= 1
                elif depth == 1 and reserve:
                    reserve -= 1
                else:
                    break
                # Only strictly shrinking, explicitly supported sets. A fresh
                # unanimous decision is required even after two positive votes.
                additions = {i: row for i, row in additions.items() if i in voters}
                proof = await witness.check(model, focus, additions, counterexamples, cases)
        if not proof or 'supported' in proof:
            continue
        proposal = _proposal(groups, original, proof, additions)
        if original:
            groups.remove(original)
        for ref, sample in additions.items():
            if ref not in cases:
                sample = {k: v for k, v in sample.items() if k not in ('eligible_steps', 'execution_facts')}
                staged.append(sample)
                cases[ref] = sample
            if ref in unassigned:
                unassigned.remove(ref)
            if proposal['issue_key'] not in tested.setdefault(ref, []):
                tested[ref].append(proposal['issue_key'])
        projected = call_evidence.project(hints, list(cases.values())) if hints is not None else signals
        proof['stamp'] = verification_stamp(proposal, cases, projected, counterexamples)
        groups.append(proposal)
        blocked.update(additions)
    # Leave the original observations intact at every resumable request boundary.
    for sample in staged:
        tid = sample['trace_id']
        # The top-level mapping is a shallow copy of the last checkpoint.
        entry = completed[tid]
        completed[tid] = {**entry, 'samples': [*entry['samples'], sample]}
    groups.sort(key=lambda g: group_order(g, cases))
