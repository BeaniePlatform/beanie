"""Coverage-context test map and affected-test selection (BEANI-2351 Stage 2):
scripts/test_map.py.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import coverage
import pytest
from pydantic import ValidationError

from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.process_state import loaded_script

GIT_RUN_SCRIPT = REPOSITORY / "scripts" / "git_run.py"
SCRIPT = REPOSITORY / "scripts" / "test_map.py"


@pytest.fixture(scope="module")
def tm():
    with (
        loaded_script("git_run", GIT_RUN_SCRIPT),
        loaded_script("test_map", SCRIPT) as module,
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


def test_build_reads_line_bits_and_normalizes_paths(
    tm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "repo_other" / "beanie" / "external.py"
    db_path = tmp_path / ".coverage"

    data = coverage.CoverageData(str(db_path))
    data.set_context("")
    data.add_lines({str(repo / "beanie" / "a.py"): [1]})
    data.set_context("tests/odm/test_insert.py::test_one|run")
    data.add_lines(
        {
            str(repo / "beanie" / "a.py"): [2, 3],
            str(outside): [10],
        }
    )
    data.set_context("tests/odm/test_insert.py::test_two|setup")
    data.add_lines({str(repo / "beanie" / "a.py"): [4]})
    data.set_context(
        "tests/odm/test_save.py::TestSave::test_save[a|b]|teardown"
    )
    data.add_lines(
        {
            str(repo / "beanie" / "a.py"): [5],
            "./beanie/b.py": [1],
        }
    )
    data.set_context("tests/odm/test_file_level.py|run")
    data.add_lines({"./beanie/b.py": [2]})
    data.write()

    result = tm.build_map(db_path, repo)
    assert list(result) == ["beanie/a.py", "beanie/b.py"]
    assert result == {
        "beanie/a.py": [
            "tests/odm/test_insert.py",
            "tests/odm/test_save.py",
        ],
        "beanie/b.py": [
            "tests/odm/test_file_level.py",
            "tests/odm/test_save.py",
        ],
    }


def test_build_reads_arc_table_and_windows_separators(
    tm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    db_arcs = tmp_path / ".coverage_arcs"
    data = coverage.CoverageData(str(db_arcs))
    data.set_context("tests/ci/test_alpha.py::test_branch|run")
    data.add_arcs({str(repo / "beanie" / "core.py"): [(1, 2), (2, -1)]})
    data.write()

    assert tm.build_map(db_arcs, repo) == {
        "beanie/core.py": ["tests/ci/test_alpha.py"]
    }

    db_win = tmp_path / ".coverage_win"
    with closing(sqlite3.connect(db_win)) as con:
        con.executescript(
            """
            CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT UNIQUE);
            CREATE TABLE context (id INTEGER PRIMARY KEY, context TEXT UNIQUE);
            CREATE TABLE arc (
                file_id INTEGER,
                context_id INTEGER,
                fromno INTEGER,
                tono INTEGER
            );
            INSERT INTO file VALUES (1, 'beanie\\sub\\mod.py');
            INSERT INTO context VALUES (1, 'tests\\ci\\test_win.py::test_ok|run');
            INSERT INTO arc VALUES (1, 1, 1, 2);
            """
        )
        con.commit()

    assert tm.build_map(db_win, repo) == {
        "beanie/sub/mod.py": ["tests/ci/test_win.py"]
    }


def test_build_empty_and_import_only_coverage_returns_empty_map(
    tm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    db_path = tmp_path / ".coverage"
    with closing(sqlite3.connect(db_path)) as con:
        con.executescript(
            """
            CREATE TABLE file (id INTEGER PRIMARY KEY, path TEXT UNIQUE);
            CREATE TABLE context (id INTEGER PRIMARY KEY, context TEXT UNIQUE);
            CREATE TABLE line_bits (
                file_id INTEGER,
                context_id INTEGER,
                numbits BLOB
            );
            INSERT INTO file VALUES
                (1, 'beanie/a.py'),
                (2, 'beanie/b.py'),
                (3, 'beanie/c.py');
            INSERT INTO context VALUES
                (1, ''),
                (2, 'tests/ci/test_a.py::test_one|run'),
                (3, 'tests/ci/test_c.py::test_zero|run');
            INSERT INTO line_bits VALUES
                (1, 1, X'02'),
                (2, 2, X''),
                (3, 3, X'00');
            """
        )
        con.commit()

    assert tm.build_map(db_path, repo) == {}


def test_build_rejects_missing_or_invalid_coverage_db_with_hint(
    tm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    missing = tmp_path / "missing.coverage"
    with pytest.raises(tm.TestMapError) as exc_missing:
        tm.build_map(missing, repo)
    assert str(missing) in str(exc_missing.value)
    assert "not found" in str(exc_missing.value).lower()
    assert "--cov-context=test" in exc_missing.value.hint
    assert exc_missing.value.hint in str(exc_missing.value)

    not_sqlite = tmp_path / "bad.coverage"
    not_sqlite.write_text("not a sqlite database", encoding="utf-8")
    with pytest.raises(tm.TestMapError) as exc_bad:
        tm.build_map(not_sqlite, repo)
    assert str(not_sqlite) in str(exc_bad.value)
    assert "sqlite" in str(exc_bad.value).lower()
    assert "--cov-context=test" in exc_bad.value.hint
    assert exc_bad.value.hint in str(exc_bad.value)

    wrong_schema = tmp_path / "wrong_schema.coverage"
    with closing(sqlite3.connect(wrong_schema)) as con:
        con.execute("CREATE TABLE other (x INTEGER)")
        con.commit()
    with pytest.raises(tm.TestMapError) as exc_schema:
        tm.build_map(wrong_schema, repo)
    assert str(wrong_schema) in str(exc_schema.value)
    assert "table" in str(exc_schema.value).lower()
    assert "--cov-context=test" in exc_schema.value.hint
    assert exc_schema.value.hint in str(exc_schema.value)


def test_build_cli_writes_output_file_and_stdout(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    db_path = tmp_path / ".coverage"
    data = coverage.CoverageData(str(db_path))
    data.set_context("tests/ci/test_one.py::test_a|run")
    data.add_lines({str(repo / "beanie" / "m.py"): [1, 2]})
    data.write()

    out_file = tmp_path / "maps" / "test_map.json"
    code = tm.main(
        [
            "build",
            "--coverage",
            str(db_path),
            "--repo",
            str(repo),
            "--output",
            str(out_file),
        ]
    )
    assert code == 0
    expected = {"beanie/m.py": ["tests/ci/test_one.py"]}
    assert json.loads(out_file.read_text(encoding="utf-8")) == expected

    capsys.readouterr()
    code_stdout = tm.main(
        ["build", "--coverage", str(db_path), "--repo", str(repo)]
    )
    assert code_stdout == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_select_with_files_deduplicates_includes_changed_tests_and_reports_missing(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps(
            {
                "beanie/a.py": ["tests/t2.py", "tests/t1.py"],
                "beanie/b.py": [
                    "tests/t1.py",
                    "tests/t3.py::test_fn",
                    "",
                ],
            }
        ),
        encoding="utf-8",
    )

    code = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--files",
            "./beanie/a.py",
            str(repo / "beanie" / "b.py"),
            str(tmp_path / "repo_other" / "outside.py"),
            "",
            "tests/test_new.py",
            "beanie/missing.py",
            "README.md",
            "--json",
        ]
    )
    assert code == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "tests": [
            "tests/t1.py",
            "tests/t2.py",
            "tests/t3.py",
            "tests/test_new.py",
        ],
        "missing_sources": ["README.md", "beanie/missing.py"],
    }

    code_text = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--files",
            "beanie/a.py",
            "beanie/missing.py",
        ]
    )
    captured = capsys.readouterr()
    assert code_text == 3
    assert captured.out.splitlines() == ["tests/t1.py", "tests/t2.py"]
    assert "beanie/missing.py" in captured.err

    code_clean = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--files",
            "beanie/a.py",
        ]
    )
    captured_clean = capsys.readouterr()
    assert code_clean == 0
    assert captured_clean.out.splitlines() == ["tests/t1.py", "tests/t2.py"]
    assert captured_clean.err == ""


def test_select_with_base_reads_git_diff_and_uncommitted_changes(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "beanie" / "a.py", "def a():\n    return 1\n")
    write_file(repo / "beanie" / "b.py", "def b():\n    return 2\n")
    write_file(repo / "beanie" / "c.py", "def c():\n    return 3\n")
    write_file(repo / "tests" / "test_a.py", "def test_a(): pass\n")
    commit_all(repo, "BEANI-1: base")

    git(repo, "checkout", "-q", "-b", "feature")
    write_file(repo / "beanie" / "a.py", "def a():\n    return 10\n")
    write_file(repo / "tests" / "test_new.py", "def test_new(): pass\n")
    commit_all(repo, "BEANI-2: feature change")

    # Advance main with an unrelated change to b.py; merge-base must ignore it
    git(repo, "checkout", "-q", "main")
    write_file(repo / "beanie" / "b.py", "def b():\n    return 20\n")
    commit_all(repo, "BEANI-3: unrelated main commit")
    git(repo, "checkout", "-q", "feature")
    # Uncommitted edit to tracked c.py should also be selected
    write_file(repo / "beanie" / "c.py", "def c():\n    return 30\n")

    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps(
            {
                "beanie/a.py": ["tests/test_a.py"],
                "beanie/b.py": ["tests/test_b.py"],
            }
        ),
        encoding="utf-8",
    )

    code = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--json",
        ]
    )
    assert code == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "tests": ["tests/test_a.py", "tests/test_new.py"],
        "missing_sources": ["beanie/c.py"],
    }


def test_select_unknown_base_ref_raises_git_error_with_hint(
    tm, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(repo / "beanie" / "a.py", "x = 1\n")
    commit_all(repo, "BEANI-1: init")

    map_path = tmp_path / "map.json"
    map_path.write_text(json.dumps({}), encoding="utf-8")

    with pytest.raises(tm.GitError, match="home/v3"):
        tm.main(
            [
                "select",
                "--map",
                str(map_path),
                "--repo",
                str(repo),
                "--base",
                "no-such-ref",
            ]
        )


def test_select_invalid_or_missing_map_raises_error(
    tm, tmp_path: Path
) -> None:
    missing_map = tmp_path / "missing.json"
    with pytest.raises(tm.TestMapError) as caught:
        tm.read_map(missing_map)
    assert str(missing_map) in str(caught.value)
    assert "not found" in str(caught.value).lower()
    assert "test_map.py build" in caught.value.hint
    assert caught.value.hint in str(caught.value)

    bad_map = tmp_path / "bad.json"
    bad_map.write_text(json.dumps({"beanie/a.py": 123}), encoding="utf-8")
    with pytest.raises(ValidationError):
        tm.read_map(bad_map)


def test_misses_counts_from_json_and_text_selection(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sel_json = tmp_path / "selected.json"
    sel_json.write_text(
        json.dumps(
            {
                "tests": ["tests/t1.py", "tests/t2.py"],
                "missing_sources": ["beanie/x.py"],
            }
        ),
        encoding="utf-8",
    )
    code = tm.main(
        [
            "misses",
            "--selected",
            str(sel_json),
            "--failed",
            "tests/t1.py",
            "tests/t3.py",
            "tests/t4.py::test_one",
            "tests/t4.py::test_two",
            "--json",
        ]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {
        "selected_count": 2,
        "failed_count": 3,
        "missed": ["tests/t3.py", "tests/t4.py"],
        "missed_count": 2,
    }

    sel_txt = tmp_path / "selected.txt"
    sel_txt.write_text("tests/t1.py\ntests/t2.py\n", encoding="utf-8")
    code_txt = tm.main(
        [
            "misses",
            "--selected",
            str(sel_txt),
            "--failed",
            "tests/t1.py",
            "tests/t3.py",
        ]
    )
    out = capsys.readouterr().out
    assert code_txt == 0
    assert out.splitlines() == [
        "tests/t3.py",
        "missed: 1 of 2 failed (selected: 2)",
    ]

    tm.main(
        [
            "misses",
            "--selected",
            str(sel_txt),
            "--failed",
            "tests/t1.py",
        ]
    )
    out_zero = capsys.readouterr().out
    assert out_zero.splitlines() == ["missed: 0 of 1 failed (selected: 2)"]

    missing_sel = tmp_path / "no_such_selection.txt"
    with pytest.raises(tm.TestMapError) as caught:
        tm.read_selection(missing_sel)
    assert str(missing_sel) in str(caught.value)
    assert "not found" in str(caught.value).lower()
    assert "test_map.py select" in caught.value.hint
    assert caught.value.hint in str(caught.value)


def test_cli_entrypoint_runs_real_pytest_cov_context_end_to_end(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write_file(
        repo / "pkg" / "__init__.py",
        "",
    )
    write_file(
        repo / "pkg" / "calc.py",
        "def add(a: int, b: int) -> int:\n    return a + b\n",
    )
    write_file(
        repo / "pkg" / "extra.py",
        "def mul(a: int, b: int) -> int:\n    return a * b\n",
    )
    write_file(
        repo / "tests" / "test_calc.py",
        "from pkg.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    )
    write_file(
        repo / "tests" / "test_extra.py",
        "from pkg.extra import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
    )
    commit_all(repo, "BEANI-1: initial project")

    env = {**environment_without_coverage(), "COVERAGE_CORE": "ctrace"}
    cov_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=pkg",
            "--cov-branch",
            "--cov-context=test",
            "-p",
            "no:cacheprovider",
            "tests",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cov_run.returncode == 0, cov_run.stderr + cov_run.stdout

    map_path = tmp_path / "test_map.json"
    build_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "build",
            "--coverage",
            str(repo / ".coverage"),
            "--repo",
            str(repo),
            "--output",
            str(map_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build_run.returncode == 0, build_run.stderr
    built = json.loads(map_path.read_text(encoding="utf-8"))
    assert built == {
        "pkg/calc.py": ["tests/test_calc.py"],
        "pkg/extra.py": ["tests/test_extra.py"],
    }

    git(repo, "checkout", "-q", "-b", "work")
    write_file(
        repo / "pkg" / "calc.py",
        "def add(a: int, b: int) -> int:\n    return a + b + 0\n",
    )
    # only the source is committed: the run left .coverage and bytecode
    # files that select would (rightly) report as not in the map
    git(repo, "add", "pkg/calc.py")
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-q",
        "-m",
        "BEANI-2: touch calc",
    )

    sel_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--base",
            "main",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert sel_run.returncode == 0, sel_run.stderr
    sel_file = tmp_path / "sel.json"
    sel_file.write_text(sel_run.stdout, encoding="utf-8")
    assert json.loads(sel_run.stdout) == {
        "tests": ["tests/test_calc.py"],
        "missing_sources": [],
    }

    miss_run = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "misses",
            "--selected",
            str(sel_file),
            "--failed",
            "tests/test_calc.py",
            "tests/test_extra.py",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert miss_run.returncode == 0, miss_run.stderr
    assert json.loads(miss_run.stdout) == {
        "selected_count": 1,
        "failed_count": 2,
        "missed": ["tests/test_extra.py"],
        "missed_count": 1,
    }


def test_select_says_so_for_a_changed_file_that_is_not_python(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps({"beanie/a.py": ["tests/t1.py"]}), encoding="utf-8"
    )

    code = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--files",
            "beanie/_renames.json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert "beanie/_renames.json" in captured.err
    assert "hint" in captured.err.lower()


def test_select_with_only_mapped_sources_exits_0_without_a_message(
    tm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    map_path = tmp_path / "map.json"
    map_path.write_text(
        json.dumps({"beanie/a.py": ["tests/t1.py"]}), encoding="utf-8"
    )
    code = tm.main(
        [
            "select",
            "--map",
            str(map_path),
            "--repo",
            str(repo),
            "--files",
            "beanie/a.py",
            "tests/test_new.py",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert captured.out.splitlines() == ["tests/t1.py", "tests/test_new.py"]
