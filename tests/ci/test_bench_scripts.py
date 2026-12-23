"""The benchmark and profile scripts (S8-008, S8-009, S8-018): they never
touch a database they did not create, leave none behind, and none of them
patches the code under test with `unittest.mock`.

Most checks read the scripts as syntax trees: a real run of a profile script
takes minutes (`profile_hot_paths.py` about 40 s even with 50 documents), so
the behavior tests below run only the two fast ones (`bench_gate.py run`,
`bench_large_documents.py`).

Coverage of the heavy scripts (`bench_raw_decode.py`, `bench_validation.py`,
`profile_*.py`) is by these static checks and the two behavior tests only
(PM decision, BT-298): a real run takes minutes and needs a server.

Out of scope (S8-018, second half): the private imports of the scripts
(`beanie._odm...` in `bench_gate.py` lines 177-179 and 204-205). No test
here notices a refactor of those modules; that is a separate row.
"""

import ast
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pymongo
import pytest

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY

SCRIPTS = sorted((REPOSITORY / "scripts").glob("*.py"))
BENCH_SCRIPTS = [
    path for path in SCRIPTS if path.name.startswith(("bench_", "profile_"))
]

# The fixed names that the scripts used to use on the server of
# BEANIE_BENCH_DSN (S8-008): a script that names one again is a defect.
OLD_NAMES = {
    "bench_gate.py": "beanie_" + "bench_gate",
    "bench_large_documents.py": "beanie_" + "bench",
    "profile_hot_paths.py": "beanie_" + "profile",
    "profile_gaps.py": "beanie_" + "gaps",
    "bench_raw_decode.py": "beanie_" + "raw_bench",
    "profile_read_stack.py": "beanie_" + "stack",
    "profile_write_stack.py": "beanie_" + "write_stack",
    "bench_validation.py": "beanie_" + "bench_validation",
    "bench_sync_common.py": "beanie_" + "bench_sync",
    "bench_encoder.py": "beanie_" + "encoder_bench",
}
FIXED_NAMES = frozenset(OLD_NAMES.values())

# Calls that destroy data on the server.
DROP_CALLS = frozenset({"drop_database", "drop_collection", "delete_all"})
# Words that show a name is generated (uuid4, token_hex, a `unique_...`
# helper).
GENERATED_WORDS = ("uuid", "token_hex", "unique", "bench_sync_common")


def _trees(paths: list[Path]) -> Iterator[tuple[Path, ast.Module]]:
    for path in paths:
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def _is_drop_command(arg: ast.expr) -> bool:
    """`"dropDatabase"` or `{"dropDatabase": 1}` as the command."""
    if isinstance(arg, ast.Constant):
        return arg.value == "dropDatabase"
    return isinstance(arg, ast.Dict) and any(
        isinstance(key, ast.Constant) and key.value == "dropDatabase"
        for key in arg.keys
    )


def _destructive(tree: ast.Module) -> list[ast.Call]:
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr
            if isinstance(node.func, ast.Attribute)
            else getattr(node.func, "id", "")
        )
        drops_database = name == "command" and (
            any(kw.arg == "dropDatabase" for kw in node.keywords)
            or any(_is_drop_command(arg) for arg in node.args)
        )
        if name in DROP_CALLS or drops_database:
            found.append(node)
    return found


def _module_strings(tree: ast.Module) -> set[str]:
    """Names bound to a string literal at module level (`DB = "..."`)."""
    return {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def test_no_destructive_call_names_its_target_with_a_literal() -> None:
    found = []
    for path, tree in _trees(BENCH_SCRIPTS):
        fixed = _module_strings(tree)
        for call in _destructive(tree):
            for arg in call.args:
                if isinstance(arg, ast.Constant) and isinstance(
                    arg.value, str
                ):
                    found.append(f"{path.name}:{call.lineno}")
                if isinstance(arg, ast.Name) and arg.id in fixed:
                    found.append(f"{path.name}:{call.lineno}")
    assert found == []


def _is_client(node: ast.expr) -> bool:
    name = (
        node.id
        if isinstance(node, ast.Name)
        else node.attr
        if isinstance(node, ast.Attribute)
        else ""
    )
    return "client" in name


def test_no_script_connects_to_a_database_named_by_a_literal() -> None:
    """`client["beanie_x"]`, or `client[DB]` with a module constant
    `DB = "bench_x"`: the name of a database is never fixed."""
    prefixes = ("beanie_", "bench_", "profile_")
    found = []
    for path, tree in _trees(BENCH_SCRIPTS):
        fixed = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and node.value.value.startswith(prefixes)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Subscript) and _is_client(node.value)
            ):
                continue
            key = node.slice
            literal = (
                isinstance(key, ast.Constant)
                and isinstance(key.value, str)
                and key.value.startswith(prefixes)
            )
            named = isinstance(key, ast.Name) and key.id in fixed
            if literal or named:
                found.append(f"{path.name}:{node.lineno}")
    found += [
        f"{path.name}: DB = {node.value.value!r}"
        for path, tree in _trees(BENCH_SCRIPTS)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id in {"DB", "DATABASE"}
            for t in node.targets
        )
        and isinstance(node.value, ast.Constant)
    ]
    assert found == []


