"""Diff-based AST mutation self-check.

Find single-line/expression Python AST mutations only on lines changed vs a
git base ref (optionally filtered to covered lines in a `.coverage` sqlite DB),
list candidates with `--dry-run`, or run a test command per mutant while
restoring original file bytes in `try/finally` (also on SIGTERM, SIGHUP and
SIGINT):

    python scripts/diff_mutate.py --base home/v3 --dry-run
    python scripts/diff_mutate.py --base home/v3 --coverage .coverage \
        --cmd "pytest tests/ci/test_diff_mutate.py" --timeout 600

The command must pass (exit 0) on the unmutated source first, else the run
stops with exit 2: a command that fails or is mistyped would kill every
mutant. A mutant is KILLED when the command exits non-zero, TIMEOUT (counted
as killed) when it runs longer than `--timeout` seconds (default 900),
SURVIVED when it exits 0. An exit of 126 or 127 on a mutant (the command
cannot be run) is an error, exit 2. Exit codes: 0 all killed, 1 a mutant
survived, 2 an error.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tokenize
from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import closing, contextmanager
from itertools import pairwise
from pathlib import Path
from typing import Literal, NamedTuple

from coverage import CoverageData
from coverage.exceptions import DataError
from git_run import GitError, git, normalize_repo_path
from pydantic import BaseModel, ConfigDict

__all__ = [
    "DiffMutateError",
    "GitError",
    "Mutation",
    "MutationOutcome",
    "MutationReport",
    "apply_mutation",
    "changed_lines",
    "collect_mutations",
    "covered_lines",
    "find_mutations",
    "main",
    "run_mutations",
]

DEFAULT_TIMEOUT = 900.0
# The shell's "cannot execute" and "command not found": not a test failure.
NOT_RUNNABLE = frozenset({126, 127})
EXIT_MEANING = {
    126: " (exit 126: the command cannot be executed)",
    127: " (exit 127: the command was not found)",
}
EXIT_SIGNALS = (signal.SIGTERM, signal.SIGHUP)

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

COMPARE_FLIPS: dict[type[ast.cmpop], tuple[str, str]] = {
    ast.Eq: ("==", "!="),
    ast.NotEq: ("!=", "=="),
    ast.Lt: ("<", "<="),
    ast.LtE: ("<=", "<"),
    ast.Gt: (">", ">="),
    ast.GtE: (">=", ">"),
    ast.In: ("in", "not in"),
    ast.NotIn: ("not in", "in"),
    ast.Is: ("is", "is not"),
    ast.IsNot: ("is not", "is"),
}

BOOLOP_FLIPS: dict[type[ast.boolop], tuple[str, str]] = {
    ast.And: ("and", "or"),
    ast.Or: ("or", "and"),
}

OP_TOKEN_TYPES = frozenset({tokenize.OP, tokenize.NAME})


class DiffMutateError(Exception):
    """The diff, coverage database, source file, or command cannot be used."""

    def __init__(self, message: str, *, hint: str) -> None:
        self.hint = hint
        super().__init__(f"{message}. Hint: {hint}")


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    line: int
    start: int
    end: int
    before: str
    after: str


class MutationOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    line: int
    before: str
    after: str
    status: Literal["CANDIDATE", "KILLED", "TIMEOUT", "SURVIVED"]
    exit_code: int | None = None


class MutationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dry_run: bool
    total: int
    killed: int
    survived: int
    survivors: list[MutationOutcome]
    outcomes: list[MutationOutcome]


class _Token(NamedTuple):
    line: int
    start: int
    end: int
    text: str


def changed_lines(
    repo: Path,
    base: str,
    paths: Sequence[str] = (),
) -> dict[str, list[int]]:
    """Changed Python line numbers per repo-relative path vs `base`."""
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    diff_args = [
        "-c",
        "core.quotepath=false",
        "diff",
        "--unified=0",
        "--no-renames",
        merge_base,
    ]
    if paths:
        diff_args.extend(["--", *paths])
    out = git(repo, *diff_args)

    lines_by_file: dict[str, set[int]] = defaultdict(set)
    current: str | None = None
    for line in out.splitlines():
        if line.startswith("+++ "):
            target = line[4:]
            if target.startswith("b/"):
                rel = target[2:]
                is_py = rel.endswith(".py")
                skip_test = not paths and Path(rel).parts[0] == "tests"
                current = rel if is_py and not skip_test else None
            else:
                current = None
            continue
        if current is None:
            continue
        matched = HUNK_RE.match(line)
        if matched is None:
            continue
        start = int(matched.group(1))
        count = 1 if matched.group(2) is None else int(matched.group(2))
        if count > 0:
            lines_by_file[current].update(range(start, start + count))
    return {
        path: sorted(lines) for path, lines in sorted(lines_by_file.items())
    }


def covered_lines(coverage_path: Path, repo: Path) -> dict[str, set[int]]:
    """Read covered line numbers per repo-relative path from a `.coverage` sqlite DB."""
    if not coverage_path.is_file():
        raise DiffMutateError(
            f"Coverage database not found: {coverage_path}",
            hint="Run pytest with --cov to create .coverage.",
        )
    repo_root = repo.resolve()
    data = CoverageData(basename=str(coverage_path))
    try:
        with closing(sqlite3.connect(coverage_path)) as con:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        if "coverage_schema" not in tables:
            raise DiffMutateError(
                f"Missing coverage tables in {coverage_path}",
                hint="Run pytest with --cov to record coverage.",
            )
        data.read()
    except (DataError, sqlite3.DatabaseError) as error:
        raise DiffMutateError(
            f"Invalid coverage sqlite database: {coverage_path}: {error}",
            hint="Regenerate it by running pytest with --cov.",
        ) from error

    covered: dict[str, set[int]] = defaultdict(set)
    for raw_path in data.measured_files():
        norm = normalize_repo_path(raw_path, repo_root)
        if norm is None:
            continue
        lines = data.lines(raw_path)
        if lines:
            covered[norm].update(lines)
    return dict(covered)


def _line_byte_starts(source_bytes: bytes) -> list[int]:
    starts = [0]
    for raw_line in source_bytes.splitlines(keepends=True):
        starts.append(starts[-1] + len(raw_line))
    return starts


def _tokenize_ops(
    source_bytes: bytes, line_starts: Sequence[int]
) -> list[_Token]:
    raw_lines = source_bytes.splitlines()
    tokens: list[_Token] = []
    for tok in tokenize.tokenize(io.BytesIO(source_bytes).readline):
        if tok.type not in OP_TOKEN_TYPES:
            continue
        start_line, start_col = tok.start
        end_line, end_col = tok.end
        start_b = line_starts[start_line - 1] + len(
            raw_lines[start_line - 1]
            .decode("utf-8")[:start_col]
            .encode("utf-8")
        )
        end_b = line_starts[end_line - 1] + len(
            raw_lines[end_line - 1].decode("utf-8")[:end_col].encode("utf-8")
        )
        tokens.append(
            _Token(line=start_line, start=start_b, end=end_b, text=tok.string)
        )
    return tokens


def _find_op_span(
    tokens: Sequence[_Token],
    gap_start: int,
    gap_end: int,
    op_text: str,
) -> tuple[int, int, int]:
    gap = [t for t in tokens if gap_start <= t.start and t.end <= gap_end]
    parts = op_text.split()
    width = len(parts)
    return next(
        (gap[idx].line, gap[idx].start, gap[idx + width - 1].end)
        for idx in range(len(gap) - width + 1)
        if [t.text for t in gap[idx : idx + width]] == parts
    )


class _MutationVisitor(ast.NodeVisitor):
    def __init__(
        self,
        path: str,
        source_bytes: bytes,
        target_lines: Collection[int],
        line_starts: Sequence[int],
        tokens: Sequence[_Token],
    ) -> None:
        self.path = path
        self.source_bytes = source_bytes
        self.target_lines = target_lines
        self.line_starts = line_starts
        self.tokens = tokens
        self.mutations: list[Mutation] = []

    def _abs_byte(self, line: int, col: int) -> int:
        return self.line_starts[line - 1] + col

    def _slice_text(self, start: int, end: int) -> str:
        return self.source_bytes[start:end].decode("utf-8")

    def _visit_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        for child in (*node.decorator_list, node.args, *node.body):
            self.visit(child)

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.target)
        if node.value is not None:
            self.visit(node.value)

    def visit_arg(self, node: ast.arg) -> None:
        return None

    def _emit_operator_mutation(
        self,
        left: ast.expr,
        right: ast.expr,
        before_op: str,
        after_op: str,
    ) -> None:
        assert left.end_lineno is not None
        assert left.end_col_offset is not None
        gap_start = self._abs_byte(left.end_lineno, left.end_col_offset)
        gap_end = self._abs_byte(right.lineno, right.col_offset)
        op_line, op_start, op_end = _find_op_span(
            self.tokens, gap_start, gap_end, before_op
        )
        if op_line in self.target_lines:
            self.mutations.append(
                Mutation(
                    path=self.path,
                    line=op_line,
                    start=op_start,
                    end=op_end,
                    before=self._slice_text(op_start, op_end),
                    after=after_op,
                )
            )

    def visit_Compare(self, node: ast.Compare) -> None:
        self.generic_visit(node)
        for index, op in enumerate(node.ops):
            before_op, after_op = COMPARE_FLIPS[type(op)]
            left = node.left if index == 0 else node.comparators[index - 1]
            right = node.comparators[index]
            self._emit_operator_mutation(left, right, before_op, after_op)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self.generic_visit(node)
        before_op, after_op = BOOLOP_FLIPS[type(node.op)]
        for left, right in pairwise(node.values):
            self._emit_operator_mutation(left, right, before_op, after_op)

    def _single_line_span(
        self, node: ast.expr | ast.stmt
    ) -> tuple[int, int] | None:
        if (
            node.lineno not in self.target_lines
            or node.end_lineno != node.lineno
        ):
            return None
        assert node.end_col_offset is not None
        return (
            self._abs_byte(node.lineno, node.col_offset),
            self._abs_byte(node.lineno, node.end_col_offset),
        )

    def visit_Constant(self, node: ast.Constant) -> None:
        if type(node.value) is bool and (span := self._single_line_span(node)):
            start, end = span
            self.mutations.append(
                Mutation(
                    path=self.path,
                    line=node.lineno,
                    start=start,
                    end=end,
                    before=self._slice_text(start, end),
                    after="False" if node.value else "True",
                )
            )

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        self.generic_visit(node)
        if isinstance(node.op, ast.Not) and (
            span := self._single_line_span(node)
        ):
            start, end = span
            before = self._slice_text(start, end)
            self.mutations.append(
                Mutation(
                    path=self.path,
                    line=node.lineno,
                    start=start,
                    end=end,
                    before=before,
                    after=before[3:].lstrip(),
                )
            )

    def visit_Return(self, node: ast.Return) -> None:
        self.generic_visit(node)
        if node.value is None:
            return
        if isinstance(node.value, ast.Constant) and node.value.value is None:
            return
        if span := self._single_line_span(node):
            start, end = span
            self.mutations.append(
                Mutation(
                    path=self.path,
                    line=node.lineno,
                    start=start,
                    end=end,
                    before=self._slice_text(start, end),
                    after="return None",
                )
            )


def find_mutations(
    source: str, path: str, target_lines: Collection[int]
) -> list[Mutation]:
    """Find single-line/expression AST mutations on `target_lines` of `source`."""
    source_bytes = source.encode("utf-8")
    try:
        tree = ast.parse(source_bytes)
    except SyntaxError as error:
        raise DiffMutateError(
            f"Syntax error in {path} at line {error.lineno}: {error.msg}",
            hint="Fix the Python syntax error before running diff_mutate.",
        ) from error
    line_starts = _line_byte_starts(source_bytes)
    tokens = _tokenize_ops(source_bytes, line_starts)
    visitor = _MutationVisitor(
        path=path,
        source_bytes=source_bytes,
        target_lines=target_lines,
        line_starts=line_starts,
        tokens=tokens,
    )
    visitor.visit(tree)
    return sorted(visitor.mutations, key=lambda m: (m.line, m.start))


def apply_mutation(source_bytes: bytes, mutation: Mutation) -> bytes:
    """Apply `mutation` to `source_bytes` and return the mutated bytes."""
    return (
        source_bytes[: mutation.start]
        + mutation.after.encode("utf-8")
        + source_bytes[mutation.end :]
    )


def collect_mutations(
    repo: Path,
    base: str,
    *,
    paths: Sequence[str] = (),
    coverage_path: Path | None = None,
) -> list[Mutation]:
    """Collect candidate AST mutations for changed (and optionally covered) lines."""
    diff_lines = changed_lines(repo, base, paths)
    covered = (
        covered_lines(coverage_path, repo)
        if coverage_path is not None
        else None
    )
    mutations: list[Mutation] = []
    for rel_path, lines in diff_lines.items():
        target_lines = set(lines)
        if covered is not None:
            target_lines &= covered.get(rel_path, set())
        if not target_lines:
            continue
        source = (repo / rel_path).read_text(encoding="utf-8")
        mutations.extend(find_mutations(source, rel_path, target_lines))
    return mutations


class _TimedOutError(Exception):
    """The test command ran longer than the timeout (an internal signal)."""


def _shell(repo: Path, command: str, timeout: float | None) -> int:
    """Run `command` in a shell in its own process group; the group is
    killed when the time is up or when anything interrupts this process, so
    no test process outlives the run."""
    process = subprocess.Popen(
        command,
        shell=True,
        cwd=repo,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise _TimedOutError from error
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def _outcome(
    mutation: Mutation,
    status: Literal["KILLED", "TIMEOUT", "SURVIVED"],
    exit_code: int | None,
) -> MutationOutcome:
    return MutationOutcome(
        path=mutation.path,
        line=mutation.line,
        before=mutation.before,
        after=mutation.after,
        status=status,
        exit_code=exit_code,
    )


def run_mutations(
    repo: Path,
    mutations: Sequence[Mutation],
    *,
    cmd: str | None = None,
    runner: Callable[[], int] | None = None,
    dry_run: bool = False,
    timeout: float | None = DEFAULT_TIMEOUT,
) -> MutationReport:
    """List candidate mutations (`dry_run`) or run `cmd`/`runner` per mutant.

    The command runs once on the unmutated source first and must pass; a
    mutant is KILLED by a non-zero exit, TIMEOUT after `timeout` seconds
    (also counted as killed) and SURVIVED by exit 0.
    """
    if dry_run:
        outcomes = [
            MutationOutcome(
                path=m.path,
                line=m.line,
                before=m.before,
                after=m.after,
                status="CANDIDATE",
            )
            for m in mutations
        ]
        return MutationReport(
            dry_run=True,
            total=len(outcomes),
            killed=0,
            survived=0,
            survivors=[],
            outcomes=outcomes,
        )

    if runner is None:
        if cmd is None or not cmd.strip():
            raise DiffMutateError(
                "Mutation test command is missing or empty",
                hint="Pass --cmd '<test command>' or use --dry-run.",
            )
        command = cmd

        def execute() -> int:
            return _shell(repo, command, timeout)
    else:
        execute = runner

    outcomes = []
    if mutations:
        try:
            baseline = execute()
        except _TimedOutError as error:
            raise DiffMutateError(
                f"The test command ran longer than {timeout} s on the "
                "unmutated source",
                hint="Raise --timeout or use a faster --cmd.",
            ) from error
        if baseline != 0:
            raise DiffMutateError(
                f"The test command fails with exit {baseline} on the unmutated "
                f"source{EXIT_MEANING.get(baseline, '')}",
                hint="Fix --cmd or the failing tests first: with a failing "
                "command every mutant would count as killed.",
            )
    for mutation in mutations:
        target = repo / mutation.path
        original = target.read_bytes()
        mutated = apply_mutation(original, mutation)
        status: Literal["KILLED", "TIMEOUT", "SURVIVED"]
        try:
            target.write_bytes(mutated)
            exit_code: int | None = execute()
            status = "SURVIVED" if exit_code == 0 else "KILLED"
        except _TimedOutError:
            exit_code, status = None, "TIMEOUT"
        finally:
            target.write_bytes(original)
        if exit_code in NOT_RUNNABLE:
            raise DiffMutateError(
                f"The test command fails with exit {exit_code} on a mutant of "
                f"{mutation.path}:{mutation.line}: it cannot be run",
                hint="Check --cmd (the command must work from the "
                "repository root).",
            )
        outcomes.append(_outcome(mutation, status, exit_code))
    survivors = [o for o in outcomes if o.status == "SURVIVED"]
    return MutationReport(
        dry_run=False,
        total=len(outcomes),
        killed=len(outcomes) - len(survivors),
        survived=len(survivors),
        survivors=survivors,
        outcomes=outcomes,
    )


@contextmanager
def _exit_on_signals() -> Iterator[None]:
    """SIGTERM and SIGHUP end the run like an exception, so the `finally`
    blocks that restore the source files run (SIGINT already does)."""

    def stop(number: int, _frame: object) -> None:
        raise SystemExit(128 + number)

    before = {number: signal.signal(number, stop) for number in EXIT_SIGNALS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _format_summary(report: MutationReport) -> str:
    if report.dry_run:
        lines = [
            f"{o.path}:{o.line}: {o.before} -> {o.after}"
            for o in report.outcomes
        ]
        lines.append(f"dry-run: {report.total} candidate mutations")
        return "\n".join(lines)

    lines = [
        f"{o.status} {o.path}:{o.line}: {o.before} -> {o.after}"
        for o in report.outcomes
    ]
    lines.append(
        f"summary: {report.killed} killed, {report.survived} survived "
        f"({report.total} total)"
    )
    if report.survivors:
        lines.append("survivors:")
        for survivor in report.survivors:
            lines.append(
                f"  {survivor.path}:{survivor.line}: "
                f"{survivor.before} -> {survivor.after}"
            )
    return "\n".join(lines)


def _positive_seconds(text: str) -> float:
    try:
        seconds = float(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number of seconds"
        ) from error
    if not seconds > 0:
        raise argparse.ArgumentTypeError("the timeout must be above 0")
    return seconds


def main(argv: list[str] | None = None) -> int:
    assert __doc__ is not None
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--base", default="home/v3")
    ap.add_argument("--paths", nargs="+", default=[])
    ap.add_argument("--coverage", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=DEFAULT_TIMEOUT,
        help="seconds one run of the command may take (default 900)",
    )
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--cmd", help="Test command to run for each mutant")
    args = ap.parse_args(argv)

    try:
        mutations = collect_mutations(
            args.repo,
            args.base,
            paths=args.paths,
            coverage_path=args.coverage,
        )
        with _exit_on_signals():
            report = run_mutations(
                args.repo,
                mutations,
                cmd=args.cmd,
                dry_run=args.dry_run,
                timeout=args.timeout,
            )
    except (DiffMutateError, GitError) as error:
        print(f"diff_mutate: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.model_dump(), indent=2))
    else:
        print(_format_summary(report))
    return 1 if report.survived > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
