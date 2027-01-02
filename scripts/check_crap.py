#!/usr/bin/env python3
"""Enforce a CRAP score ceiling on changed production functions."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

from radon.complexity import cc_visit
from radon.visitors import Class, Function


def crap_score(complexity: int, coverage: float) -> float:
    if complexity < 1:
        raise ValueError("complexity must be positive")
    if not 0.0 <= coverage <= 1.0:
        raise ValueError("coverage must be between 0 and 1")
    return complexity**2 * (1.0 - coverage) ** 3 + complexity


def functions_in(source: str) -> list[Function]:
    blocks = cc_visit(source)
    functions = {(block.name, block.lineno): block for block in blocks if isinstance(block, Function)}
    for block in blocks:
        if isinstance(block, Class):
            functions.update({(method.name, method.lineno): method for method in block.methods})
    return list(functions.values())


def changed_source_files(base: str) -> list[Path]:
    result = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "--diff-filter=ACMRT",
            f"{base}...HEAD",
            "--",
            "src/strategos",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return [Path(name) for name in result.stdout.splitlines() if name.endswith(".py")]


def changed_line_numbers(diff: str) -> set[int]:
    changed: set[int] = set()
    for line in diff.splitlines():
        if not line.startswith("@@"):
            continue
        header = line.split("@@", 2)[1]
        new_range = header.split("+", 1)[1].split()[0]
        start_text, _, count_text = new_range.partition(",")
        start = int(start_text)
        count = int(count_text) if count_text else 1
        changed.update(range(start, start + count))
    return changed


def changed_function_lines(base: str, path: Path) -> set[int]:
    result = subprocess.run(
        ["git", "diff", "--unified=0", f"{base}...HEAD", "--", path.as_posix()],
        check=True,
        capture_output=True,
        text=True,
    )
    return changed_line_numbers(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("coverage_json", type=Path)
    parser.add_argument("--base", default=os.environ.get("CRAP_BASE_SHA"))
    parser.add_argument("--max-score", type=float, default=50.0)
    args = parser.parse_args()
    if not args.base:
        parser.error("--base or CRAP_BASE_SHA is required")

    report = json.loads(args.coverage_json.read_text(encoding="utf-8"))
    coverage_by_path = {
        path.replace("\\", "/"): data
        for path, data in report["files"].items()
    }
    files = changed_source_files(args.base)
    if not files:
        print("CRAP gate: no changed production Python modules.")
        return 0

    violations: list[tuple[float, Path, int, str]] = []
    for path in files:
        coverage_data = coverage_by_path.get(path.as_posix())
        if coverage_data is None:
            raise RuntimeError(f"No coverage data found for changed module: {path}")
        changed_lines = changed_function_lines(args.base, path)
        coverage_by_line = {
            function["start_line"]: function["summary"]["percent_covered"] / 100.0
            for function in coverage_data["functions"].values()
        }
        functions = functions_in(path.read_text(encoding="utf-8"))
        functions = [
            function for function in functions
            if any(function.lineno <= line <= function.endline for line in changed_lines)
        ]
        if not functions:
            print(f"{path}: no changed Python functions.")
            continue
        for function in functions:
            coverage = coverage_by_line.get(function.lineno, 0.0)
            score = crap_score(function.complexity, coverage)
            print(
                f"{path}:{function.lineno} {function.name}: "
                f"CRAP {score:.1f} (CC {function.complexity}, coverage {coverage:.0%})"
            )
            if score > args.max_score:
                violations.append((score, path, function.lineno, function.name))

    if violations:
        print(f"CRAP gate failed: {len(violations)} function(s) exceed {args.max_score:.1f}.")
        return 1
    print(f"CRAP gate passed: changed-function scores are at most {args.max_score:.1f}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
