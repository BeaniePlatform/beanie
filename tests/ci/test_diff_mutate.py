"""Diff-based mutation self-check (BEANI-2351 Stage 3): scripts/diff_mutate.py."""

from __future__ import annotations

import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, suppress
from pathlib import Path

import coverage
import pytest
from pydantic import ValidationError

from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.process_state import loaded_script

GIT_RUN_SCRIPT = REPOSITORY / "scripts" / "git_run.py"
SCRIPT = REPOSITORY / "scripts" / "diff_mutate.py"


@pytest.fixture(scope="module")
def dm():
    with (
        loaded_script("git_run", GIT_RUN_SCRIPT),
        loaded_script("diff_mutate", SCRIPT) as module,
    ):
        yield module


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def commit_all(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-q",
        "-m",
        message,
    )


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_changed_lines_parses_diff_skips_tests_by_default_and_honors_paths(
    dm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(
        repo / "pkg" / "calc.py",
        "def first(a: int, b: int) -> bool:\n"
        "    return a == b\n"
        "\n"
        "def middle(x: int) -> int:\n"
        "    y = x + 1\n"
        "    z = y + 2\n"
        "    return z\n"
        "\n"
        "def second(a: int, b: int) -> bool:\n"
        "    return a > b\n",
    )
    write_file(repo / "pkg" / "gone.py", "x = 1\n")
    write_file(repo / "pkg" / "del_only.py", "a = 1\nb = 2\nc = 3\n")
    write_file(repo / "tests" / "test_calc.py", "def test_ok():\n    pass\n")
    write_file(
        repo / "tests_other" / "helper.py",
        "def helper() -> int:\n    return 1\n",
    )
    write_file(repo / "README.md", "hello\n")
    commit_all(repo, "BEANI-1: base")

    git(repo, "checkout", "-q", "-b", "work")
    write_file(
        repo / "pkg" / "calc.py",
        "def first(a: int, b: int) -> bool:\n"
        "    return a != b\n"
        "\n"
        "def middle(x: int) -> int:\n"
        "    y = x + 1\n"
        "    z = y + 2\n"
        "    return z\n"
        "\n"
        "def second(a: int, b: int) -> bool:\n"
        "    return a >= b\n",
    )
    (repo / "pkg" / "gone.py").unlink()
    write_file(repo / "pkg" / "del_only.py", "a = 1\nc = 3\n")
    write_file(
        repo / "tests" / "test_calc.py",
        "def test_ok():\n    assert 1 == 1\n",
    )
    write_file(
        repo / "tests_other" / "helper.py",
        "def helper() -> int:\n    return 2\n",
    )
    write_file(repo / "README.md", "updated\n")
    commit_all(repo, "BEANI-2: branch changes")

    # Advance main independently so merge-base ignores main-only commits.
    git(repo, "checkout", "-q", "main")
    write_file(repo / "pkg" / "main_only.py", "z = 1\n")
    commit_all(repo, "BEANI-3: main only")
    git(repo, "checkout", "-q", "work")

    # Uncommitted edit to tracked file must also be included (separate hunk).
    write_file(
        repo / "pkg" / "calc.py",
        "def first(a: int, b: int) -> bool:\n"
        "    return a != b\n"
        "\n"
        "def middle(x: int) -> int:\n"
        "    y = x + 1\n"
        "    z = y + 2\n"
        "    return z\n"
        "\n"
        "def second(a: int, b: int) -> bool:\n"
        "    return a >= b\n"
        "def extra() -> bool:\n"
        "    return True\n",
    )

    default_changed = dm.changed_lines(repo, "main")
    assert default_changed == {
        "pkg/calc.py": [2, 10, 11, 12],
        "tests_other/helper.py": [2],
    }

    explicit_test = dm.changed_lines(
        repo, "main", paths=["tests/test_calc.py"]
    )
    assert explicit_test == {"tests/test_calc.py": [2]}

    tests_dir = dm.changed_lines(repo, "main", paths=["tests"])
    assert tests_dir == {"tests/test_calc.py": [2]}

    both = dm.changed_lines(
        repo, "main", paths=["pkg/calc.py", "tests/test_calc.py"]
    )
    assert both == {
        "pkg/calc.py": [2, 10, 11, 12],
        "tests/test_calc.py": [2],
    }


def test_changed_lines_unknown_base_raises_git_error_with_hint(
    dm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "pkg" / "a.py", "x = 1\n")
    commit_all(repo, "BEANI-1: init")

    with pytest.raises(dm.GitError, match="home/v3"):
        dm.changed_lines(repo, "no-such-ref")


def test_find_mutations_covers_all_operators_and_skips_unchanged_and_none(
    dm,
) -> None:
    source = (
        "from __future__ import annotations\n"
        "from typing import Literal\n"
        "\n"
        "def unchanged(x: int) -> bool:\n"
        "    return x == 0\n"
        "\n"
        "def comparisons(a: int, b: int, items: list[int], obj: object) -> bool:\n"
        "    c1 = a == b\n"
        "    c2 = a != b\n"
        "    c3 = a < b\n"
        "    c4 = a <= b\n"
        "    c5 = a > b\n"
        "    c6 = a >= b\n"
        "    c7 = a in items\n"
        "    c8 = a not in items\n"
        "    c9 = obj is None\n"
        "    c10 = obj is not None\n"
        "    c11 = 0 < a < b\n"
        "    return c1\n"
        "\n"
        "def booleans_and_returns(flag: bool, other: bool, label: Literal[True]) -> bool | None:\n"
        "    b1 = flag and other\n"
        "    b2 = flag or other\n"
        "    b3 = True\n"
        "    b4 = False\n"
        "    b5 = not flag\n"
        "    b6 = not (flag or other)\n"
        "    num = 1\n"
        "    neg = -num\n"
        "    ann_val: Literal[True] = flag\n"
        "    ann_decl: Literal[False]\n"
        '    msg = "a == b and True is not False"  # != <= >= in or not return x\n'
        "    if num == 0:\n"
        "        return None\n"
        "    if flag:\n"
        "        return\n"
        "    return flag\n"
    )
    target_lines = set(range(8, 38))
    mutations = dm.find_mutations(source, "pkg/ops.py", target_lines)

    actual_counts = Counter((m.line, m.before, m.after) for m in mutations)
    assert all(m.line in target_lines for m in mutations)
    assert all(m.path == "pkg/ops.py" for m in mutations)
    # Line 5 (unchanged) must not be mutated.
    assert not any(m.line == 5 for m in mutations)
    # Line 21/29/30 type annotations Literal[True]/Literal[False] must not be mutated.
    assert not any(m.line in {21, 29, 30} for m in mutations)
    # Line 28 `num = 1` and unary `-num` must not be mutated.
    assert not any(m.line == 28 for m in mutations)
    # Line 31 `ann_val` / `ann_decl` annotation must not be mutated.
    # Line 32 string literal + comment must not produce regex false positives.
    assert not any(m.line == 32 for m in mutations)
    # Line 34 `return None` and line 36 bare `return` must not be mutated.
    assert not any(m.line in {34, 36} for m in mutations)

    expected_list = [
        (8, "==", "!="),
        (9, "!=", "=="),
        (10, "<", "<="),
        (11, "<=", "<"),
        (12, ">", ">="),
        (13, ">=", ">"),
        (14, "in", "not in"),
        (15, "not in", "in"),
        (16, "is", "is not"),
        (17, "is not", "is"),
        (18, "<", "<="),
        (18, "<", "<="),
        (19, "return c1", "return None"),
        (22, "and", "or"),
        (23, "or", "and"),
        (24, "True", "False"),
        (25, "False", "True"),
        (26, "not flag", "flag"),
        (27, "not (flag or other)", "(flag or other)"),
        (27, "or", "and"),
        (33, "==", "!="),
        (37, "return flag", "return None"),
    ]
    assert actual_counts == Counter(expected_list)
    # Chained comparison `0 < a < b` on line 18 must yield two distinct `<` -> `<=` mutants.
    line18 = [m for m in mutations if m.line == 18]
    assert len(line18) == 2
    assert line18[0].start != line18[1].start

    # Applying each mutation individually produces valid syntax and replaces only the target span.
    raw = source.encode("utf-8")
    for mutant in mutations:
        mutated_text = dm.apply_mutation(raw, mutant).decode("utf-8")
        assert mutated_text != source
        compile(mutated_text, "pkg/ops.py", "exec")


def test_find_mutations_handles_multibyte_utf8_and_syntax_error(dm) -> None:
    source = 'def greet(name: str) -> bool:\n    return name=="π-café"\n'
    mutations = dm.find_mutations(source, "pkg/utf8.py", {2})
    pairs = [(m.before, m.after) for m in mutations]
    assert ("==", "!=") in pairs
    assert ('return name=="π-café"', "return None") in pairs

    raw = source.encode("utf-8")
    eq_mutant = next(m for m in mutations if m.before == "==")
    assert (
        dm.apply_mutation(raw, eq_mutant).decode("utf-8")
        == 'def greet(name: str) -> bool:\n    return name!="π-café"\n'
    )

    with pytest.raises(dm.DiffMutateError) as caught:
        dm.find_mutations("def broken(:\n", "pkg/bad.py", {1})
    assert "pkg/bad.py" in str(caught.value)
    assert "syntax" in str(caught.value).lower()
    assert len(caught.value.hint.strip()) > 0
    assert "syntax" in caught.value.hint.lower()
    assert caught.value.hint in str(caught.value)


def test_covered_lines_reads_line_bits_and_arcs_and_rejects_bad_db(
    dm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "repo_other" / "outside.py"

    db_path = tmp_path / ".coverage"
    data = coverage.CoverageData(str(db_path))
    data.set_context("tests/test_a.py::test_one|run")
    data.add_lines(
        {
            str(repo / "pkg" / "a.py"): [2, 5],
            "./pkg/b.py": [3],
            str(outside): [10],
        }
    )
    data.write()

    covered = dm.covered_lines(db_path, repo)
    assert covered == {"pkg/a.py": {2, 5}, "pkg/b.py": {3}}

    db_arcs = tmp_path / ".coverage_arcs"
    arc_data = coverage.CoverageData(str(db_arcs))
    arc_data.add_arcs(
        {
            str(repo / "pkg" / "c.py"): [(-1, 1), (1, 2), (2, 4), (4, -1)],
            str(outside): [(1, 2)],
        }
    )
    arc_data.write()
    assert dm.covered_lines(db_arcs, repo) == {"pkg/c.py": {1, 2, 4}}

    db_win = tmp_path / ".coverage_win"
    win_data = coverage.CoverageData(str(db_win))
    win_data.add_lines({"pkg\\win.py": [2], "pkg/empty.py": []})
    win_data.write()
    assert dm.covered_lines(db_win, repo) == {"pkg/win.py": {2}}

    missing = tmp_path / "missing.coverage"
    with pytest.raises(dm.DiffMutateError) as exc_missing:
        dm.covered_lines(missing, repo)
    assert str(missing) in str(exc_missing.value)
    assert "not found" in str(exc_missing.value).lower()
    assert "--cov" in exc_missing.value.hint
    assert exc_missing.value.hint in str(exc_missing.value)

    bad = tmp_path / "bad.coverage"
    bad.write_text("not sqlite", encoding="utf-8")
    with pytest.raises(dm.DiffMutateError) as exc_bad:
        dm.covered_lines(bad, repo)
    assert str(bad) in str(exc_bad.value)
    assert "sqlite" in str(exc_bad.value).lower()
    assert "--cov" in exc_bad.value.hint
    assert exc_bad.value.hint in str(exc_bad.value)

    wrong_schema = tmp_path / "wrong_schema.coverage"
    with closing(sqlite3.connect(wrong_schema)) as con:
        con.execute("CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT)")
        con.commit()
    with pytest.raises(dm.DiffMutateError) as exc_schema:
        dm.covered_lines(wrong_schema, repo)
    assert str(wrong_schema) in str(exc_schema.value)
    assert "table" in str(exc_schema.value).lower()
    assert "--cov" in exc_schema.value.hint
    assert exc_schema.value.hint in str(exc_schema.value)

    no_file_table = tmp_path / "no_file_table.coverage"
    with closing(sqlite3.connect(no_file_table)) as con:
        con.executescript(
            """
            CREATE TABLE coverage_schema (version INTEGER);
            INSERT INTO coverage_schema VALUES (7);
            CREATE TABLE line_bits (
                file_id INTEGER,
                context_id INTEGER,
                numbits BLOB
            );
            """
        )
        con.commit()
    with pytest.raises(dm.DiffMutateError) as exc_no_file:
        dm.covered_lines(no_file_table, repo)
    assert str(no_file_table) in str(exc_no_file.value)
    assert "table" in str(exc_no_file.value).lower()
    assert "--cov" in exc_no_file.value.hint
    assert exc_no_file.value.hint in str(exc_no_file.value)

    bad_ver = tmp_path / "bad_ver.coverage"
    with closing(sqlite3.connect(bad_ver)) as con:
        con.executescript(
            """
            CREATE TABLE coverage_schema (version INTEGER);
            INSERT INTO coverage_schema VALUES (999);
            CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT);
            CREATE TABLE line_bits (
                file_id INTEGER,
                context_id INTEGER,
                numbits BLOB
            );
            """
        )
        con.commit()
    with pytest.raises(dm.DiffMutateError) as exc_ver:
        dm.covered_lines(bad_ver, repo)
    assert str(bad_ver) in str(exc_ver.value)
    assert "sqlite" in str(exc_ver.value).lower()
    assert "--cov" in exc_ver.value.hint
    assert exc_ver.value.hint in str(exc_ver.value)


def test_run_mutations_dry_run_one_at_a_time_and_always_restores(
    dm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "pkg" / "mod.py"
    original = (
        "def choose(flag: bool, x: int) -> int:\r\n"
        "    if flag:\r\n"
        "        return x\r\n"
        "    return 0\r\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(original.encode("utf-8"))

    mutations = dm.find_mutations(original, "pkg/mod.py", {3, 4})
    assert len(mutations) == 2

    dry_report = dm.run_mutations(repo, mutations, dry_run=True)
    assert dry_report.dry_run is True
    assert dry_report.total == 2
    assert dry_report.killed == 0
    assert dry_report.survived == 0
    assert dry_report.survivors == []
    assert [o.status for o in dry_report.outcomes] == [
        "CANDIDATE",
        "CANDIDATE",
    ]
    with pytest.raises(ValidationError):
        mutations[0].line = 99
    with pytest.raises(ValidationError):
        dry_report.outcomes[0].line = 99
    with pytest.raises(ValidationError):
        dry_report.total = 99
    with pytest.raises(ValidationError):
        dm.MutationReport.model_validate(
            {**dry_report.model_dump(), "extra_key": 1}
        )
    assert target.read_bytes() == original.encode("utf-8")

    # Live run applies exactly one mutation per invocation and restores in between.
    seen_contents: list[bytes] = []

    def inspect_runner() -> int:
        content = target.read_bytes()
        if content == original.encode("utf-8"):
            return 0  # the baseline run on the unmutated source
        seen_contents.append(content)
        return 1 if len(seen_contents) == 1 else 0

    live_report = dm.run_mutations(repo, mutations, runner=inspect_runner)
    assert target.read_bytes() == original.encode("utf-8")
    assert len(seen_contents) == 2
    assert seen_contents[0] != original.encode("utf-8")
    assert seen_contents[1] != original.encode("utf-8")
    assert seen_contents[0] != seen_contents[1]
    assert b"return 0" in seen_contents[0]
    assert b"return x" not in seen_contents[0]
    assert b"return x" in seen_contents[1]
    assert b"return 0" not in seen_contents[1]
    assert live_report.dry_run is False
    assert live_report.total == 2
    assert live_report.killed == 1
    assert live_report.survived == 1
    assert len(live_report.survivors) == 1
    assert live_report.survivors[0].path == "pkg/mod.py"
    assert live_report.survivors[0].line == 4

    # Even KeyboardInterrupt or RuntimeError restores the original bytes.
    def interrupt_runner() -> int:
        if target.read_bytes() == original.encode("utf-8"):
            return 0  # the baseline run on the unmutated source
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        dm.run_mutations(repo, mutations, runner=interrupt_runner)
    assert target.read_bytes() == original.encode("utf-8")

    with pytest.raises(dm.DiffMutateError) as exc_cmd:
        dm.run_mutations(repo, mutations, cmd="   ")
    assert "command" in str(exc_cmd.value).lower()
    assert "--cmd" in exc_cmd.value.hint
    assert exc_cmd.value.hint in str(exc_cmd.value)

    with pytest.raises(dm.DiffMutateError) as exc_missing_cmd:
        dm.run_mutations(repo, mutations)
    assert "command" in str(exc_missing_cmd.value).lower()
    assert "--cmd" in exc_missing_cmd.value.hint
    assert exc_missing_cmd.value.hint in str(exc_missing_cmd.value)


def test_cli_end_to_end_with_coverage_filter_and_real_pytest(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "pkg" / "__init__.py", "")
    write_file(
        repo / "pkg" / "rules.py",
        "def classify(x: int) -> str:\n"
        "    if x > 0:\n"
        "        return 'pos'\n"
        "    return 'other'\n",
    )
    write_file(
        repo / "tests" / "test_rules.py",
        "from pkg.rules import classify\n\n"
        "def test_positive():\n"
        "    assert classify(5) == 'pos'\n"
        "    assert classify(0) == 'other'\n",
    )
    commit_all(repo, "BEANI-1: base")

    git(repo, "checkout", "-q", "-b", "feature")
    # Change line 2 (covered by test_positive) and add lines 5-6 (uncovered).
    write_file(
        repo / "pkg" / "rules.py",
        "def classify(x: int) -> str:\n"
        "    if x >= 1:\n"
        "        return 'pos'\n"
        "    if x < 0:\n"
        "        return 'neg'\n"
        "    return 'other'\n",
    )
    write_file(
        repo / "tests" / "test_rules.py",
        "from pkg.rules import classify\n\n"
        "def test_positive():\n"
        "    assert classify(1) == 'pos'\n"
        "    assert classify(0) == 'other'\n",
    )
    commit_all(repo, "BEANI-2: add branch")

    env = {**environment_without_coverage(), "COVERAGE_CORE": "ctrace"}
    cov_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=pkg",
            "--cov-branch",
            "-p",
            "no:cacheprovider",
            "tests/test_rules.py",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cov_run.returncode == 0, cov_run.stdout + cov_run.stderr

    # Dry-run with --coverage skips uncovered line 5 (`return 'neg'`).
    dry_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--coverage",
            str(repo / ".coverage"),
            "--dry-run",
            "--json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_run.returncode == 0, dry_run.stderr
    dry_payload = json.loads(dry_run.stdout)
    assert dry_payload["dry_run"] is True
    assert all(m["line"] != 5 for m in dry_payload["outcomes"])
    assert any(
        m["path"] == "pkg/rules.py" and m["line"] == 2
        for m in dry_payload["outcomes"]
    )

    # Dry-run text output formats file:line and before -> after cleanly.
    dry_text = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--coverage",
            str(repo / ".coverage"),
            "--dry-run",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_text.returncode == 0, dry_text.stderr
    assert "pkg/rules.py:2:" in dry_text.stdout
    assert "->" in dry_text.stdout

    # Live run with --coverage kills covered mutants on line 2 & line 4?
    # Wait: test_positive only checks x=1 and x=0; for line 4 `if x < 0:`,
    # x=0 is not < 0 and not <= 0 -> wait: `0 < 0` is False, `0 <= 0` is True!
    # So `test_positive` kills `<` -> `<=` on line 4 too!
    pytest_cmd = f"{sys.executable} -m pytest -q -p no:cacheprovider tests/test_rules.py"
    killed_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--coverage",
            str(repo / ".coverage"),
            "--cmd",
            pytest_cmd,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert killed_run.returncode == 0, killed_run.stdout + killed_run.stderr
    assert "0 survived" in killed_run.stdout

    # Without --coverage, uncovered line 5 (`return 'neg'`) survives -> non-zero exit + file:line reported.
    surv_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--cmd",
            pytest_cmd,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert surv_run.returncode != 0
    assert "pkg/rules.py:5" in surv_run.stdout
    assert "SURVIVED" in surv_run.stdout

    # Original file on disk must remain intact after live mutation runs.
    assert "return 'neg'" in (repo / "pkg" / "rules.py").read_text(
        encoding="utf-8"
    )


def test_main_zero_mutants_and_live_json_report(
    dm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "pkg" / "a.py", "def f() -> int:\n    return 1\n")
    commit_all(repo, "BEANI-1: base")

    git(repo, "checkout", "-q", "-b", "work")
    write_file(
        repo / "tests" / "test_a.py", "def test_a():\n    assert 1 == 1\n"
    )
    write_file(
        repo / "pkg" / "uncovered.py",
        "def unused() -> bool:\n    return True\n",
    )
    commit_all(repo, "BEANI-2: tests and uncovered module")

    db_path = tmp_path / ".coverage_main"
    cov_data = coverage.CoverageData(str(db_path))
    cov_data.add_lines({str(repo / "pkg" / "a.py"): [1, 2]})
    cov_data.write()

    # Coverage filter skips changed pkg/uncovered.py with 0 covered lines -> 0 mutants.
    code_cov_zero = dm.main(
        [
            "--repo",
            str(repo),
            "--base",
            "main",
            "--coverage",
            str(db_path),
            "--dry-run",
        ]
    )
    assert code_cov_zero == 0
    assert capsys.readouterr().out.strip() == "dry-run: 0 candidate mutations"

    # Default run skips tests/ -> mutates only pkg/uncovered.py (line 2) -> text output.
    code_text_surv = dm.main(
        [
            "--repo",
            str(repo),
            "--base",
            "main",
            "--cmd",
            f"{sys.executable} -c 'raise SystemExit(0)'",
        ]
    )
    assert code_text_surv == 1
    text_out = capsys.readouterr().out
    assert (
        "SURVIVED pkg/uncovered.py:2: return True -> return None" in text_out
    )
    assert "SURVIVED pkg/uncovered.py:2: True -> False" in text_out
    assert "summary: 0 killed, 2 survived (2 total)" in text_out
    assert "survivors:\n" in text_out
    assert "  pkg/uncovered.py:2: return True -> return None" in text_out
    assert "  pkg/uncovered.py:2: True -> False" in text_out

    # Live text mode when all mutants are killed omits the survivors block.
    code_text_killed = dm.main(
        [
            "--repo",
            str(repo),
            "--base",
            "main",
            "--cmd",
            f'{sys.executable} -c "import sys; '
            "sys.exit(0 if 'return True' in "
            "open('pkg/uncovered.py').read() else 1)\"",
        ]
    )
    assert code_text_killed == 0
    killed_out = capsys.readouterr().out
    assert "KILLED pkg/uncovered.py:2: True -> False" in killed_out
    assert "summary: 2 killed, 0 survived (2 total)" in killed_out
    assert "survivors:" not in killed_out

    # Explicit --paths pkg/a.py (unchanged) -> 0 mutants in JSON.
    code_zero = dm.main(
        [
            "--repo",
            str(repo),
            "--base",
            "main",
            "--paths",
            "pkg/a.py",
            "--cmd",
            f"{sys.executable} -c 'raise SystemExit(0)'",
            "--json",
        ]
    )
    assert code_zero == 0
    assert json.loads(capsys.readouterr().out) == {
        "dry_run": False,
        "total": 0,
        "killed": 0,
        "survived": 0,
        "survivors": [],
        "outcomes": [],
    }

    # Explicit --paths tests/test_a.py mutates the test file with a passing command -> survived.
    code_surv = dm.main(
        [
            "--repo",
            str(repo),
            "--base",
            "main",
            "--paths",
            "tests/test_a.py",
            "--cmd",
            f"{sys.executable} -c 'raise SystemExit(0)'",
            "--json",
        ]
    )
    assert code_surv == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is False
    assert payload["total"] == 1
    assert payload["killed"] == 0
    assert payload["survived"] == 1
    assert payload["survivors"] == [
        {
            "path": "tests/test_a.py",
            "line": 2,
            "before": "==",
            "after": "!=",
            "status": "SURVIVED",
            "exit_code": 0,
        }
    ]

    with pytest.raises(SystemExit) as exc_cli:
        dm.main(["--repo", str(repo), "--base", "main"])
    assert exc_cli.value.code == 2

    missing_mode = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_mode.returncode == 2
    assert "--dry-run" in missing_mode.stderr
    assert "--cmd" in missing_mode.stderr


FLAG_BEFORE = "def flag() -> bool:\n    return False\n"
FLAG_AFTER = "def flag() -> bool:\n    return True\n"

# The test command of the tests below: it passes on the source as written
# (`return True` is in the file) and does what `on_mutant` says on a mutant.
CHECK_SCRIPT = """\
import pathlib, sys, time
source = pathlib.Path("pkg/flag.py").read_text()
if "return True" in source:
    sys.exit(0)
{on_mutant}
"""


def flag_repo(tmp_path: Path) -> Path:
    """A repository whose branch changed `return False` into `return True`,
    so the diff holds two mutants (`return None` and `False`)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "pkg" / "flag.py", FLAG_BEFORE)
    commit_all(repo, "BT-1: base")
    git(repo, "checkout", "-q", "-b", "work")
    write_file(repo / "pkg" / "flag.py", FLAG_AFTER)
    commit_all(repo, "BT-2: flag")
    return repo


def check_command(tmp_path: Path, on_mutant: str) -> str:
    script = tmp_path / "check.py"
    script.write_text(
        CHECK_SCRIPT.format(on_mutant=on_mutant), encoding="utf-8"
    )
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


def run_cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            *args,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_a_command_that_does_not_exist_is_an_error_and_never_a_kill(
    tmp_path: Path,
) -> None:
    repo = flag_repo(tmp_path)
    done = run_cli(repo, "--cmd", "no-such-command-for-diff-mutate")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "KILLED" not in done.stdout
    assert "unmutated" in done.stderr
    assert "--cmd" in done.stderr
    assert (repo / "pkg" / "flag.py").read_text() == FLAG_AFTER


def test_a_command_that_fails_on_the_unmutated_source_is_an_error(
    tmp_path: Path,
) -> None:
    repo = flag_repo(tmp_path)
    done = run_cli(
        repo,
        "--cmd",
        f"{shlex.quote(sys.executable)} -c 'raise SystemExit(1)'",
    )
    assert done.returncode == 2, done.stdout + done.stderr
    assert "KILLED" not in done.stdout
    assert "unmutated" in done.stderr
    assert "exit 1" in done.stderr


def test_a_command_that_stops_being_runnable_on_a_mutant_is_an_error(
    tmp_path: Path,
) -> None:
    repo = flag_repo(tmp_path)
    cmd = check_command(tmp_path, "sys.exit(127)")
    done = run_cli(repo, "--cmd", cmd)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "KILLED" not in done.stdout
    assert "127" in done.stderr
    assert (repo / "pkg" / "flag.py").read_text() == FLAG_AFTER


def test_a_mutant_that_fails_the_tests_is_killed(tmp_path: Path) -> None:
    repo = flag_repo(tmp_path)
    cmd = check_command(tmp_path, "sys.exit(1)")
    done = run_cli(repo, "--cmd", cmd)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "summary: 2 killed, 0 survived (2 total)" in done.stdout


def test_a_mutant_that_hangs_is_cut_off_and_counts_as_killed(
    tmp_path: Path,
) -> None:
    repo = flag_repo(tmp_path)
    cmd = check_command(tmp_path, "time.sleep(60)")
    started = time.monotonic()
    done = run_cli(repo, "--timeout", "1", "--cmd", cmd)
    assert time.monotonic() - started < 40
    assert done.returncode == 0, done.stdout + done.stderr
    assert "TIMEOUT pkg/flag.py:2" in done.stdout
    assert "0 survived" in done.stdout
    assert (repo / "pkg" / "flag.py").read_text() == FLAG_AFTER


def test_a_baseline_that_hangs_is_an_error(tmp_path: Path) -> None:
    repo = flag_repo(tmp_path)
    script = tmp_path / "hang.py"
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    done = run_cli(repo, "--timeout", "1", "--cmd", cmd)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "unmutated" in done.stderr
    assert "--timeout" in done.stderr


def test_run_mutations_refuses_a_runner_that_fails_on_the_unmutated_source(
    dm, tmp_path: Path
) -> None:
    repo = flag_repo(tmp_path)
    mutations = dm.find_mutations(FLAG_AFTER, "pkg/flag.py", {2})
    with pytest.raises(dm.DiffMutateError) as caught:
        dm.run_mutations(repo, mutations, runner=lambda: 1)
    assert "unmutated" in str(caught.value)
    assert caught.value.hint in str(caught.value)
    assert (repo / "pkg" / "flag.py").read_text() == FLAG_AFTER


def interrupted_run(
    tmp_path: Path, sent: int, *, in_baseline: bool = False
) -> tuple[Path, int]:
    """Start a run whose test command waits (in the baseline run when
    `in_baseline`, else in the first mutant), send `sent` once it waits, and
    return the repository and the exit code of the run. The whole process
    group is killed at the end, so no sleeping command outlives the test."""
    repo = flag_repo(tmp_path)
    marker = tmp_path / "command-running"
    wait = f"pathlib.Path({str(marker)!r}).touch()\ntime.sleep(60)"
    script = tmp_path / "check.py"
    script.write_text(
        "import pathlib, sys, time\n"
        'source = pathlib.Path("pkg/flag.py").read_text()\n'
        + (
            f'if "return True" in source:\n    {wait.replace(chr(10), chr(10) + "    ")}\n'
            if in_baseline
            else f'if "return True" in source:\n    sys.exit(0)\n{wait}\n'
        ),
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    child = subprocess.Popen(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--cmd",
            cmd,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 60
        while not marker.exists():
            assert time.monotonic() < deadline, "the command never started"
            assert child.poll() is None, "the run ended before the command"
            time.sleep(0.05)
        mutated = (repo / "pkg" / "flag.py").read_text() != FLAG_AFTER
        assert mutated is not in_baseline
        child.send_signal(sent)
        code = child.wait(timeout=30)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()
    return repo, code


def assert_source_is_back(repo: Path) -> None:
    assert (repo / "pkg" / "flag.py").read_text() == FLAG_AFTER
    assert git(repo, "status", "--porcelain") == ""


def test_sigterm_puts_the_source_back(tmp_path: Path) -> None:
    repo, code = interrupted_run(tmp_path, signal.SIGTERM)
    assert_source_is_back(repo)
    assert code != 0


def test_sigint_puts_the_source_back(tmp_path: Path) -> None:
    repo, code = interrupted_run(tmp_path, signal.SIGINT)
    assert_source_is_back(repo)
    assert code != 0


def test_sigterm_during_the_baseline_run_ends_the_run_with_the_source_intact(
    tmp_path: Path,
) -> None:
    repo, code = interrupted_run(tmp_path, signal.SIGTERM, in_baseline=True)
    assert_source_is_back(repo)
    assert code != 0


def test_a_timeout_of_zero_or_less_is_refused(tmp_path: Path) -> None:
    repo = flag_repo(tmp_path)
    cmd = check_command(tmp_path, "sys.exit(1)")
    for value in ("0", "-5"):
        done = run_cli(repo, "--timeout", value, "--cmd", cmd)
        assert done.returncode == 2, done.stdout + done.stderr
        assert "timeout" in done.stderr
        assert "unrecognized" not in done.stderr
        assert "unmutated" not in done.stderr  # refused before any run
        assert "KILLED" not in done.stdout
    assert_source_is_back(repo)


def test_a_slow_baseline_inside_the_timeout_passes(tmp_path: Path) -> None:
    repo = flag_repo(tmp_path)
    script = tmp_path / "slow.py"
    script.write_text(
        "import pathlib, sys, time\n"
        'if "return True" in pathlib.Path("pkg/flag.py").read_text():\n'
        "    time.sleep(2)\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    done = run_cli(repo, "--timeout", "20", "--cmd", cmd)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "summary: 2 killed, 0 survived (2 total)" in done.stdout


def test_a_timeout_that_is_not_a_number_is_refused(tmp_path: Path) -> None:
    repo = flag_repo(tmp_path)
    cmd = check_command(tmp_path, "sys.exit(1)")
    done = run_cli(repo, "--timeout", "soon", "--cmd", cmd)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "--timeout" in done.stderr
    assert "number of seconds" in done.stderr
    assert_source_is_back(repo)


def test_the_baseline_error_explains_only_the_exit_that_it_knows(
    tmp_path: Path,
) -> None:
    repo = flag_repo(tmp_path)
    failing = run_cli(
        repo,
        "--cmd",
        f"{shlex.quote(sys.executable)} -c 'raise SystemExit(1)'",
    )
    assert failing.returncode == 2
    assert "exit 1" in failing.stderr
    assert "not found" not in failing.stderr
    assert "cannot be executed" not in failing.stderr
    missing = run_cli(repo, "--cmd", "no-such-command-for-diff-mutate")
    assert "exit 127" in missing.stderr
    assert "not found" in missing.stderr
    denied = run_cli(repo, "--cmd", "sh -c 'exit 126'")
    assert "exit 126" in denied.stderr
    assert "cannot be executed" in denied.stderr
    assert "not found" not in denied.stderr
