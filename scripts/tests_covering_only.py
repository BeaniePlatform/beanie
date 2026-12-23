"""Find tests that cover ONLY a given module or function.

Step 1: run the tests with one coverage context per test function:
    pytest <tests> --no-cov-on-fail -p no:cacheprovider \
        --cov=beanie --cov-branch --cov-context=test
    (pytest-cov writes the context "tests/x.py::test_name|run" per test)

Step 2: classify the tests for a target:
    python scripts/tests_covering_only.py .coverage beanie/_odm/foo.py
    python scripts/tests_covering_only.py .coverage beanie/_odm/foo.py:func_a,func_b

Classes per test that touches the target:
    EXCLUSIVE  every line it covers outside the target is shared
               "baseline" code (lines that at least --common share of all
               tests run, for example init_beanie and document save)
    MIXED      it also covers other code that few other tests cover;
               the "other" column shows how many lines. Do NOT delete.

Setup and fixture lines run in the "setup" phase of the same test id and
are merged with the run phase on purpose.
"""

from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from pathlib import Path

from coverage import CoverageData


def func_lines(path: str, names: list[str]) -> set[int]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    wanted: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in names
        ):
            wanted.update(
                range(node.lineno, (node.end_lineno or node.lineno) + 1)
            )
    return wanted


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("target", help="file or file:func1,func2")
    ap.add_argument("--common", type=float, default=0.5)
    args = ap.parse_args()

    target_file, _, funcs = args.target.partition(":")
    target_file = str(Path(target_file).resolve())
    only_lines = func_lines(target_file, funcs.split(",")) if funcs else None

    data = CoverageData(args.data)
    data.read()
    per_test: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for f in data.measured_files():
        for line, ctxs in data.contexts_by_lineno(f).items():
            for c in ctxs:
                if not c:
                    continue  # import time, no test
                test = c.split("|")[0]
                per_test[test].add((f, line))

    total = len(per_test)
    freq: dict[tuple[str, int], int] = defaultdict(int)
    for lines in per_test.values():
        for key in lines:
            freq[key] += 1
    common = {k for k, n in freq.items() if n >= args.common * total}

    def in_target(key: tuple[str, int]) -> bool:
        f, line = key
        if Path(f).resolve() != Path(target_file):
            return False
        return only_lines is None or line in only_lines

    rows = []
    for test, lines in sorted(per_test.items()):
        tgt = {k for k in lines if in_target(k)}
        if not tgt:
            continue
        other = {k for k in lines if not in_target(k) and k not in common}
        rows.append(
            (
                "EXCLUSIVE" if not other else "MIXED",
                test,
                len(tgt),
                len(other),
            )
        )
    print(f"tests total {total}, shared baseline lines {len(common)}")
    print("class      target_lines other_lines test")
    for cls, test, t, o in sorted(rows):
        print(f"{cls:10} {t:12} {o:11} {test}")


if __name__ == "__main__":
    main()
