#!/usr/bin/env python3
"""Fail CI when the scoped Mutmut run has an insufficient mutation score."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


RESULT_KEYS = (
    "killed",
    "survived",
    "no_tests",
    "skipped",
    "suspicious",
    "timeout",
    "check_was_interrupted_by_user",
    "segfault",
    "caught_by_type_check",
)


def mutation_score(stats: dict[str, Any]) -> float:
    total = int(stats["total"])
    accounted = sum(int(stats.get(key, 0)) for key in RESULT_KEYS)
    if total < 1 or accounted < 1:
        raise ValueError("Mutmut reported no completed mutants")
    if accounted > total:
        raise ValueError(f"Mutmut results exceed the reported total: {accounted} of {total}")
    denominator = accounted - int(stats.get("skipped", 0))
    if denominator < 1:
        raise ValueError("Mutmut reported no non-skipped mutants")
    return 100.0 * int(stats["killed"]) / denominator


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stats", type=Path, default=Path(".mutmut-cache/mutmut-cicd-stats.json"))
    parser.add_argument("--min-score", type=float, default=75.0)
    args = parser.parse_args()
    stats = json.loads(args.stats.read_text(encoding="utf-8"))
    try:
        score = mutation_score(stats)
    except ValueError as exc:
        parser.error(str(exc))
    accounted = sum(int(stats.get(key, 0)) for key in RESULT_KEYS)
    print(
        f"Mutation score: {score:.1f}% "
        f"({stats['killed']} killed, {stats['survived']} survived, "
        f"{stats['no_tests']} without tests, {stats['timeout']} timed out; "
        f"{accounted} of {stats['total']} mutants completed)"
    )
    if score < args.min_score:
        print(f"Mutation gate failed: required at least {args.min_score:.1f}%.")
        return 1
    print(f"Mutation gate passed: minimum is {args.min_score:.1f}%.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
