"""Offline scoring of evidence-grounded issue cards within one Agent version.

The semantic review is external. It assigns each card one mechanism (or None)
and an evidence verdict per execution. An execution may support several
different mechanisms. Never pool memberships across jobs.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from typing import Literal


@dataclass(frozen=True)
class Support:
    trace: str
    verdict: Literal["supported", "contradicted", "unclear"]
    steps: tuple[int, ...]


@dataclass(frozen=True)
class Card:
    name: str
    mechanism: str | None
    members: tuple[Support, ...]


def _pairs(traces):
    return combinations(sorted(traces), 2)


def measure(reference: dict[str, dict[str, set[int]]], families: dict[str, str],
            cards: list[Card]) -> Counter:
    """Return additive counts, including the sum of matched group F1 scores."""
    if len({card.name for card in cards}) != len(cards):
        raise ValueError("duplicate card")
    if any(not code or not members or not members.keys() <= families.keys()
           or any(not steps for steps in members.values()) for code, members in reference.items()):
        raise ValueError("empty or unknown reference")
    targets = {k: v for k, v in reference.items() if len(v) >= 2}
    scores = Counter(traces=len(families), jobs=1, gold=len(targets), clean_jobs=int(not targets))
    for members in targets.values():
        for a, b in _pairs(members):
            scores["positive_pairs"] += 1
            scores["cross_pairs"] += int(families[a] != families[b])

    best = defaultdict(float)
    hits = set()
    for card in cards:
        members = {s.trace: s for s in card.members}
        if not members or len(members) != len(card.members) or not members.keys() <= families.keys():
            raise ValueError("missing, duplicated or unknown execution")
        code = card.mechanism
        if code is not None and code not in reference:
            raise ValueError("unknown mechanism")
        gold = reference.get(code, {})
        valid = set()
        bad = set()
        for key, member in members.items():
            if member.verdict not in {"supported", "contradicted", "unclear"}:
                raise ValueError("invalid verdict")
            if member.verdict == "contradicted":
                bad.add(key)
            if member.verdict == "supported" and gold.get(key, set()).intersection(member.steps):
                valid.add(key)
        if len(members) == 1:
            scores["singles"] += 1
            scores["invalid_single"] += int(bool(bad))
            scores["unverified_single"] += int(not valid and not bad)
            scores["fragment_single"] += int(bool(valid) and len(gold) >= 2)
            continue

        scores["predicted"] += 1
        scores["clean_false_cards"] += int(not targets)
        scores["members"] += len(members)
        scores["supported"] += len(valid)
        scores["contaminated"] += int(bool(bad))
        if len(valid) >= 2:
            # One mechanism per card, so the best match per reference is optimal.
            f1 = 2 * len(valid) / (len(gold) + len(members))
            best[code] = max(best[code], f1)
        for a, b in _pairs(members):
            scores["proposed_pairs"] += 1
            identity = (code, a, b)
            if a in bad or b in bad:
                scores["contradicted"] += 1
            elif a not in valid or b not in valid:
                scores["unverified"] += 1
            elif identity in hits:
                scores["duplicate_pairs"] += 1
            else:
                hits.add(identity)
                scores["cross_tp"] += int(families[a] != families[b])
    scores.update(tp=len(hits), matched=len(best), complete=sum(x == 1 for x in best.values()),
                  matched_sum=sum(best.values()), missed_pairs=scores["positive_pairs"] - len(hits),
                  strict_fp=scores["proposed_pairs"] - len(hits))
    return scores


def summarize(counts):
    """Micro-average within a split. Empty denominators are undefined, not perfect."""
    c = Counter(counts)

    def ratio(a, b):
        return a / b if b else None
    return {
        "group_f1": ratio(2 * c["matched_sum"], c["gold"] + c["predicted"]),
        "discovery": ratio(c["matched"], c["gold"]),
        "complete_rate": ratio(c["complete"], c["gold"]),
        "precision": ratio(c["tp"], c["proposed_pairs"]),
        "recall": ratio(c["tp"], c["positive_pairs"]),
        "cross_recall": ratio(c["cross_tp"], c["cross_pairs"]),
        "evidence": ratio(c["supported"], c["members"]),
    }
