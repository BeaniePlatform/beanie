"""Coverage-context test map and affected-test selection.

Build a source-to-test JSON map from a coverage.py sqlite `.coverage` database
recorded with `--cov-context=test`, select affected test files for a diff or
explicit file list, and count selection misses against failed tests:

    python scripts/test_map.py build --coverage .coverage -o test_map.json
    python scripts/test_map.py select --map test_map.json --base home/v3
    python scripts/test_map.py misses --selected sel.json --failed tests/a.py

`select` exits 3 (and names the files on stderr) when a changed file is
neither a test file nor in the map: a source that no test covers, or a file
that is not Python (a JSON table, a template, Rust), which a coverage map
cannot hold. The selected tests are still printed; an empty selection with
exit 0 means nothing changed that needs a test.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing
from pathlib import Path

from git_run import GitError, git, normalize_repo_path
from pydantic import BaseModel, ConfigDict, TypeAdapter

__all__ = [
    "GitError",
    "MissReport",
    "Selection",
    "TestMapError",
    "build_map",
    "changed_files",
    "count_misses",
    "main",
    "read_map",
    "read_selection",
    "select_tests",
]

EXIT_UNMAPPED = 3
MISSING_HINT = (
    "no test is known for these files, so run the tests of their area by "
    "hand (a coverage map holds Python sources only)"
)
CONTEXT_PHASES = frozenset({"run", "setup", "teardown"})
MAP_ADAPTER = TypeAdapter(dict[str, list[str]])


class TestMapError(Exception):
    """The coverage database, test map, or selection file cannot be used."""

    def __init__(self, message: str, *, hint: str) -> None:
        self.hint = hint
        super().__init__(f"{message}. Hint: {hint}")


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tests: list[str]
    missing_sources: list[str]


class MissReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_count: int
    failed_count: int
    missed: list[str]
    missed_count: int


def _test_file_of(raw_context: str, repo_root: Path) -> str | None:
    """Extract the normalized repo-relative test file path from a coverage context."""
    text = raw_context.strip()
    if not text:
        return None
    head, sep, phase = text.rpartition("|")
    nodeid = head if sep and phase in CONTEXT_PHASES else text
    return normalize_repo_path(nodeid.split("::", 1)[0], repo_root)


def _is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )


def _read_coverage_pairs(
    coverage_path: Path,
) -> list[tuple[str, str]]:
    if not coverage_path.is_file():
        raise TestMapError(
            f"Coverage database not found: {coverage_path}",
            hint="Run pytest with --cov-context=test to create .coverage.",
        )
    try:
        with closing(sqlite3.connect(coverage_path)) as con:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if (
                "file" not in tables
                or "context" not in tables
                or not ({"line_bits", "arc"} & tables)
            ):
                raise TestMapError(
                    f"Missing coverage context tables in {coverage_path}",
                    hint="Run pytest with --cov-context=test to record test contexts.",
                )
            pairs: list[tuple[str, str]] = []
            if "line_bits" in tables:
                rows = con.execute(
                    """
                    SELECT f.path, c.context, l.numbits
                    FROM line_bits l
                    JOIN file f ON l.file_id = f.id
                    JOIN context c ON l.context_id = c.id
                    """
                ).fetchall()
                for path, context, numbits in rows:
                    if numbits and any(numbits):
                        pairs.append((path, context))
            if "arc" in tables:
                rows = con.execute(
                    """
                    SELECT DISTINCT f.path, c.context
                    FROM arc a
                    JOIN file f ON a.file_id = f.id
                    JOIN context c ON a.context_id = c.id
                    """
                ).fetchall()
                pairs.extend(rows)
            return pairs
    except sqlite3.DatabaseError as error:
        raise TestMapError(
            f"Invalid coverage sqlite database: {coverage_path}: {error}",
            hint="Regenerate it by running pytest with --cov-context=test.",
        ) from error


def build_map(coverage_path: Path, repo: Path) -> dict[str, list[str]]:
    """Build `source_file -> sorted test files` from a `.coverage` sqlite DB."""
    repo_root = repo.resolve()
    mapping: dict[str, set[str]] = defaultdict(set)
    for raw_file, raw_context in _read_coverage_pairs(coverage_path):
        test_file = _test_file_of(raw_context, repo_root)
        source_file = normalize_repo_path(raw_file, repo_root)
        if test_file is not None and source_file is not None:
            mapping[source_file].add(test_file)
    return {src: sorted(tests) for src, tests in sorted(mapping.items())}


def read_map(map_path: Path) -> dict[str, list[str]]:
    """Load and validate a JSON test map."""
    if not map_path.is_file():
        raise TestMapError(
            f"Test map not found: {map_path}",
            hint="Generate it with: python scripts/test_map.py build -o test_map.json.",
        )
    return MAP_ADAPTER.validate_json(map_path.read_text(encoding="utf-8"))


def changed_files(repo: Path, base: str) -> list[str]:
    """Changed files on the branch vs `base` (committed plus working tree)."""
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    out = git(repo, "diff", "--name-only", "--no-renames", merge_base)
    return [line.strip() for line in out.splitlines() if line.strip()]


def select_tests(
    test_map: Mapping[str, Sequence[str]],
    changed: Sequence[str],
    *,
    repo: Path | None = None,
) -> Selection:
    """Select affected test files and report changed files (any kind) that are neither tests nor in `test_map`."""
    repo_root = (repo or Path.cwd()).resolve()
    selected: set[str] = set()
    missing: set[str] = set()
    for raw in changed:
        norm = normalize_repo_path(raw, repo_root)
        if norm is None:
            continue
        if _is_test_file(norm):
            selected.add(norm)
            continue
        mapped = test_map.get(norm)
        if mapped is not None:
            for entry in mapped:
                test_file = _test_file_of(entry, repo_root)
                if test_file is not None:
                    selected.add(test_file)
        else:
            missing.add(norm)
    return Selection(tests=sorted(selected), missing_sources=sorted(missing))


def read_selection(path: Path) -> list[str]:
    """Read selected test files from `select` output (JSON or plain lines)."""
    if not path.is_file():
        raise TestMapError(
            f"Selection file not found: {path}",
            hint="Generate it with: python scripts/test_map.py select --map test_map.json.",
        )
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("{"):
        return Selection.model_validate_json(text).tests
    return [line.strip() for line in text.splitlines() if line.strip()]


def count_misses(
    selected: Sequence[str],
    failed: Sequence[str],
    *,
    repo: Path | None = None,
) -> MissReport:
    """Count failed test files that were not included in `selected`."""
    repo_root = (repo or Path.cwd()).resolve()
    selected_set = {
        norm
        for item in selected
        if (norm := _test_file_of(item, repo_root)) is not None
    }
    failed_set = {
        norm
        for item in failed
        if (norm := _test_file_of(item, repo_root)) is not None
    }
    missed = sorted(failed_set - selected_set)
    return MissReport(
        selected_count=len(selected_set),
        failed_count=len(failed_set),
        missed=missed,
        missed_count=len(missed),
    )


def _run_build(args: argparse.Namespace) -> int:
    mapping = build_map(args.coverage, args.repo)
    rendered = json.dumps(mapping, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


def _run_select(args: argparse.Namespace) -> int:
    test_map = read_map(args.map)
    changed = (
        changed_files(args.repo, args.base)
        if args.base is not None
        else args.files
    )
    selection = select_tests(test_map, changed, repo=args.repo)
    if args.json:
        print(json.dumps(selection.model_dump(), indent=2))
    else:
        for test in selection.tests:
            print(test)
    if selection.missing_sources:
        print(
            "missing from test map: "
            + ", ".join(selection.missing_sources)
            + f". Hint: {MISSING_HINT}",
            file=sys.stderr,
        )
        return EXIT_UNMAPPED
    return 0


def _run_misses(args: argparse.Namespace) -> int:
    selected = read_selection(args.selected)
    report = count_misses(selected, args.failed, repo=args.repo)
    if args.json:
        print(json.dumps(report.model_dump(), indent=2))
        return 0
    for test in report.missed:
        print(test)
    print(
        f"missed: {report.missed_count} of {report.failed_count} failed "
        f"(selected: {report.selected_count})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)

    build_p = sub.add_parser(
        "build", help="Build JSON test map from .coverage"
    )
    build_p.add_argument("--coverage", type=Path, default=Path(".coverage"))
    build_p.add_argument("--repo", type=Path, default=Path.cwd())
    build_p.add_argument("-o", "--output", type=Path)

    sel_p = sub.add_parser("select", help="Select affected test files")
    sel_p.add_argument("--map", type=Path, required=True)
    sel_p.add_argument("--repo", type=Path, default=Path.cwd())
    sel_src = sel_p.add_mutually_exclusive_group(required=True)
    sel_src.add_argument("--base", help="Base git ref to diff against")
    sel_src.add_argument("--files", nargs="+", help="Explicit changed files")
    sel_p.add_argument("--json", action="store_true")

    miss_p = sub.add_parser(
        "misses", help="Count failed tests missed by select"
    )
    miss_p.add_argument("--selected", type=Path, required=True)
    miss_p.add_argument("--failed", nargs="*", default=[])
    miss_p.add_argument("--repo", type=Path, default=Path.cwd())
    miss_p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.command == "build":
        return _run_build(args)
    if args.command == "select":
        return _run_select(args)
    return _run_misses(args)


if __name__ == "__main__":
    sys.exit(main())
