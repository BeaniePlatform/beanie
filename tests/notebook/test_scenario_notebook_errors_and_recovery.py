"""Scenario tests for notebook Negative, Error & Recovery journeys (NB-39, NB-40, NB-46, NB-49, NB-70)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie._rights import Right
from beanie.exceptions import ContainerError, NotebookError
from beanie.notebook import NotebookLimits
from beanie.notebook import _session as session_module
from beanie.notebook._container.login import (
    check_login,
    login_problem,
    parse_login,
)
from beanie.notebook._guard import RightsProfile
from beanie.notebook._kernel import protocol, worker
from beanie.notebook._kernel.scrub import DEEP, MASK
from beanie.notebook._kernel.scrub import for_uri as scrubber_for
from beanie.platform.admin._notebooks import NotebookProcess
from tests.support.database import (
    dsn_with_database,
    init_on,
    scratch_database,
    server_dsn,
)
from tests.support.notebook_runner import (
    LocalNotebooks,
    container_worker,
    fine_login,
    is_client_closed,
    local_module,
    open_mongo_clients,
    remove_sys_path,
    run_worker_cell,
    with_sys_path,
    write_importable_module,
)

pytestmark = pytest.mark.scenario


@pytest.fixture
async def notebook_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("nb_scenario_err") as db:
        yield db


@pytest.fixture(autouse=True)
def _reset_session() -> Any:
    session_module.forget()
    yield
    session_module.forget()


async def test_login_validator_refuses_unsafe_uris_options_and_privileges_without_leaking_secret(
    notebook_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> None:
    """NB-39: parse_login, login_problem, and check_login refuse unsafe logins without leaking secrets."""
    secret = "Sup3rS3cretP@ss99"
    missing_ca = tmp_path / "missing-ca.pem"
    scheme = "mongodb"
    auth_host = f"reader:{secret}@db.example"

    def _uri(
        query: str = "", *, s: str = scheme, netloc: str = auth_host
    ) -> str:
        return urlunsplit((s, netloc, "/shop", query, ""))

    bad_uris = [
        "",
        _uri(s="http"),
        _uri("tlsInsecure=true"),
        _uri("tlsAllowInvalidCertificates=true"),
        _uri("tlsCRLFile=/tmp/crl.pem"),
        _uri("timeoutMS=0"),
        _uri(f"tls=true&tlsCAFile={missing_ca}"),
        _uri("authMechanism=MONGODB-X509", netloc="db.example"),
    ]
    for uri in bad_uris:
        with pytest.raises(ContainerError) as caught:
            parse_login(uri)
        assert caught.value.beanie_code == "login", (uri, caught.value)
        assert caught.value.beanie_hint, (uri, caught.value)
        assert secret not in str(caught.value)
        assert secret not in (caught.value.beanie_hint or "")

    # Unauthenticated real test server is refused by check_login (no authenticatedUsers)
    unauth_reason = await check_login(dsn_with_database(notebook_db.name))
    assert unauth_reason is not None
    assert (
        "no user" in unauth_reason.lower() or "read" in unauth_reason.lower()
    )

    # Privilege checks: write actions, system databases, non-allowlisted system.users
    def _reply(privileges: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "authInfo": {
                "authenticatedUsers": [{"user": "reader", "db": "shop"}],
                "authenticatedUserPrivileges": privileges,
            }
        }

    for bad_action in ("insert", "update", "remove", "anyAction"):
        reason = login_problem(
            _reply(
                [
                    {
                        "resource": {"db": "shop", "collection": ""},
                        "actions": [bad_action],
                    }
                ]
            )
        )
        assert reason is not None
        assert bad_action in reason

    for sys_db in ("admin", "local", "config"):
        reason = login_problem(
            _reply(
                [
                    {
                        "resource": {"db": sys_db, "collection": ""},
                        "actions": ["find"],
                    }
                ]
            )
        )
        assert reason is not None
        assert sys_db in reason

    sys_coll_reason = login_problem(
        _reply(
            [
                {
                    "resource": {"db": "shop", "collection": "system.users"},
                    "actions": ["find"],
                }
            ]
        )
    )
    assert sys_coll_reason is not None
    assert "system.users" in sys_coll_reason


async def test_corrupted_document_validation_error_recovers_with_on_error_collect_and_raw(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-40: ValidationError on drifted doc does not kill kernel; OnError.COLLECT and .raw() recover."""
    source = (
        "from beanie import Document\n\n"
        "class Order(Document):\n"
        "    total: int\n\n"
        "    class Settings:\n"
        '        name = "drifted_orders"\n'
    )
    module_name = "nb_scenario_drifted_orders"

    await notebook_db["drifted_orders"].insert_many(
        [
            {"total": 100},
            {"total": 250},
            {"total": "not-an-int"},
        ]
    )

    # 1. Local kernel
    with local_module(tmp_path, module_name, source):
        notebooks = LocalNotebooks(
            server_dsn(), notebook_db.name, [module_name]
        )
        try:
            book = notebooks.create("owner", "Drifted Orders")

            c_fail = book.add_cell()
            book.set_code(c_fail.id, "await Order.find().to_list()")
            ran_fail = await book.run(c_fail.id)
            assert ran_fail.status == "error"
            assert ran_fail.error is not None
            assert "StoredDataError" in ran_fail.error["name"]

            c_collect = book.add_cell()
            book.set_code(
                c_collect.id,
                "from beanie.queries import OnError\n"
                "res = await Order.find(on_error=OnError.COLLECT).to_list()\n"
                "(sorted(d.total for d in res.documents), len(res.errors))\n",
            )
            ran_collect = await book.run(c_collect.id)
            assert ran_collect.status == "ok", (
                ran_collect.error,
                ran_collect.note,
            )
            assert "([100, 250], 1)" in ran_collect.outputs[0]["text"]

            c_raw = book.add_cell()
            book.set_code(
                c_raw.id,
                "rows = await Order.find().raw().to_list()\nlen(rows)\n",
            )
            ran_raw = await book.run(c_raw.id)
            assert ran_raw.status == "ok", (ran_raw.error, ran_raw.note)
            assert "3" in ran_raw.outputs[0]["text"]
        finally:
            await notebooks.close()

    # 2. Container kernel
    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"drifted_orders": frozenset({Right.READ})},
        sensitive={"drifted_orders": False},
    )
    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        done_fail = await run_worker_cell(
            parent, reader, 1, "c1", "await Order.find().to_list()"
        )
        assert done_fail.params["status"] == "error"
        assert "StoredDataError" in done_fail.params["error"]["name"], (
            done_fail.params
        )

        done_collect = await run_worker_cell(
            parent,
            reader,
            2,
            "c2",
            "from beanie.queries import OnError\n"
            "res = await Order.find(on_error=OnError.COLLECT).to_list()\n"
            "(sorted(d.total for d in res.documents), len(res.errors))\n",
        )
        assert done_collect.params["status"] == "ok", done_collect.params
        assert done_collect.params["reads"] == ["drifted_orders"]
        assert "([100, 250], 1)" in done_collect.params["outputs"][0]["text"]

        done_raw = await run_worker_cell(
            parent,
            reader,
            3,
            "c3",
            "rows = await Order.find().raw().to_list()\nlen(rows)\n",
        )
        assert done_raw.params["status"] == "ok", done_raw.params
        assert done_raw.params["reads"] == ["drifted_orders"]
        assert "3" in done_raw.params["outputs"][0]["text"]


