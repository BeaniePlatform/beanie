"""BEANI-1217 / BEANI-1575 (variant A of the task): the library does not
change the process it runs in (no global behavior changes). Outside the entry
points of a command and the processes that Beanie starts itself, a call that
changes the whole process is forbidden: `os.umask`, `os.chdir`,
`logging.basicConfig`, `logging.config.*`, `signal.signal`, a change of
`sys.path` or of `os.environ`, `setLevel` of a logger, a write to
`sys.modules`, the global warning filters. A place that has a reason is in
ALLOWED with the reason.

The scan reads the tracked Python files of beanie/ and notebook/ with `ast`.
"""

import ast
import pathlib
import subprocess

import pytest

from tests.support.process import REPOSITORY

ROOT = REPOSITORY

CALLS = {
    "os.umask",
    "os.chdir",
    "os.putenv",
    "os.environ.pop",
    "os.environ.setdefault",
    "os.environ.update",
    "logging.basicConfig",
    "logging.config.dictConfig",
    "logging.config.fileConfig",
    "signal.signal",
    "sys.path.insert",
    "sys.path.append",
    "sys.path.extend",
    "sys.path.remove",
    "sys.setrecursionlimit",
    "warnings.simplefilter",
    "warnings.filterwarnings",
}
ASSIGNED = {"sys.modules", "os.environ"}
SETLEVEL = ".setLevel"

# (path, call) -> why it is allowed
ALLOWED = {
    # processes that Beanie starts itself: they read and remove their secrets
    # from their own environment, nothing else shares it
    (
        "beanie/platform/admin/_notebook_runner.py",
        "os.environ.pop",
    ): "runner process",
    (
        "beanie/executors/_notebook_runner.py",
        "os.environ.pop",
    ): "runner process",
    # the entry point of the command line
    ("beanie/executors/cli.py", "sys.path.insert"): "entry point",
    ("beanie/executors/cli.py", "logging.basicConfig"): "entry point",
    ("beanie/executors/_embedding_worker.py", ".setLevel"): "entry point",
    # a read of the umask: there is no other way (the value is set back at once)
    (
        "beanie/executors/_common.py",
        "os.umask",
    ): "reads the umask, sets it back",
    # a migration file is a module of its own that must stay importable
    ("beanie/migrations/_runner.py", "sys.modules[...]="): "own unique name",
}


def tracked_python(root: pathlib.Path = ROOT):
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "beanie", "notebook"],
        check=True,
        capture_output=True,
    ).stdout.decode("utf8")
    for name in listing.split("\0"):
        path = root / name
        if name.endswith(".py") and path.is_file():
            yield name, path.read_text(encoding="utf8")


def effects(source: str) -> list[tuple[int, str]]:
    """The calls and writes of this source that change the whole process."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = ast.unparse(node.func)
            if name in CALLS:
                found.append((node.lineno, name))
            elif name.endswith(SETLEVEL):
                found.append((node.lineno, SETLEVEL))
        elif isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            for target in targets:
                if (
                    isinstance(target, ast.Subscript)
                    and ast.unparse(target.value) in ASSIGNED
                ):
                    found.append(
                        (node.lineno, ast.unparse(target.value) + "[...]=")
                    )
    return found


def test_the_library_changes_nothing_of_the_process_outside_its_entry_points():
    problems = []
    for name, source in tracked_python():
        for line, call in effects(source):
            if (name, call) not in ALLOWED:
                problems.append(f"{name}:{line} {call}")
    assert not problems, (
        "a call that changes the whole process (BEANI-1217): "
        + "; ".join(problems)
    )


def test_every_allowed_place_still_exists():
    seen = {
        (name, call)
        for name, source in tracked_python()
        for _, call in effects(source)
    }
    stale = sorted(set(ALLOWED) - seen)
    assert not stale, f"remove from ALLOWED, the call is gone: {stale}"


@pytest.mark.parametrize(
    "source, call",
    [
        ("import os\nold = os.umask(0o177)\n", "os.umask"),
        ("import logging\nlogging.basicConfig()\n", "logging.basicConfig"),
        ("import logging\nlogging.getLogger('x').setLevel(10)\n", ".setLevel"),
        ("import sys\nsys.modules['x'] = None\n", "sys.modules[...]="),
        ("import os\nos.environ['A'] = '1'\n", "os.environ[...]="),
        ("import sys\nsys.path.insert(0, '.')\n", "sys.path.insert"),
    ],
)
def test_the_scan_finds_a_call_that_changes_the_process(source, call):
    assert [name for _, name in effects(source)] == [call]


def test_the_scan_does_not_flag_a_read_or_a_local_logger():
    source = (
        "import os, logging\n"
        "home = os.environ.get('HOME')\n"
        "logger = logging.Logger('own')\n"
        "logger.addHandler(logging.StreamHandler())\n"
    )
    assert effects(source) == []