def test_no_script_uses_one_of_the_old_fixed_database_names() -> None:
    found = [
        f"{path.name}:{node.lineno}: {node.value}"
        for path, tree in _trees(BENCH_SCRIPTS)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and node.value in FIXED_NAMES
    ]
    assert found == []


def test_a_script_that_destroys_data_generates_its_database_name() -> None:
    """The name comes from a generator (uuid, a unique-name helper), never
    from the script text alone; a name given by the user may override it."""
    plain = []
    for path, tree in _trees(BENCH_SCRIPTS):
        if not _destructive(tree):
            continue
        words = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        } | {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
        }
        imports = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for alias in node.names
        } | {
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }
        if not any(
            marker in word.lower()
            for word in words | imports
            for marker in GENERATED_WORDS
        ):
            plain.append(path.name)
    assert plain == []


def test_every_drop_of_a_database_runs_in_a_finally_block() -> None:
    """A run that fails half way still removes its database: S8-008 found
    `bench_large_documents.py` dropping at its start and not in a `finally`.
    Drops of a whole database (not of a collection) must be in a finally."""
    outside = []
    for path, tree in _trees(BENCH_SCRIPTS):
        inside = {
            id(node)
            for statement in ast.walk(tree)
            if isinstance(statement, ast.Try)
            for part in statement.finalbody
            for node in ast.walk(part)
        }
        helper = {
            id(node)
            for function in ast.walk(tree)
            if path.name == "bench_sync_common.py"
            and isinstance(function, ast.FunctionDef)
            and function.name == "drop_database"
            for node in ast.walk(function)
        }
        for call in _destructive(tree):
            if id(call) in helper:
                continue  # the helper itself; its callers are checked
            is_database = (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "drop_database"
            ) or (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "command"
            )
            if is_database and id(call) not in inside:
                outside.append(f"{path.name}:{call.lineno}")
    assert outside == []


def test_no_script_imports_unittest_mock() -> None:
    found = []
    for path, tree in _trees(SCRIPTS):
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "") in {
                "unittest.mock",
                "mock",
            }:
                found.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and node.module == "unittest":
                if any(alias.name == "mock" for alias in node.names):
                    found.append(f"{path.name}:{node.lineno}")
            if isinstance(node, ast.Import) and any(
                alias.name in {"unittest.mock", "mock"} for alias in node.names
            ):
                found.append(f"{path.name}:{node.lineno}")
    assert found == []


def _run_beside_a_database_of_the_old_name(
    script: str, old_name: str, *args: str
) -> bool:
    """Run a script on the test server while a database with the name that
    it used to own holds one document; True when the document is still
    there. A database of that name that exists before the run fails the
    test loudly. The database made here is removed at the end."""
    client: pymongo.MongoClient[dict[str, Any]] = pymongo.MongoClient(
        server_dsn()
    )
    with client:
        if old_name in client.list_database_names():
            pytest.fail(
                f"the database {old_name!r} already exists on the test "
                "server and was not made by this test. Hint: it is a "
                "leftover or somebody else's data; look at it and drop it "
                "by hand, the test never writes into or drops it."
            )
        client[old_name]["sentinel"].insert_one({"keep": True})
        try:
            done = subprocess.run(
                [sys.executable, str(REPOSITORY / "scripts" / script), *args],
                cwd=REPOSITORY,
                env={
                    **os.environ,
                    "BEANIE_BENCH_DSN": server_dsn(),
                    "BEANIE_BENCH_DOCS": "50",
                },
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            assert done.returncode == 0, done.stderr
            return client[old_name]["sentinel"].count_documents({}) == 1
        finally:
            client.drop_database(old_name)


def test_bench_gate_leaves_a_database_of_its_old_name_alone() -> None:
    assert _run_beside_a_database_of_the_old_name(
        "bench_gate.py", OLD_NAMES["bench_gate.py"], "run"
    )


def test_bench_large_documents_leaves_a_database_of_its_old_name_alone() -> (
    None
):
    assert _run_beside_a_database_of_the_old_name(
        "bench_large_documents.py",
        OLD_NAMES["bench_large_documents.py"],
        "100",
    )


def test_bench_encoder_runs_and_leaves_no_database_behind() -> None:
    client: pymongo.MongoClient[dict[str, Any]] = pymongo.MongoClient(
        server_dsn()
    )
    with client:
        before = set(client.list_database_names())
        done = subprocess.run(
            [
                sys.executable,
                str(REPOSITORY / "scripts" / "bench_encoder.py"),
                "--quick",
            ],
            cwd=REPOSITORY,
            env={**os.environ, "BEANIE_BENCH_DSN": server_dsn()},
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        left = {
            name
            for name in set(client.list_database_names()) - before
            if name.startswith("bench_encoder_")
        }
        for name in left:
            client.drop_database(name)
    assert done.returncode == 0, done.stderr
    assert "save path" in done.stdout
    assert left == set()
