"""The external-merges audit script fails loudly on git errors and returns
non-zero when external commits are present (BEANI-1235)."""

import os
import subprocess
from pathlib import Path

from tests.support.process import REPOSITORY

SCRIPT = REPOSITORY / "scripts" / "check_external_merges.sh"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = {**os.environ, **(env or {})}
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _commit(
    repo: Path,
    filename: str,
    content: str,
    author_name: str,
    author_email: str,
    message: str,
) -> str:
    (repo / filename).write_text(content, encoding="utf-8")
    _git(repo, "add", filename)
    _git(
        repo,
        "commit",
        "-m",
        message,
        env={
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
        },
    )
    return _git(repo, "rev-parse", "HEAD")


def _setup_repo_with_origin(tmp_path: Path) -> tuple[Path, str]:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-b", "main", str(work))
    _git(work, "remote", "add", "origin", str(origin))
    audit_head = _commit(
        work,
        "base.txt",
        "base\n",
        "Roman Right",
        "roman@example.test",
        "Audit snapshot",
    )
    _git(work, "push", "-u", "origin", "main")
    return work, audit_head


def _run_script(
    cwd: Path,
    *,
    audit_head: str | None = None,
    maintainer: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if audit_head is not None:
        env["AUDIT_HEAD"] = audit_head
    cmd = ["bash", str(SCRIPT)]
    if maintainer is not None:
        cmd.append(maintainer)
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_fails_loudly_when_audit_head_is_missing(tmp_path):
    work, _ = _setup_repo_with_origin(tmp_path)
    result = _run_script(
        work, audit_head="0000000000000000000000000000000000000001"
    )
    assert result.returncode != 0
    assert result.stderr.strip() != ""
    assert "no new external commits since the audit" not in result.stdout


def test_fails_loudly_when_audit_head_is_not_a_commit(tmp_path):
    work, _ = _setup_repo_with_origin(tmp_path)
    blob_sha = _git(work, "rev-parse", "HEAD:base.txt")
    result = _run_script(work, audit_head=blob_sha)
    assert result.returncode != 0
    assert result.stderr.strip() != ""
    assert "no new external commits since the audit" not in result.stdout


def test_fails_loudly_when_origin_main_is_missing(tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "other", str(origin))
    work = tmp_path / "work"
    _git(tmp_path, "init", "-b", "other", str(work))
    _git(work, "remote", "add", "origin", str(origin))
    audit_head = _commit(
        work,
        "base.txt",
        "base\n",
        "Roman Right",
        "roman@example.test",
        "Audit snapshot",
    )
    _git(work, "push", "-u", "origin", "other")
    result = _run_script(work, audit_head=audit_head)
    assert result.returncode != 0
    assert result.stderr.strip() != ""
    assert "no new external commits since the audit" not in result.stdout


def test_fails_loudly_in_an_empty_repository(tmp_path):
    empty = tmp_path / "empty"
    _git(tmp_path, "init", "-b", "main", str(empty))
    result = _run_script(empty)
    assert result.returncode != 0
    assert result.stderr.strip() != ""
    assert "no new external commits since the audit" not in result.stdout


def test_exits_nonzero_and_lists_external_commits(tmp_path):
    work, audit_head = _setup_repo_with_origin(tmp_path)
    _commit(
        work,
        "maint.txt",
        "m\n",
        "Roman Right",
        "roman@example.test",
        "Maintainer change",
    )
    _commit(
        work,
        "ext.txt",
        "e\n",
        "External Contributor",
        "ext@example.test",
        "External patch",
    )
    _git(work, "push", "origin", "main")
    result = _run_script(work, audit_head=audit_head)
    assert result.returncode == 1
    assert "External Contributor" in result.stdout
    assert "External patch" in result.stdout
    assert "Maintainer change" not in result.stdout
    assert "no new external commits since the audit" not in result.stdout


def test_custom_maintainer_argument_filters_that_maintainer(tmp_path):
    work, audit_head = _setup_repo_with_origin(tmp_path)
    _commit(
        work,
        "custom.txt",
        "c\n",
        "Custom Maintainer",
        "custom@example.test",
        "Custom change",
    )
    _commit(
        work,
        "roman.txt",
        "r\n",
        "Roman Right",
        "roman@example.test",
        "Other author change",
    )
    _git(work, "push", "origin", "main")
    result = _run_script(
        work, audit_head=audit_head, maintainer="Custom Maintainer"
    )
    assert result.returncode == 1
    assert "Roman Right" in result.stdout
    assert "Other author change" in result.stdout
    assert "Custom Maintainer" not in result.stdout


def test_exits_zero_when_only_maintainer_commits_landed(tmp_path):
    work, audit_head = _setup_repo_with_origin(tmp_path)
    _commit(
        work,
        "maint.txt",
        "m\n",
        "Roman Right",
        "roman@example.test",
        "Maintainer change",
    )
    _git(work, "push", "origin", "main")
    result = _run_script(work, audit_head=audit_head)
    assert result.returncode == 0
    assert result.stderr == ""
    assert "no new external commits since the audit" in result.stdout


def test_a_subject_that_holds_the_maintainer_name_does_not_hide_the_commit(
    tmp_path,
):
    """Only the author field decides (audit S6-410): a subject that reads
    `x|Roman Right` must not drop an external commit from the list."""
    work, audit_head = _setup_repo_with_origin(tmp_path)
    _commit(
        work,
        "sneaky.txt",
        "s\n",
        "External Contributor",
        "ext@example.test",
        "Fix|Roman Right",
    )
    _git(work, "push", "origin", "main")
    result = _run_script(work, audit_head=audit_head)
    assert result.returncode == 1
    assert "External Contributor" in result.stdout
