"""Code that reads the folder or the environment of its process runs in a
real child process with its own folder and env. A test never changes the
folder or the variables of the test process itself (a test uses only
monkeypatch.setenv and delenv)."""

import json
import os
import selectors
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]

IMPORT_BLOCKER = """
import importlib.abc, sys

class _Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        for prefix in BLOCKED:
            if fullname == prefix or fullname.startswith(prefix + "."):
                if isinstance(BLOCKED, dict):
                    raise BLOCKED[prefix]
                raise ModuleNotFoundError(
                    f"No module named {fullname!r}", name=fullname
                )
        return None
sys.meta_path.insert(0, _Block())
"""


COVERAGE_PREFIXES = ("COV_CORE_", "COVERAGE_")


def environment_without_coverage() -> dict[str, str]:
    """The environment of this process without the variables that pytest-cov
    sets for its children (`COV_CORE_*`, `COVERAGE_*`): a child started with this env does
    not start coverage, so it does not import the package under test by
    itself (the coverage start-up would)."""
    return {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(COVERAGE_PREFIXES)
    }


def run_python(
    code: str,
    *,
    args: Sequence[str] = (),
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 60.0,
    isolated: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run `code` with the python of the tests, in `cwd`, with exactly `env`
    (None: the environment of this process). `isolated=False` leaves out
    `-I`, so that `cwd` is on sys.path: pass `cwd=REPOSITORY` for code that
    imports `beanie` or `tests` from the checkout under test. `args` are
    the `sys.argv[1:]` of the code."""
    flags = ["-I"] if isolated else []
    return subprocess.run(
        [sys.executable, *flags, "-c", code, *args],
        cwd=cwd,
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def run_python_json(
    code: str,
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 60.0,
    isolated: bool = True,
) -> object:
    """Like `run_python`; the code prints one JSON value, which comes back."""
    done = run_python(
        code, cwd=cwd, env=env, timeout=timeout, isolated=isolated
    )
    if done.returncode != 0:
        raise AssertionError(
            f"the subprocess failed ({done.returncode}):\n{done.stderr}"
        )
    return json.loads(done.stdout)


def run_pytest(
    *args: str,
    cwd: Path = REPOSITORY,
    env: Mapping[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    """Run `python -m pytest <args>` from `cwd` (the repository root, so that
    the child can import `tests.support`). For a test that checks what a helper
    does to a whole test run (a skip, a failure)."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        cwd=cwd,
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def read_until(
    process: subprocess.Popen[str], text: str, seconds: float
) -> str:
    """Read the standard output of `process` until `text` is in what was
    read, the time is over or the process ends; return what was read."""
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + seconds
    read = ""
    while text not in read and time.monotonic() < deadline:
        if not selector.select(timeout=0.2):
            continue
        line = process.stdout.readline()
        if not line:
            break
        read += line
    selector.close()
    return read


def stop(process: subprocess.Popen[str]) -> str:
    """End a child that serves, and return the rest of its output."""
    process.terminate()
    try:
        rest, _ = process.communicate(timeout=15.0)
    except subprocess.TimeoutExpired:
        process.kill()
        rest, _ = process.communicate()
    return rest
