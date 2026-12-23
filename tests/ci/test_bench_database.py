"""The one helper that names the database of a benchmark or profile script
(scripts/bench_database.py, S8-008)."""

import os

import pymongo

from tests.support.database import server_dsn, unique_database_name
from tests.support.process import REPOSITORY, run_python_json
from tests.support.process_state import loaded_script

SCRIPT = REPOSITORY / "scripts" / "bench_database.py"


def test_a_name_has_the_prefix_and_is_new_on_every_call():
    with loaded_script("bench_database", SCRIPT) as helper:
        first = helper.unique_database_name("bench_x")
        second = helper.unique_database_name("bench_x")
    assert first.startswith("bench_x_")
    assert len(first) == len("bench_x_") + 8
    assert first != second
    assert first.removeprefix("bench_x_").isalnum()


COMMON = """
import json, sys
sys.path.insert(0, "scripts")
import bench_sync_common as common
import pymongo

with pymongo.MongoClient(common.DSN) as client:
    client[common.DB]["probe"].insert_one({"n": 1})
    common.drop_database()
    print(json.dumps({"db": common.DB, "left": common.DB in client.list_database_names()}))
"""


def _run_common(**env: str) -> dict:
    found = run_python_json(
        COMMON,
        cwd=REPOSITORY,
        env={**os.environ, "BEANIE_BENCH_DSN": server_dsn(), **env},
        isolated=False,
    )
    assert isinstance(found, dict)
    return found


def test_bench_sync_drops_the_database_it_named_itself():
    found = _run_common(BEANIE_BENCH_DATABASE="")
    assert found["db"].startswith("bench_sync_")
    assert found["left"] is False


def test_bench_sync_never_drops_a_database_the_user_named():
    name = unique_database_name("bench")
    try:
        found = _run_common(BEANIE_BENCH_DATABASE=name)
        assert found["db"] == name
        assert found["left"] is True
    finally:
        with pymongo.MongoClient(server_dsn()) as client:
            client.drop_database(name)
