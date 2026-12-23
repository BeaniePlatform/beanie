"""Rules for the coverage data in the CI workflow (BEANI-1845, BEANI-1895).

Every job that runs pytest must measure coverage, keep its data under its own
name, upload it, and be waited for by the job `coverage-check`, which combines
the data of all jobs. A job that does one of these wrong, or a new job that
does none, makes `coverage-check` lie, so the rules are checked on the
workflow file and the jobs are taken from the file.

A line of a shell script is read the way the shell reads it (`shlex`): quotes
keep their content in one word, `&&`, `||`, `;`, `|` and brackets end a
command. A run of pytest is the word `pytest` and the words after it up to
the end of the command.
"""

import shlex
from collections.abc import Mapping
from typing import Any

CHECK_JOB = "coverage-check"
INDEX = "${{ strategy.job-index }}"
UPLOAD_ACTION = "actions/upload-artifact@"
DOWNLOAD_ACTION = "actions/download-artifact@"
SOURCE = "--cov=beanie"
OPERATOR_CHARS = frozenset("();<>|&")

Jobs = Mapping[str, Any]
Run = list[str]


def _words(line: str) -> list[str]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:  # a quote that is never closed
        return line.split()


def _commands(line: str) -> list[Run]:
    """The commands of a line: the words between the operators of the shell."""
    commands: list[Run] = [[]]
    for word in _words(line):
        if set(word) <= OPERATOR_CHARS:
            commands.append([])
        else:
            commands[-1].append(word)
    return commands


def _runs_in(line: str) -> list[Run]:
    """The runs of pytest in a line, each as the words from `pytest` on. A
    word with spaces is a quoted command (`bash -c "pytest x"`): it is read
    as a line of its own. An install of pytest is not a run."""
    runs: list[Run] = []
    for command in _commands(line):
        for place, word in enumerate(command):
            if " " in word:
                runs.extend(_runs_in(word))
            elif word == "pytest":
                if "install" not in command[:place]:
                    runs.append(command[place:])
                break
    return runs


def pytest_runs(job: Mapping[str, Any]) -> list[Run]:
    """The runs of pytest of a job. A `run` may be a shell block with other
    commands around pytest; a folded `>` block is one line."""
    runs: list[Run] = []
    for step in job.get("steps", []):
        for line in str(step.get("run", "")).splitlines():
            runs.extend(_runs_in(line))
    return runs


def jobs_with_pytest(jobs: Jobs) -> list[str]:
    return [name for name, job in jobs.items() if pytest_runs(job)]


def suffix(job: Mapping[str, Any]) -> str:
    """A matrix job has many runs and needs the index in the name of its
    data; a job without a matrix has one run and a plain name."""
    return f"-{INDEX}" if "matrix" in job.get("strategy", {}) else ""


def _uploads(job: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        step
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith(UPLOAD_ACTION)
    ]


def job_problems(name: str, job: Mapping[str, Any]) -> list[str]:
    """What is wrong with the coverage of one job that runs pytest."""
    found: list[str] = []
    runs = pytest_runs(job)
    for words in runs:
        command = " ".join(words)
        if "--no-cov" in words:
            found.append(f"{name}: coverage is turned off: {command}")
        elif SOURCE not in words:
            found.append(f"{name}: no {SOURCE} in: {command}")
        if len(runs) > 1 and "--cov-append" not in words:
            # several runs of one job add to one data file
            found.append(f"{name}: no --cov-append in: {command}")
    wanted = f".coverage.{name}{suffix(job)}"
    if job.get("env", {}).get("COVERAGE_FILE") != wanted:
        found.append(f"{name}: env COVERAGE_FILE must be {wanted}")
    uploads = _uploads(job)
    if len(uploads) != 1:
        found.append(f"{name}: needs one upload of the coverage data")
        return found
    upload = uploads[0]
    options = upload.get("with", {})
    if options.get("name") != f"coverage-{name}{suffix(job)}":
        found.append(
            f"{name}: upload name must be coverage-{name}{suffix(job)}"
        )
    if options.get("path") != ".coverage.*":
        found.append(f"{name}: upload path must be .coverage.*")
    if options.get("include-hidden-files") is not True:
        # the files start with a dot: without this they are not uploaded
        found.append(f"{name}: upload needs include-hidden-files: true")
    if options.get("if-no-files-found") != "error":
        found.append(f"{name}: upload needs if-no-files-found: error")
    if upload.get("if") != "always()":
        found.append(f"{name}: upload needs if: always()")
    return found


def check_job_problems(jobs: Jobs, tested: list[str]) -> list[str]:
    """What is wrong with the job that combines the data."""
    job = jobs.get(CHECK_JOB)
    if job is None:
        return [f"the workflow has no job {CHECK_JOB}"]
    found: list[str] = []
    needs = job.get("needs", [])
    needs = [needs] if isinstance(needs, str) else list(needs)
    for name in tested:
        if name not in needs:
            found.append(f"{CHECK_JOB} does not wait for {name} (needs)")
    for name in needs:
        if name not in tested:
            found.append(f"{CHECK_JOB} waits for {name}, which runs no tests")
    steps = job.get("steps", [])
    downloads = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith(DOWNLOAD_ACTION)
    ]
    options = downloads[0].get("with", {}) if len(downloads) == 1 else {}
    if (
        options.get("pattern") != "coverage-*"
        or options.get("merge-multiple") is not True
        or options.get("path") != "coverage-data"
    ):
        found.append(
            f"{CHECK_JOB}: one download-artifact with pattern coverage-*, "
            "merge-multiple: true and path coverage-data"
        )
    commands = [str(step.get("run", "")) for step in steps]
    if not any(
        "coverage combine coverage-data" in c
        and "coverage json -o coverage.json" in c
        for c in commands
    ):
        found.append(f"{CHECK_JOB}: no step with coverage combine and json")
    if "python -m tests.ci.coverage_check coverage.json" not in commands:
        found.append(f"{CHECK_JOB}: no step that runs tests.ci.coverage_check")
    return found


def problems(jobs: Jobs) -> list[str]:
    tested = [name for name in jobs_with_pytest(jobs) if name != CHECK_JOB]
    if not tested:
        return ["the workflow has no job that runs pytest"]
    found: list[str] = []
    for name in tested:
        found.extend(job_problems(name, jobs[name]))
    found.extend(check_job_problems(jobs, tested))
    return found
