"""The process numbers of the board: lead time and commits per
cluster from git, lane minutes from the ptest logs.

    python scripts/process_metrics.py --ref home/v3 --since 2026-12-01 \
        --logs 'LOGDIR/*.log' --notes notes.json [--json]

What git alone can tell, and what it cannot:
- A cluster is the first task identifier of a commit subject matching
  `CLUSTER` anywhere in it (for example `TASK-N: text` or
  `fix(access): text (TASK-N, TASK-M)`). A subject without one is not counted.
  Commits count and the first commit time (author date) are exact.
- Lead time is the first commit to the LAST commit of the cluster on the ref
  (commit date). v3 is fast-forwarded, so the commit date is the date of the
  last rebase, which is the day before the push at most; git does not keep
  the push time. It is a good estimate, not the push time.
- Review rounds are NOT in git. The manager may keep them in a JSON file
  `{"ISSUE-1": {"review_rounds": 2}}`; without it the column is empty.
- Lane minutes are the wall seconds that the summary line of each ptest log
  prints. The first line of a log must name a commit of the repository (the
  run evidence rule); a hash that git does not know is refused.
  A log whose summary line is missing (a cut or killed run) is counted as
  unfinished and adds no minutes. The exit code is not in the log:
  a run is green when it finished and has no failed or error.
"""

from __future__ import annotations

import argparse
import datetime
import glob
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from git_run import GitError, git
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

__all__ = ["GitError", "LogError", "main"]

CLUSTER = re.compile(r"(?<![A-Za-z0-9])((?:BEANI|BT)-\d+)\b")
SUMMARY = re.compile(r"^[= ]*(?P<counts>\d+ [a-z]+.*?) in (?P<sec>[\d.]+)s")
COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)")
HASH = re.compile(r"\b[0-9a-f]{7,40}\b")


class LogError(Exception):
    """A ptest log has no hash of a commit of the repository on its first
    line."""


class Notes(BaseModel):
    """What the manager keeps about one cluster; git does not know it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    review_rounds: int | None = Field(default=None, ge=0)


class ClusterRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cluster: str
    commits: int
    first_commit: int
    last_commit: int
    lead_hours: float
    review_rounds: int | None = None


class LaneRun(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    git_hash: str
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    seconds: float | None = None

    @property
    def finished(self) -> bool:
        return self.seconds is not None

    @property
    def green(self) -> bool:
        return self.finished and self.failed == 0


def cluster_of(subject: str) -> str | None:
    found = CLUSTER.search(subject)
    return found.group(1) if found else None


def read_notes(path: Path) -> dict[str, Notes]:
    adapter = TypeAdapter(dict[str, Notes])
    return adapter.validate_json(path.read_text(encoding="utf-8"))


def clusters(
    repo: Path,
    ref: str,
    since: int = 0,
    notes: dict[str, Notes] | None = None,
) -> list[ClusterRow]:
    """One row per cluster that has a commit on `ref` and started at or after
    `since` (unix seconds)."""
    out = git(repo, "log", "--format=%at%x1f%ct%x1f%s", ref)
    times: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for line in out.splitlines():
        authored, committed, subject = line.split("\x1f", 2)
        cluster = cluster_of(subject)
        if cluster is not None:
            times[cluster].append((int(authored), int(committed)))
    rows = []
    for cluster, stamps in sorted(times.items()):
        first = min(a for a, _ in stamps)
        last = max(c for _, c in stamps)
        if first < since:
            continue
        note = (notes or {}).get(cluster)
        rows.append(
            ClusterRow(
                cluster=cluster,
                commits=len(stamps),
                first_commit=first,
                last_commit=last,
                lead_hours=round((last - first) / 3600, 2),
                review_rounds=note.review_rounds if note else None,
            )
        )
    return rows


def _is_commit(repo: Path, word: str) -> bool:
    try:
        git(repo, "rev-parse", "--verify", "--quiet", f"{word}^{{commit}}")
    except GitError:
        return False
    return True


def read_log(path: Path, repo: Path) -> LaneRun:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    words = HASH.findall(lines[0]) if lines else []
    if not words:
        raise LogError(
            f"{path}: the first line must print the git hash the run used "
            "(the run evidence rule). Hint: start the run script with "
            "`echo hash $(git rev-parse HEAD)`."
        )
    head = next((word for word in words if _is_commit(repo, word)), None)
    if head is None:
        raise LogError(
            f"{path}: the hash on the first line ({', '.join(words)}) is no "
            f"commit of {repo}. Hint: run the log's script from this "
            "repository and start it with `echo hash $(git rev-parse HEAD)`."
        )
    passed = 0
    failed = 0
    skipped = 0
    seconds: float | None = None
    for line in reversed(lines):
        found = SUMMARY.match(line)
        if found is None:
            continue
        seconds = float(found.group("sec"))
        for number, word in COUNT.findall(found.group("counts")):
            if word == "passed":
                passed = int(number)
            elif word == "skipped":
                skipped = int(number)
            else:
                failed += int(number)
        break
    return LaneRun(
        path=str(path),
        git_hash=head,
        passed=passed,
        failed=failed,
        skipped=skipped,
        seconds=seconds,
    )


def read_logs(paths: list[Path], repo: Path) -> list[LaneRun]:
    return [read_log(path, repo) for path in paths]


def lane_minutes(runs: list[LaneRun]) -> float:
    return sum(run.seconds for run in runs if run.seconds is not None) / 60


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--ref", default="home/v3")
    ap.add_argument(
        "--since",
        help="YYYY-MM-DD: clusters that started at or after this day",
    )
    ap.add_argument("--notes", type=Path, help="JSON with review_rounds")
    ap.add_argument("--logs", action="append", default=[], help="glob")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    since = 0
    if args.since:
        day = datetime.date.fromisoformat(args.since)
        since = int(
            datetime.datetime.combine(
                day, datetime.time(), datetime.UTC
            ).timestamp()
        )
    notes = read_notes(args.notes) if args.notes else None
    rows = clusters(args.repo, args.ref, since, notes)
    paths = sorted({Path(p) for g in args.logs for p in glob.glob(g)})
    runs = read_logs(paths, args.repo)
    median = (
        statistics.median(row.lead_hours for row in rows) if rows else None
    )
    minutes = lane_minutes(runs)

    if args.json:
        print(
            json.dumps(
                {
                    "clusters": [row.model_dump() for row in rows],
                    "median_lead_hours": median,
                    "lane_minutes": minutes,
                    "runs": [run.model_dump() for run in runs],
                },
                indent=2,
            )
        )
        return 0

    print("cluster       commits lead_hours rounds")
    for row in rows:
        rounds = "-" if row.review_rounds is None else str(row.review_rounds)
        print(
            f"{row.cluster:13} {row.commits:7} {row.lead_hours:10.1f} "
            f"{rounds:>6}"
        )
    print(f"clusters: {len(rows)}, median lead hours: {median}")
    done = sum(run.finished for run in runs)
    print(f"runs: {len(runs)}, finished: {done}, lane minutes: {minutes:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
