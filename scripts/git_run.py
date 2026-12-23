"""One way to run git for the process scripts."""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(Exception):
    """A git command failed. The text carries git's own message and a hint."""

    def __init__(self, args: list[str], message: str) -> None:
        self.args_run = args
        detail = message.strip() or "(no stderr)"
        super().__init__(
            f"git {' '.join(args)} failed: {detail}. Hint: run from "
            "a clone that has the ref (for the base use home/v3, for example "
            "`git fetch home` first)."
        )


def git(repo: Path, *args: str) -> str:
    """Run `git <args>` in `repo` and return stdout."""
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise GitError(list(args), done.stderr)
    return done.stdout


def normalize_repo_path(raw: str, repo_root: Path) -> str | None:
    """Normalize `raw` to a POSIX path relative to `repo_root`, or None if outside."""
    cleaned = raw.replace("\\", "/").strip()
    if not cleaned:
        return None
    candidate = Path(cleaned)
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (repo_root / candidate).resolve()
    )
    if not resolved.is_relative_to(repo_root):
        return None
    return resolved.relative_to(repo_root).as_posix()
