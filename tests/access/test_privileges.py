"""Reading database user privileges (`parse_privileges` and `probe`) against
MongoDB, including failpoint-simulated server failures."""

from __future__ import annotations

from typing import Any

import pytest
from pymongo import AsyncMongoClient

from beanie._modes import Mode
from beanie._rights import Right
from beanie.exceptions import AccessError
from beanie.platform.access._policy import Policy
from beanie._odm.privileges import (
    Privileges,
    parse_privileges,
    probe,
)
from tests.support.database import (
    scratch_database,
    server_dsn,
    unique_database_name,
)
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature

READ = Mode.READ_ONLY.rights
WRITE = frozenset({Right.CREATE, Right.EDIT})


def _status(
    *privileges: tuple[dict[str, Any], list[str]],
    users: tuple[str, ...] = ("u",),
) -> dict[str, Any]:
    return {
        "authInfo": {
            "authenticatedUsers": [
                {"user": name, "db": "admin"} for name in users
            ],
            "authenticatedUserPrivileges": [
                {"resource": resource, "actions": list(actions)}
                for resource, actions in privileges
            ],
        },
        "ok": 1,
    }


def test_no_authentication_or_odd_reply_means_unknown_limits() -> None:
    privileges = parse_privileges(_status(users=()))
    assert not privileges.restricted
    assert privileges.granted("app", ["a"]) is None
    assert parse_privileges({}).granted("app", ["a"]) is None
    assert parse_privileges({"authInfo": None}).granted("app", ["a"]) is None


def test_read_only_user() -> None:
    privileges = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find", "listIndexes"]))
    )
    assert privileges.restricted
    granted = privileges.granted("app", ["a", "b"])
    assert granted == {"a": READ, "b": READ, "*": READ}


def test_read_write_and_remove() -> None:
    rw = parse_privileges(
        _status(
            ({"db": "app", "collection": ""}, ["find", "insert", "update"])
        )
    ).granted("app", ["a"])
    assert rw is not None
    assert rw["a"] == READ | WRITE
    assert Right.DELETE not in rw["a"]

    rem = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find", "remove"]))
    ).granted("app", ["a"])
    assert rem is not None
    assert Right.DELETE in rem["a"]

    full = parse_privileges(
        _status(
            (
                {"db": "app", "collection": ""},
                ["find", "insert", "update", "remove"],
            )
        )
    ).granted("app", ["a"])
    assert full is not None
    assert full["a"] == READ | WRITE | {Right.DELETE}


def test_collection_database_and_cluster_resource_scopes() -> None:
    combined = parse_privileges(
        _status(
            ({"db": "app", "collection": ""}, ["find"]),
            ({"db": "app", "collection": "notes"}, ["insert", "update"]),
        )
    ).granted("app", ["notes", "other"])
    assert combined is not None
    assert combined["notes"] == READ | WRITE
    assert combined["other"] == READ

    single = parse_privileges(
        _status(({"db": "app", "collection": "notes"}, ["find"]))
    ).granted("app", ["notes", "secret"])
    assert single is not None
    assert single["notes"] == READ
    assert single["secret"] == frozenset()
    assert single["*"] == frozenset()

    other_db = parse_privileges(
        _status(({"db": "elsewhere", "collection": ""}, ["find", "insert"]))
    ).granted("app", ["a"])
    assert other_db is not None
    assert other_db["a"] == frozenset()

    cluster_wide = parse_privileges(
        _status(({"db": "", "collection": ""}, ["find", "insert"]))
    ).granted("app", ["a"])
    assert cluster_wide is not None
    assert cluster_wide["a"] == READ | {Right.CREATE}

    any_db_one_coll = parse_privileges(
        _status(({"db": "", "collection": "logs"}, ["find"]))
    ).granted("app", ["logs", "a"])
    assert any_db_one_coll is not None
    assert any_db_one_coll["logs"] == READ
    assert any_db_one_coll["a"] == frozenset()

    non_coll = parse_privileges(
        _status(({"cluster": True}, ["listDatabases"]))
    ).granted("app", ["a"])
    assert non_coll is not None
    assert non_coll["a"] == frozenset()

    insert_only = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["insert"]))
    ).granted("app", ["a"])
    assert insert_only is not None
    assert insert_only["a"] == {Right.CREATE}


def test_parsed_privileges_plug_into_policy() -> None:
    granted = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find"]))
    ).granted("app", ["a"])
    policy = Policy(mode=Mode.FULL)
    assert policy.rights_of("a", granted) == READ


async def test_probe_against_a_real_server() -> None:
    async with scratch_database("acc_priv") as db:
        privileges = await probe(db)
        assert isinstance(privileges, Privileges)
        assert privileges.failed is False
        if not privileges.restricted:
            assert privileges.granted(db.name, ["a"]) is None


async def test_failed_probe_marks_failed_and_strict_probe_raises_with_hint() -> (
    None
):
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    db = client[unique_database_name("acc_priv_fail")]
    try:
        async with failpoint(
            client,
            data={"failCommands": ["connectionStatus"], "errorCode": 2},
        ):
            privileges = await probe(db)
            assert privileges.failed is True
            assert privileges.restricted is False
            assert privileges.granted(db.name, ["a"]) is None

            with pytest.raises(AccessError, match="privileges") as caught:
                await probe(db, strict=True)
            assert caught.value.beanie_hint is not None
            assert "connectionStatus" in caught.value.beanie_hint
    finally:
        await client.close()


def test_a_soft_delete_collection_is_deleted_with_update_not_remove() -> None:
    soft = frozenset({"notes"})

    def held(*actions: str, collection: str) -> frozenset[Right]:
        granted = parse_privileges(
            _status(({"db": "app", "collection": ""}, ["find", *actions]))
        ).granted("app", [collection], soft_delete=soft)
        assert granted is not None
        return granted[collection]

    assert Right.DELETE in held("update", collection="notes")
    assert Right.DELETE not in held("remove", collection="notes")
    # the fallback for collections not listed is not a soft delete one
    fallback = parse_privileges(
        _status(({"db": "app", "collection": ""}, ["find", "remove"]))
    ).granted("app", ["notes"], soft_delete=soft)
    assert fallback is not None
    assert Right.DELETE in fallback["*"]
    # a collection without soft delete keeps the real delete
    assert Right.DELETE in held("remove", collection="plain")
    assert Right.DELETE not in held("update", collection="plain")


async def test_a_failed_probe_without_strictness_warns_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(
        server_dsn(), appName=unique_app_name()
    )
    db = client[unique_database_name("acc_priv_warn")]
    try:
        async with failpoint(
            client,
            data={"failCommands": ["connectionStatus"], "errorCode": 2},
        ):
            with caplog.at_level("WARNING", logger="beanie.platform.access"):
                privileges = await probe(db)
    finally:
        await client.close()
    assert privileges.failed is True
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "privileges" in warnings[0].getMessage()
