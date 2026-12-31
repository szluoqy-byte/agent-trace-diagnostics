from collections import Counter
from dataclasses import asdict

import pytest

from tracelens.evaluation.common_issues import Card, Support, measure, summarize
from tracelens.evaluation.common_replay import replay

F = dict(a="x", b="y", c="x", d="y", e="z")
G = {"k": {x: {1} for x in "abcd"}}


def card(name, ids, code="k", at=1):
    return Card(name, code, tuple(Support(x, "supported", (at,)) for x in ids))


def test_partial_group_with_foreign_member_and_wrong_step():
    r = measure(G, F, [card("p", "abce")])
    assert summarize(r)["group_f1"] == .75
    assert (r["tp"], r["unverified"], r["missed_pairs"]) == (3, 3, 3)
    assert summarize(r)["precision"] == .5
    assert measure(G, F, [card("x", "abcd", at=99)])["matched"] == 0


def test_repeated_and_split_cards_do_not_inflate_recall():
    r = measure(G, F, [card("x", "ab"), card("y", "cd"), card("z", "ab")])
    assert (r["tp"], r["duplicate_pairs"], r["matched"]) == (2, 1, 1)
    assert summarize(r)["group_f1"] == pytest.approx(1/3)
    assert r["cross_pairs"] == 4
    assert r["cross_tp"] == 2


def test_two_mechanisms_per_execution_and_singles():
    r = measure({**G, "other": {"a": {2}, "b": {2}}}, F,
                [card("1", "abcd"), card("2", "ab", "other", 2), card("3", "c")])
    assert r["tp"] == 7 and r["fragment_single"] == 1
    assert summarize(r)["group_f1"] == 1


def test_clean_jobs_and_no_cross_version_pairs():
    r = measure({}, F, [])
    assert summarize(r)["group_f1"] is None
    q = measure({}, F, [Card("bad", None, (Support("a", "contradicted", ()),
                                          Support("b", "unclear", ())))])
    assert q["clean_false_cards"] == q["contradicted"] == 1
    assert summarize(q)["group_f1"] == 0
    total = Counter()
    for _ in range(2):
        total.update(measure(G, F, [card("p", "abcd")]))
    assert total["tp"] == 12 and summarize(total)["group_f1"] == 1


@pytest.mark.parametrize("ids", ["", "aa", "az"])
def test_invalid_membership(ids):
    with pytest.raises(ValueError):
        measure(G, F, [card("x", ids)])


def test_replay_sums_jobs_and_keeps_scale_recheck_separate():
    run = dict(cards=[asdict(card("p", "ab"))],
               usage=dict(requests=1, prompt_tokens=7, completion_tokens=3))
    job = dict(part="natural", job="a", families=F, reference=G, versions={"v": run})
    main, scale = replay([job, dict(job, job="b"), dict(job, part="scale")])
    assert main["counts"]["tokens"] == 20 and main["counts"]["tp"] == 2
    assert scale["counts"]["tokens"] == 10 and scale["counts"]["tp"] == 1
    assert main["metrics"]["group_f1"] == pytest.approx(2 / 3)
    with pytest.raises(ValueError, match="duplicate"):
        replay([job, job])
    with pytest.raises(ValueError, match="unpaired"):
        replay([job, dict(job, job="b", versions={"other": run})])
    with pytest.raises(ValueError, match="invalid"):
        replay([dict(job, versions={"v": dict(run, usage={"requests": -1})})])
