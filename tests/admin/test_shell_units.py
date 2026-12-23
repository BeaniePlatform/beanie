"""Unit tests for admin shell formatting, URI display, caching, saved nav, and ID lookup."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from urllib.parse import urlunsplit

import pytest
from bson import ObjectId
from pymongo import AsyncMongoClient, MongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import PyMongoError

from beanie import Document
from beanie._modes import Mode
from beanie._rights_patterns import Name
from beanie.exceptions import ExternalError
from beanie.platform.access._journal import journal_collection
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.admin._shell import (
    ShellCache,
    find_by_id,
    format_count,
    hostport,
    saved_nav,
)
from beanie.platform.explore._store import QueryStore
from tests.support.database import init_on, server_dsn, unique_database_name

pytestmark = pytest.mark.unit


class Order(Document):
    n: int = 0

    class Settings:
        name = "orders"


class Customer(Document):
    n: int = 0

    class Settings:
        name = "customers"


class Alpha(Document):
    n: int = 0

    class Settings:
        name = "alpha"


class Beta(Document):
    n: int = 0

    class Settings:
        name = "beta"


class Gamma(Document):
    n: int = 0

    class Settings:
        name = "gamma"


class Empty(Document):
    x: int = 0

    class Settings:
        name = "empty_col"


class Target(Document):
    name: str = ""

    class Settings:
        name = "target_col"


class Denied(Document):
    name: str = ""

    class Settings:
        name = "denied_col"


@pytest.mark.parametrize(
    "count, text",
    [
        (0, "0"),
        (180, "180"),
        (3204, "3204"),
        (9999, "9999"),
        (10_000, "10k"),
        (84_100, "84.1k"),
        (99_940, "99.9k"),
        (99_960, "100k"),
        (412_000, "412k"),
        (999_400, "999k"),
        (999_500, "1M"),
        (999_999, "1M"),
        (1_000_000, "1M"),
        (1_248_331, "1.2M"),
        (9_600_000, "9.6M"),
        (99_900_000, "99.9M"),
        (100_000_000, "100M"),
        (125_000_000, "125M"),
        (None, ""),
    ],
)
def test_format_count_matches_design_units(
    count: int | None, text: str
) -> None:
    assert format_count(count) == text


def _uri(
    netloc: str, path: str = "/shop", query: str = "", scheme: str = "mongodb"
) -> str:
    return urlunsplit((scheme, netloc, path, query, ""))


@pytest.mark.parametrize(
    "uri, shown",
    [
        (_uri("db.example.com:27018"), "db.example.com:27018"),
        (_uri("db.example.com"), f"db.example.com:{MongoClient.PORT}"),
        (_uri("user:secret@db.example.com:27018"), "db.example.com:27018"),
        (_uri("a:1,b:2", query="replicaSet=rs"), "a:1"),
        (
            _uri("u:p@cluster0.abcd.mongodb.net", scheme="mongodb+srv"),
            "cluster0.abcd.mongodb.net",
        ),
        (_uri("[::1]", path="/db"), f"[::1]:{MongoClient.PORT}"),
        (_uri("", path=""), None),
        (_uri("user:pw@", path="/db"), None),
        (_uri(",other:1", path="/db"), None),
        ("not a uri", None),
        ("", None),
        (None, None),
    ],
)
def test_hostport_shows_host_and_never_credentials(
    uri: str | None, shown: str | None
) -> None:
    assert hostport(uri) == shown


async def test_shell_cache_counts_reads_from_service_and_caches(
    scratch_db: AsyncDatabase[Any],
) -> None:
    await scratch_db["orders"].insert_many([{"n": i} for i in range(4)])
    await scratch_db["customers"].insert_many([{"n": i} for i in range(2)])
    await init_on(scratch_db, Order, Customer)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY),
        models={"orders": Order, "customers": Customer},
    )
    cache = ShellCache()
    first = await cache.counts(service, ["orders", "customers"])
    assert first == {"orders": "4", "customers": "2"}
    await scratch_db["orders"].insert_one({"n": 99})
    cached = await cache.counts(service, ["orders"])
    assert cached["orders"] == "4"


async def test_shell_cache_counts_returns_empty_on_closed_client() -> None:
    client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    db = client[unique_database_name("closed_counts")]
    await init_on(db, Order)
    service = DataService(
        db, Policy(mode=Mode.READ_ONLY), models={"orders": Order}
    )
    await client.close()
    assert await ShellCache().counts(service, ["orders"]) == {"orders": ""}


async def test_shell_cache_log_exists_checks_until_present_and_handles_failure(
    scratch_db: AsyncDatabase[Any],
) -> None:
    cache = ShellCache()
    assert (
        await cache.log_exists(scratch_db, journal_collection("_beanie_admin"))
        is False
    )
    await scratch_db[journal_collection("_beanie_admin")].insert_one(
        {"security": False}
    )
    assert (
        await cache.log_exists(scratch_db, journal_collection("_beanie_admin"))
        is True
    )
    assert (
        await cache.log_exists(scratch_db, journal_collection("_beanie_admin"))
        is True
    )

    closed_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    closed_db = closed_client[unique_database_name("closed_log")]
    await closed_client.close()
    assert (
        await ShellCache().log_exists(
            closed_db, journal_collection("_beanie_admin")
        )
        is False
    )


def test_saved_nav_links_only_queries_for_visible_collections() -> None:
    store = QueryStore()
    store.save("mine", {"collection": "orders", "pipeline": [{"$match": {}}]})
    store.save(
        "other", {"collection": "elsewhere", "pipeline": [{"$match": {}}]}
    )
    store.save(
        "joined",
        {
            "collection": "orders",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "elsewhere",
                        "localField": "a",
                        "foreignField": "b",
                        "as": "c",
                    }
                }
            ],
        },
    )
    request = SimpleNamespace(
        scope={"root_path": ""}, url=SimpleNamespace(path="/")
    )
    links = saved_nav(request, store, {"orders"})
    assert [entry["name"] for entry in links] == ["mine"]
    assert "/c/orders/query" in links[0]["href"]


async def test_collection_names_respect_policy_and_a_closed_client_raises(
    scratch_db: AsyncDatabase[Any],
) -> None:
    for name in ("alpha", "beta", "gamma"):
        await scratch_db[name].insert_one({"n": 1})
    await init_on(scratch_db, Alpha, Beta, Gamma)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY, collections_deny=(Name("beta"),)),
        models={"alpha": Alpha, "beta": Beta, "gamma": Gamma},
    )
    assert await service.collection_names() == ["alpha", "gamma"]

    closed_client: AsyncMongoClient[Any] = AsyncMongoClient(server_dsn())
    closed_db = closed_client[unique_database_name("closed_vis")]
    await init_on(closed_db, Alpha)
    closed_service = DataService(
        closed_db, Policy(mode=Mode.READ_ONLY), models={"alpha": Alpha}
    )
    await closed_client.close()
    with pytest.raises((PyMongoError, ExternalError)):
        await closed_service.collection_names()


async def test_find_by_id_locates_document_across_visible_collections(
    scratch_db: AsyncDatabase[Any],
) -> None:
    wanted = ObjectId()
    await scratch_db["empty_col"].insert_one({"x": 1})
    await scratch_db["target_col"].insert_one({"_id": wanted, "name": "Ann"})
    await scratch_db["denied_col"].insert_one(
        {"_id": ObjectId(), "name": "No"}
    )
    await init_on(scratch_db, Empty, Target, Denied)
    service = DataService(
        scratch_db,
        Policy(mode=Mode.READ_ONLY, collections_deny=(Name("denied_col"),)),
        models={
            "empty_col": Empty,
            "target_col": Target,
            "denied_col": Denied,
        },
    )
    visible = ["denied_col", "empty_col", "target_col"]
    assert await find_by_id(service, visible, str(wanted)) == (
        "target_col",
        str(wanted),
    )
    assert await find_by_id(service, ["empty_col"], str(wanted)) is None
    assert await find_by_id(service, visible, "not an id") is None
