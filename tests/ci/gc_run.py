"""Run a small pytest session that uses the REAL tests/conftest.py, in a child
process, and tell how often the garbage collector made a full pass in it
(BEANI-2001). The conftest is copied into a folder of its own, so the session
sees the same fixtures that every test of the suite sees."""

import json
import os
from pathlib import Path

from tests.support.process import REPOSITORY, run_pytest
from tests.support.servers import LOCALHOST, closed_port

CONFTEST = REPOSITORY / "tests" / "conftest.py"

# Counts the full passes (generation 2) of the collector in the session and
# writes the number at the end.
COUNTER = """
import gc
import json
import os

import pytest

_passes = {"full": 0, "frozen_at_start": 0, "frozen_at_end": 0}


def _count(phase, info):
    if phase == "stop" and info["generation"] == 2:
        _passes["full"] += 1


gc.callbacks.append(_count)


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session):
    # after the conftest froze what the collection made
    _passes["frozen_at_start"] = gc.get_freeze_count()


def pytest_sessionfinish(session):
    _passes["frozen_at_end"] = gc.get_freeze_count()
    with open(os.environ["FULL_PASSES_FILE"], "w") as out:
        json.dump(_passes, out)
"""

# A client that is opened and held by a reference cycle is freed only by a
# collector pass (no server is needed: opening starts the monitors only).
LEAKING_MODULE = """
import gc
import os

from pymongo import AsyncMongoClient


def test_clean_before():
    pass


async def test_leaks_a_client_in_a_cycle():
    client = AsyncMongoClient(
        host=os.environ["LEAK_HOST"], port=int(os.environ["LEAK_PORT"])
    )
    await client.aconnect()
    holder = {}
    holder["me"] = holder
    holder["client"] = client
    # Promote the live cycle out of gen-0/1 so automatic gen-0 GC (e.g. Python
    # 3.12's 700-object threshold) does not free it before a full gc.collect().
    gc.collect(1)


def test_clean_after():
    pass


def test_clean_last():
    pass
"""

PYTEST_INI = """[pytest]
filterwarnings = error
asyncio_mode = auto
asyncio_default_fixture_loop_scope = session
asyncio_default_test_loop_scope = session
"""


def run_session(
    folder: Path, modules: dict[str, str], *options: str
) -> tuple[str, int, dict]:
    """Write the modules, run them, return (output, exit code, what the
    counter wrote: "full" passes, "frozen_at_start", "frozen_at_end")."""
    folder.mkdir()
    (folder / "conftest.py").write_text(CONFTEST.read_text(encoding="utf-8"))
    (folder / "pytest.ini").write_text(PYTEST_INI)
    (folder / "count_full_passes.py").write_text(COUNTER)
    for name, source in modules.items():
        (folder / name).write_text(source)
    counts = folder / "passes.json"
    done = run_pytest(
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "count_full_passes",
        *options,
        cwd=folder,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": f"{folder}{os.pathsep}{REPOSITORY}",
            "FULL_PASSES_FILE": str(counts),
            "LEAK_HOST": LOCALHOST,
            "LEAK_PORT": str(closed_port()),
        },
        timeout=120,
    )
    # a session that did not start (a wrong option) writes nothing
    seen = json.loads(counts.read_text()) if counts.exists() else {}
    return done.stdout + done.stderr, done.returncode, seen
