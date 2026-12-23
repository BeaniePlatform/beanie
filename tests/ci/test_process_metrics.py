"""The process numbers of BEANI-2351: scripts/process_metrics.py.

What git alone can tell: commits per cluster (the first `BEANI-N` or `BT-N`
task number in the subject), the first and the last commit time, lane minutes from the ptest
logs. Review rounds are not in git: the manager keeps them in an optional
JSON file.

Out of scope: a short hash that matches two commits (a 7-digit prefix cannot
be made ambiguous in a test repository); git refuses it and so does the log
check.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

GIT_RUN_SCRIPT = REPOSITORY / "scripts" / "git_run.py"
SCRIPT = REPOSITORY / "scripts" / "process_metrics.py"

HOUR = 3600
DAY = 24 * HOUR
# 2026-05-28 19:06:40 UTC; T0 + DAY is 2026-05-29 19:06:40 UTC.
T0 = 1_780_000_000

PASSED_LOG = """\
hash {head}
ptest: slot 1, cap 5G, args: tests/ci -n2
collected 12 items
============ 12 passed, 3 skipped in 61.50s (0:01:01) ============
"""

FAILED_LOG = """\
hash {head}
========== 1 failed, 11 passed in 600.00s (0:10:00) ==========
"""

ERROR_LOG = """\
hash {head}
==== 2 passed, 1 failed, 2 errors, 3 warnings in 12.00s ====
"""

QUIET_LOG = """\
hash {head}
12 passed in 30.25s
"""

CUT_LOG = """\
hash {head}
collected 12 items
"""


@pytest.fixture(scope="module")
def pm():
    with (
        loaded_script("git_run", GIT_RUN_SCRIPT),
        loaded_script("process_metrics", SCRIPT) as module,
    ):
        yield module


def git(
    repo: Path,
    *args: str,
    author_when: int | None = None,
    commit_when: int | None = None,
) -> None:
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
    if author_when is not None:
        env["GIT_AUTHOR_DATE"] = f"{author_when} +0000"
    if commit_when is not None:
        env["GIT_COMMITTER_DATE"] = f"{commit_when} +0000"
    subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
    )


def commit(
    repo: Path,
    subject: str,
    when: int,
    *,
    commit_when: int | None = None,
) -> None:
    (repo / "f.txt").write_text(f"{subject} {when}\n")
    git(repo, "add", "f.txt")
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-q",
        "-m",
        subject,
        author_when=when,
        commit_when=when if commit_when is None else commit_when,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "BEANI-1: red test", T0)
    commit(tmp_path, "BEANI-2: other", T0 + HOUR)
    commit(tmp_path, "BEANI-1: implement", T0 + 5 * HOUR)
    commit(tmp_path, "no cluster prefix", T0 + 6 * HOUR)
    commit(tmp_path, "BEANI-1: fix", T0 + DAY)
    return tmp_path


def head_of(repo: Path) -> str:
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def write_log(directory: Path, name: str, template: str, head: str) -> Path:
    log = directory / name
    log.write_text(template.format(head=head))
    return log


def test_cluster_of_takes_the_first_task_number_of_the_subject(pm) -> None:
    assert pm.cluster_of("BEANI-2351: stage 1") == "BEANI-2351"
    assert pm.cluster_of("BT-270: GHSA paging stops") == "BT-270"
    assert pm.cluster_of("BEANI-12, BEANI-34: two") == "BEANI-12"
    assert pm.cluster_of("BT-304 BT-313: images behind a proxy") == "BT-304"
    assert pm.cluster_of("fix BEANI-2351 later") == "BEANI-2351"
    assert (
        pm.cluster_of("test(fix-s6): RED tests for S6 rows (BT-231, BT-232)")
        == "BT-231"
    )
    assert pm.cluster_of("fix(mcp): S3-028 loud refusal") is None
    assert pm.cluster_of("no task number here") is None
    assert pm.cluster_of("beani-2351: lower") is None
    assert pm.cluster_of("bt-270: lower") is None
    assert pm.cluster_of("BEANI-: no number") is None
    assert pm.cluster_of("BEANI-1234a: trailing letter") is None
    assert pm.cluster_of("XBT-270: glued prefix") is None


def test_clusters_group_the_subject_styles_in_use_now(
    pm, tmp_path: Path
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "BT-270: first", T0)
    commit(tmp_path, "fix(access): a thing (BT-270)", T0 + HOUR)
    commit(tmp_path, "test(fix-s6): red (BT-231, BT-232)", T0 + 2 * HOUR)
    commit(tmp_path, "fix(mcp): S3-028 no task number", T0 + 3 * HOUR)
    rows = {row.cluster: row for row in pm.clusters(tmp_path, "main")}
    assert set(rows) == {"BT-270", "BT-231"}
    assert rows["BT-270"].commits == 2
    assert rows["BT-270"].lead_hours == 1.0


def test_clusters_count_commits_and_lead_time(pm, repo: Path) -> None:
    rows = {row.cluster: row for row in pm.clusters(repo, "main")}
    assert set(rows) == {"BEANI-1", "BEANI-2"}
    one = rows["BEANI-1"]
    assert one.commits == 3
    assert one.first_commit == T0
    assert one.last_commit == T0 + DAY
    assert one.lead_hours == 24.0
    assert rows["BEANI-2"].commits == 1
    assert rows["BEANI-2"].lead_hours == 0.0


def test_clusters_use_author_date_for_first_and_commit_date_for_last(
    pm, tmp_path: Path
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "BEANI-7: rebased", T0, commit_when=T0 + 2 * HOUR)
    rows = pm.clusters(tmp_path, "main")
    assert len(rows) == 1
    assert rows[0].first_commit == T0
    assert rows[0].last_commit == T0 + 2 * HOUR
    assert rows[0].lead_hours == 2.0


def test_since_drops_clusters_that_started_earlier(pm, repo: Path) -> None:
    rows = pm.clusters(repo, "main", since=T0 + HOUR)
    assert [row.cluster for row in rows] == ["BEANI-2"]


def test_rounds_come_from_the_notes_file(
    pm, repo: Path, tmp_path: Path
) -> None:
    notes = tmp_path / "notes.json"
    notes.write_text(
        json.dumps({"BEANI-1": {"review_rounds": 2}, "BEANI-99": {}})
    )
    rows = {
        row.cluster: row
        for row in pm.clusters(repo, "main", notes=pm.read_notes(notes))
    }
    assert rows["BEANI-1"].review_rounds == 2
    assert rows["BEANI-2"].review_rounds is None
    assert "BEANI-99" not in rows


def test_invalid_notes_file_is_a_pydantic_error(pm, tmp_path: Path) -> None:
    notes = tmp_path / "notes.json"
    notes.write_text(json.dumps({"BEANI-1": {"review_rounds": -1}}))
    with pytest.raises(ValidationError):
        pm.read_notes(notes)
    notes.write_text(json.dumps({"BEANI-1": {"unknown": 1}}))
    with pytest.raises(ValidationError):
        pm.read_notes(notes)


def test_log_with_summary(pm, repo: Path, tmp_path: Path) -> None:
    head = head_of(repo)
    log = write_log(tmp_path, "a.log", PASSED_LOG, head)
    run = pm.read_log(log, repo)
    assert run.git_hash == head
    assert run.passed == 12
    assert run.failed == 0
    assert run.skipped == 3
    assert run.seconds == 61.5
    assert run.finished is True
    assert run.green is True


def test_log_with_failures_is_not_green(
    pm, repo: Path, tmp_path: Path
) -> None:
    log = write_log(tmp_path, "b.log", FAILED_LOG, head_of(repo))
    run = pm.read_log(log, repo)
    assert (run.passed, run.failed) == (11, 1)
    assert run.seconds == 600.0
    assert run.green is False


def test_log_counts_errors_as_failed_and_ignores_warnings(
    pm, repo: Path, tmp_path: Path
) -> None:
    short = head_of(repo)[:7]
    log = write_log(tmp_path, "err.log", ERROR_LOG, short)
    run = pm.read_log(log, repo)
    assert run.git_hash == short
    assert run.passed == 2
    assert run.failed == 3
    assert run.seconds == 12.0
    assert run.green is False


def test_quiet_summary_line(pm, repo: Path, tmp_path: Path) -> None:
    log = write_log(tmp_path, "c.log", QUIET_LOG, head_of(repo))
    run = pm.read_log(log, repo)
    assert run.passed == 12
    assert run.seconds == 30.25


def test_cut_log_is_unfinished_and_never_green(
    pm, repo: Path, tmp_path: Path
) -> None:
    log = write_log(tmp_path, "d.log", CUT_LOG, head_of(repo))
    run = pm.read_log(log, repo)
    assert run.finished is False
    assert run.green is False
    assert run.seconds is None


def test_log_without_hash_line_is_refused(
    pm, repo: Path, tmp_path: Path
) -> None:
    for name, content in [
        ("no_hash.log", "12 passed in 3.00s\n"),
        ("empty.log", ""),
        ("embedded_hex.log", "run_abcdef0_tag\n12 passed in 3.00s\n"),
    ]:
        log = tmp_path / name
        log.write_text(content)
        with pytest.raises(pm.LogError, match="first line"):
            pm.read_log(log, repo)


def test_lane_minutes_add_finished_runs_only(
    pm, repo: Path, tmp_path: Path
) -> None:
    head = head_of(repo)
    for name, text in [("a", PASSED_LOG), ("b", FAILED_LOG), ("d", CUT_LOG)]:
        write_log(tmp_path, f"{name}.log", text, head)
    runs = pm.read_logs(sorted(tmp_path.glob("*.log")), repo)
    assert len(runs) == 3
    assert pm.lane_minutes(runs) == pytest.approx((61.5 + 600.0) / 60)


def test_report_text_has_the_numbers(
    pm, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(tmp_path, "a.log", PASSED_LOG, head_of(repo))
    code = pm.main(
        [
            "--repo",
            str(repo),
            "--ref",
            "main",
            "--logs",
            str(tmp_path / "a.log"),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "BEANI-1" in out
    assert "24.0" in out
    assert "lane minutes: 1.0" in out
    assert "median lead hours" in out


def test_report_text_with_since_and_notes(
    pm, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "BEANI-3: next day", T0 + DAY)
    notes = tmp_path / "notes.json"
    notes.write_text(json.dumps({"BEANI-3": {"review_rounds": 3}}))
    code = pm.main(
        [
            "--repo",
            str(repo),
            "--ref",
            "main",
            "--since",
            "2026-05-29",
            "--notes",
            str(notes),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "BEANI-3" in out
    assert "BEANI-1" not in out
    assert "BEANI-2" not in out
    assert "     3" in out
    assert "lane minutes: 0.0" in out


def test_report_json_is_the_same_numbers(
    pm, repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(tmp_path, "a.log", PASSED_LOG, head_of(repo))
    pm.main(
        [
            "--repo",
            str(repo),
            "--ref",
            "main",
            "--logs",
            str(tmp_path / "*.log"),
            "--logs",
            str(tmp_path / "a.log"),
            "--json",
        ]
    )
    data = json.loads(capsys.readouterr().out)
    assert [row["cluster"] for row in data["clusters"]] == [
        "BEANI-1",
        "BEANI-2",
    ]
    assert data["clusters"][0]["lead_hours"] == 24.0
    assert data["lane_minutes"] == pytest.approx(61.5 / 60)
    assert data["median_lead_hours"] == 12.0
    assert len(data["runs"]) == 1


def test_report_json_when_no_clusters_match(
    pm, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = pm.main(
        [
            "--repo",
            str(repo),
            "--ref",
            "main",
            "--since",
            "2099-01-01",
            "--json",
        ]
    )
    data = json.loads(capsys.readouterr().out)
    assert code == 0
    assert data == {
        "clusters": [],
        "median_lead_hours": None,
        "lane_minutes": 0.0,
        "runs": [],
    }


def test_unknown_ref_is_an_error_with_a_hint(pm, repo: Path) -> None:
    with pytest.raises(pm.GitError, match="home/v3"):
        pm.clusters(repo, "no-such-ref")


def test_cli_entrypoint_runs_as_script(repo: Path) -> None:
    done = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--ref",
            "main",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert [row["cluster"] for row in data["clusters"]] == [
        "BEANI-1",
        "BEANI-2",
    ]


def test_a_hash_that_is_no_commit_of_the_repository_is_refused(
    pm, repo: Path, tmp_path: Path
) -> None:
    for name, word in [
        ("unknown.log", "0123456789abcdef0123456789abcdef01234567"),
        ("word.log", "defaced"),
        ("date.log", "20261222"),
    ]:
        log = write_log(tmp_path, name, PASSED_LOG, word)
        with pytest.raises(pm.LogError, match="commit") as caught:
            pm.read_log(log, repo)
        assert name in str(caught.value)
        assert "Hint" in str(caught.value)


def test_a_log_with_a_non_commit_word_before_the_hash_still_reads(
    pm, repo: Path, tmp_path: Path
) -> None:
    head = head_of(repo)
    log = tmp_path / "x.log"
    log.write_text(f"run 20261222 at {head}\n12 passed in 3.00s\n")
    assert pm.read_log(log, repo).git_hash == head


def test_the_report_refuses_a_log_with_an_unknown_hash(
    pm, repo: Path, tmp_path: Path
) -> None:
    write_log(tmp_path, "bad.log", PASSED_LOG, "defaced")
    with pytest.raises(pm.LogError, match="commit"):
        pm.main(
            [
                "--repo",
                str(repo),
                "--ref",
                "main",
                "--logs",
                str(tmp_path / "bad.log"),
            ]
        )


def test_the_since_help_says_at_or_after_the_day() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    text = " ".join(done.stdout.split())
    assert "started later" not in text
    assert "at or after" in text
