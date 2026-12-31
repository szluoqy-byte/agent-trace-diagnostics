"""Recompute common-issue scores from adjudicated jobs without a model or raw logs."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from .common_issues import Card, Support, measure, summarize


def replay(jobs):
    """Each job owns its reference, evidence and equally scoped candidate runs."""
    seen = set()
    variants = {}
    totals = defaultdict(Counter)
    for job in jobs:
        part = job["part"]
        key = part, job["job"]
        if key in seen:
            raise ValueError(f"duplicate job {key}")
        seen.add(key)
        runs = job["versions"]
        if not runs or set(runs) != variants.setdefault(part, set(runs)):
            raise ValueError(f"unpaired versions in {key}")
        reference = {
            code: {trace: set(steps) for trace, steps in members.items()}
            for code, members in job["reference"].items()
        }
        for version, run in runs.items():
            cards = [
                Card(card["name"], card["mechanism"], tuple(
                    Support(member["trace"], member["verdict"], tuple(member["steps"]))
                    for member in card["members"]
                ))
                for card in run["cards"]
            ]
            counts = measure(reference, job["families"], cards)
            for name in ("requests", "prompt_tokens", "completion_tokens"):
                value = run["usage"][name]
                if type(value) is not int or value < 0:
                    raise ValueError(f"invalid {name} in {key}")
                counts[name] = value
            counts["tokens"] = counts["prompt_tokens"] + counts["completion_tokens"]
            totals[part, version].update(counts)
    return [
        dict(part=part, version=version, counts=dict(counts), metrics=summarize(counts))
        for (part, version), counts in totals.items()
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path, help="One adjudicated Agent version per JSON line")
    with parser.parse_args().ledger.open(encoding="utf-8") as f:
        print(json.dumps(replay(json.loads(line) for line in f if line.strip()), indent=2))