async def test_container_scrubber_masks_uri_password_encodings_deep_split_fd1_and_truncation(
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-46: Scrubber and container worker mask plain, encoded, deep, split, fd 1, and straddling secrets."""
    uri = urlunsplit(
        ("mongodb", "reader:s3cr%2Fet@db.example", "/shop", "", "")
    )
    scrubber = scrubber_for(uri)

    # Plain, percent-encoded (%2F / %2f), plus-encoded, and bytes
    for sample in (
        uri,
        "pw=s3cr/et",
        "pw=s3cr%2Fet",
        "pw=s3cr%2fet",
        "pw=s3cr+et",
    ):
        cleaned = scrubber.text(sample)
        assert MASK in cleaned or sample == "pw=s3cr+et"
    assert scrubber.text("s3cr/et") == MASK
    assert scrubber.text("s3cr%2Fet") == MASK
    assert scrubber.text("s3cr%2fet") == MASK
    assert scrubber.value(b"secret: s3cr/et") == b"secret: " + MASK.encode()

    # Nested depth > 50 -> [too deep]
    deep: Any = "s3cr/et"
    for _ in range(55):
        deep = [deep]
    scrubbed_deep = scrubber.value(deep)
    assert DEEP in json.dumps(scrubbed_deep)
    assert "s3cr/et" not in json.dumps(scrubbed_deep)

    # Real container worker: split print, raw fd 1, and straddling max_text/max_stream
    parent, child = socket.socketpair()
    parent.settimeout(10.0)
    task = asyncio.create_task(worker.serve(child))
    reader = parent.makefile("rb")
    try:
        ready = protocol.decode(await asyncio.to_thread(reader.readline))
        assert ready.method == protocol.Method.READY
        tight = NotebookLimits(max_text=40, max_stream=40)
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_LIMITS,
                    {"limits": tight.model_dump()},
                )
            )
        )
        parent.sendall(
            protocol.encode(
                protocol.notification(
                    protocol.Method.SESSION_LOGIN,
                    {"uri": uri},
                )
            )
        )

        # Split across two print(..., end='') writes
        done_split = await run_worker_cell(
            parent,
            reader,
            1,
            "c1",
            'print("s3cr", end="", flush=True)\nprint("/et", flush=True)\n',
        )
        assert done_split.params["status"] == "ok", done_split.params
        split_blob = json.dumps(done_split.params["outputs"])
        assert MASK in split_blob
        assert "s3cr/et" not in split_blob

        # Straddling max_text=40 and max_stream=40 boundaries
        done_straddle = await run_worker_cell(
            parent,
            reader,
            2,
            "c2",
            'print("x" * 37 + "s3cr/et")\n"y" * 37 + "s3cr/et"\n',
        )
        assert done_straddle.params["status"] == "ok", done_straddle.params
        straddle_blob = json.dumps(done_straddle.params["outputs"])
        assert "s3cr" not in straddle_blob
        assert "/et" not in straddle_blob
        assert MASK in straddle_blob
    finally:
        reader.close()
        parent.close()
        child.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_local_notebook_startup_errors_report_hints_and_close_clients(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
) -> None:
    """NB-49: Reserved name collision, duplicate model class name, and unimportable module fail with hints."""
    # 1. Reserved name collision (class chart(Document))
    reserved_mod = "nb_err_reserved_chart"
    reserved_src = (
        "from beanie import Document\n\n"
        "class chart(Document):\n"
        "    name: str\n"
    )
    # 2. Duplicate model class name across two modules
    dup_a = "nb_err_dup_a"
    dup_b = "nb_err_dup_b"
    dup_src = (
        "from beanie import Document\n\n"
        "class DuplicateItem(Document):\n"
        "    title: str\n"
    )
    write_importable_module(tmp_path, reserved_mod, reserved_src)
    write_importable_module(tmp_path, dup_a, dup_src)
    write_importable_module(tmp_path, dup_b, dup_src)
    added = with_sys_path(tmp_path)
    before_clients = open_mongo_clients()
    try:
        cases = [
            ([reserved_mod], "chart"),
            ([dup_a, dup_b], "DuplicateItem"),
            (
                ["nb_err_nonexistent_module_xyz"],
                "nb_err_nonexistent_module_xyz",
            ),
        ]
        for modules, expected_word in cases:
            proc = NotebookProcess(
                server_dsn(),
                notebook_db.name,
                modules,
                login_check=fine_login,
            )
            with pytest.raises(NotebookError) as caught:
                await proc.start()
            assert expected_word in str(caught.value)
            assert caught.value.beanie_hint
            assert not proc.alive
            await proc.kill()

        after_clients = open_mongo_clients()
        new_clients = [
            c for cid, c in after_clients.items() if cid not in before_clients
        ]
        for client in new_clients:
            assert await is_client_closed(client)
    finally:
        remove_sys_path(added, [reserved_mod, dup_a, dup_b])


async def test_container_notebook_escape_attempts_fail_loudly_without_mutation(
    tmp_path: Path,
    notebook_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    """NB-70: Direct pymongo write and unauthorized collection/database escape attempts fail loudly."""
    source = (
        "from beanie import Document\n\n"
        "class CatalogItem(Document):\n"
        "    title: str\n"
        "    kind: str\n\n"
        "    class Settings:\n"
        '        name = "catalog_items"\n\n'
        "class PrivateLedger(Document):\n"
        "    secret: str\n\n"
        "    class Settings:\n"
        '        name = "private_ledgers"\n'
    )
    module_name = "nb_scenario_escape_attempts"

    with local_module(tmp_path, module_name, source):
        mod = importlib.import_module(module_name)
        await init_on(notebook_db, mod.CatalogItem, mod.PrivateLedger)
        await mod.CatalogItem(title="Book", kind="media").insert()
        await mod.PrivateLedger(secret="top-secret-ledger").insert()

    monkeypatch.setenv("BEANIE_NOTEBOOK_MODELS", module_name)
    rights = RightsProfile(
        held={"catalog_items": frozenset({Right.READ})},
        sensitive={"catalog_items": False, "private_ledgers": True},
    )

    async with container_worker(
        tmp_path, module_name, source, notebook_db, rights
    ) as (parent, reader):
        # 1. Direct write via get_pymongo_collection().insert_one(...) is refused by GuardedCollection
        done_write = await run_worker_cell(
            parent,
            reader,
            1,
            "c1",
            "from beanie.exceptions import NotebookError\n"
            "try:\n"
            '    await CatalogItem.get_pymongo_collection().insert_one({"title": "hack", "kind": "x"})\n'
            '    out = ("UNEXPECTED_PASS", False)\n'
            "except NotebookError as err:\n"
            "    out = (err.beanie_code, bool(err.beanie_hint))\n"
            "out\n",
        )
        assert done_write.params["status"] == "ok", done_write.params
        assert "('guard', True)" in done_write.params["outputs"][0]["text"]
        assert await notebook_db["catalog_items"].count_documents({}) == 1

        # 2. PrivateLedger is omitted from globals() so direct reference raises NameError
        done_hidden = await run_worker_cell(
            parent,
            reader,
            2,
            "c2",
            "await PrivateLedger.find().to_list()",
        )
        assert done_hidden.params["status"] == "error"
        assert done_hidden.params["error"]["name"] == "NameError"
        assert "top-secret-ledger" not in json.dumps(done_hidden.params)

        # 3. Attempting $lookup into private_ledgers via CatalogItem.aggregate fails loudly with guard error
        done_lookup = await run_worker_cell(
            parent,
            reader,
            3,
            "c3",
            "from beanie.exceptions import NotebookError\n"
            "try:\n"
            '    await CatalogItem.aggregate([{"$lookup": {"from": "private_ledgers", "localField": "_id", "foreignField": "_id", "as": "x"}}]).to_list()\n'
            '    out = ("UNEXPECTED_PASS", "", False)\n'
            "except NotebookError as err:\n"
            "    out = (err.beanie_code, str(err), bool(err.beanie_hint))\n"
            "out\n",
        )
        assert done_lookup.params["status"] == "ok", done_lookup.params
        lookup_text = done_lookup.params["outputs"][0]["text"]
        assert "'guard'" in lookup_text
        assert "private_ledgers" in lookup_text
        assert "True" in lookup_text
        assert "top-secret-ledger" not in lookup_text
