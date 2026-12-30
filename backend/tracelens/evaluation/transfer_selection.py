"""Training-only tests of source transfer. Never read model credentials, split names or grading keys."""

from . import action_owner, intervention_rank as rank


def features(trace, record, shared, local):
    """Expand an engine's R50 pre-decision signals to all eligible actions, without its verdict."""
    common = rank.Common(shared.anchors, shared.changes, shared.checks, ())
    actions = rank.features(trace, record.engine, record.report, record.previous, common)
    links = action_owner.pairs(trace)
    submitted = {s for s, _ in links.values()}
    hints = set(record.previous.get("candidates", ()))
    for step, row in actions.items():
        row.update(local.get(step, {}))
        if step in submitted:
            row["executed"] = 1.0
        if step in links:
            row["output"] = 1.0
        if step in hints:
            row["local_hint"] = 1.0
        if step in local:
            row["nominee"] = 1.0
    return actions


def choose(version, prior, rows, weights):
    """Test changing an R61 choice. Ties always retain the existing step."""
    if not 64 <= version <= 71:
        raise ValueError("Unsupported transfer experiment")
    head = prior["step"]
    if head is None or head not in rows:
        return head
    pool = rows
    if version in (64, 66):
        pool = {step: rows[step] for step in prior["candidates"] if step in rows}
        if head not in pool:
            return head
    best = rank.ordered(pool, weights, head)[0]
    if best == head or version in (64, 65):
        return best
    old, new = rows[head], rows[best]
    if version in (66, 67):
        return best if rank.score(weights, new) - rank.score(weights, old) >= 1 else head
    if any(old.get(k) for k in ("strong", "corroborated", "edit", "agreement")):
        return head
    if version == 68:
        return best
    if version == 69:
        supported = new.get("local_hint") and any(new.get(k) for k in ("executed", "reply", "strong"))
    elif version == 70:
        supported = new.get("previous") and new.get("native")
    else:
        supported = new.get("local_hint") and new.get("corroborated")
    return best if supported else head
