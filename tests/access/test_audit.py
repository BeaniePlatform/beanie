"""Audit sinks: value-free details, error text scrubbing, sort/pipeline metadata.

Every audit sink (`MemoryAudit`, `LogAudit`) receives field names and shapes
rather than stored or request values, and driver errors keep the error kind and
code without leaking indexed values.
"""

from __future__ import annotations

import io
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import BeanieError, PolicyError
from beanie.platform.access._audit import AuditSink, LogAudit, MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

SECRET = "4111-9999-secret"
HASH = "$2b$12$abcdefghijklmnopqrstuv"


class Order(Document):
    n: int = 0
    card: str = ""

    class Settings:
        name = "orders"


class User(Document):
    name: str = ""
    password: str = ""

    class Settings:
        name = "users"


def _service(db: AsyncDatabase[Any], sink: AuditSink) -> DataService:
    return DataService(
        db,
        Policy(mode=Mode.FULL),
        audit=sink,
        models={"orders": Order, "users": User},
    )


@pytest.fixture
async def orders() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_aud_ord") as db:
        await init_on(db, Order, User)
        await db["orders"].insert_many(
            [
                {"_id": 1, "n": 1, "card": "4111-1"},
                {"_id": 2, "n": 2, "card": "x"},
            ]
        )
        yield db


@pytest.fixture
async def unique_orders() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_aud_uniq") as db:
        await init_on(db, Order, User)
        await db["orders"].insert_many(
            [
                {"_id": 1, "n": 1, "card": SECRET},
                {"_id": 2, "n": 2, "card": SECRET},
            ]
        )
        await db["orders"].create_index([("n", 1), ("card", 1)], unique=True)
        yield db


async def test_the_audit_error_of_a_duplicate_key_has_no_value_and_keeps_code(
    unique_orders: AsyncDatabase[Any],
) -> None:
    sink = MemoryAudit()
    data = _service(unique_orders, sink)
    with pytest.raises(BeanieError) as caught:
        await data.update("orders", {"_id": 1}, {"$set": {"n": 2}})
    assert str(caught.value)
    assert caught.value.beanie_hint is not None
    assert SECRET not in str(caught.value)
    event = sink.events[-1]
    assert event.ok is False
    assert event.error is not None
    assert "11000" in event.error
    assert SECRET not in event.error
    assert SECRET not in str(event.to_dict())


async def test_a_value_of_a_filter_is_not_in_memory(
    orders: AsyncDatabase[Any],
) -> None:
    sink = MemoryAudit()
    await _service(orders, sink).find("orders", {"card": SECRET})
    event = sink.events[-1]
    assert SECRET not in str(event.detail)
    assert SECRET not in str(event.to_dict())
    assert event.detail["filter"] == {"card": "..."}


async def test_a_value_of_an_update_is_not_in_memory(
    orders: AsyncDatabase[Any],
) -> None:
    sink = MemoryAudit()
    await _service(orders, sink).update(
        "orders", {"n": 1}, {"$set": {"card": SECRET}}, dry_run=True
    )
    event = sink.events[-1]
    assert event.detail["update"] == {"$set": {"card": "..."}}
    assert SECRET not in str(event.to_dict())


async def test_the_log_line_does_not_hold_the_value(
    orders: AsyncDatabase[Any],
) -> None:
    stream = io.StringIO()
    logger = logging.Logger("beanie.audit.test_masking", logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    await _service(orders, LogAudit(logger)).update(
        "orders", {"n": 1}, {"$set": {"card": SECRET}}, dry_run=True
    )
    output = stream.getvalue()
    assert output
    assert SECRET not in output


async def test_the_names_of_changed_fields_are_kept(
    orders: AsyncDatabase[Any],
) -> None:
    sink = MemoryAudit()
    await _service(orders, sink).update(
        "orders", {"n": 2}, {"$set": {"n": 20}}
    )
    detail = sink.events[-1].detail
    assert detail["update"] == {"$set": {"n": "..."}}


async def test_an_update_with_a_dollar_value_writes_no_value() -> None:
    async with scratch_database("acc_aud_dlr") as db:
        await init_on(db, Order, User)
        await db["users"].insert_one(
            {"_id": 1, "name": "ann", "password": "x"}
        )
        sink = MemoryAudit()
        await _service(db, sink).update(
            "users",
            {"name": "ann"},
            {"$set": {"password": HASH}},
            dry_run=True,
        )
        event = sink.events[-1]
        assert event.detail["update"] == {"$set": {"password": "..."}}
        assert HASH not in str(event.to_dict())


async def test_a_sort_is_written_as_field_names() -> None:
    async with scratch_database("acc_aud_sort") as db:
        await db["users"].insert_one({"_id": 1, "name": "ann"})
        sink = MemoryAudit()
        await _service(db, sink).find("users", {}, sort={"name": 1})
        assert sink.events[-1].detail["sort"] == ["name"]


async def test_a_pipeline_names_the_collections_it_joins_and_writes() -> None:
    async with scratch_database("acc_aud_pipe") as db:
        await db["users"].insert_one({"_id": 1, "name": "ann"})
        sink = MemoryAudit()
        pipeline: list[dict[str, Any]] = [
            {
                "$lookup": {
                    "from": "orders",
                    "localField": "_id",
                    "foreignField": "u",
                    "as": "o",
                }
            },
            {"$out": "audit_copy"},
        ]
        with pytest.raises(PolicyError, match="not allowed in a read"):
            await _service(db, sink).aggregate("users", pipeline)
        detail = sink.events[-1].detail
        assert detail["reads"] == ["orders"]
        assert detail["writes"] == ["audit_copy"]


async def test_a_connection_string_in_a_collection_name_is_not_in_the_audit(
    orders: AsyncDatabase[Any],
) -> None:
    secret = "hunter2-password"
    scheme = "mongodb"
    name = f"{scheme}://admin:{secret}@remote.invalid/x"
    sink = MemoryAudit()
    stream = io.StringIO()
    logger = logging.Logger("beanie.audit.test_collection", logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    for audit in (sink, LogAudit(logger)):
        with pytest.raises(BeanieError):
            await _service(orders, audit).find(name)
    event = sink.events[-1]
    assert event.collection is not None
    assert secret not in event.collection
    assert secret not in str(event.to_dict())
    assert stream.getvalue()
    assert secret not in stream.getvalue()


@pytest.mark.parametrize(
    "template",
    [
        "https://admin:{}@remote.invalid/x",
        "admin:{}@remote.invalid",
        "{scheme}://admin:{}@remote.invalid/x",
    ],
    ids=["https", "bare", "mongodb"],
)
async def test_any_credential_in_a_collection_name_is_not_in_the_audit(
    orders: AsyncDatabase[Any], template: str
) -> None:
    secret = "hunter2pw"
    name = template.replace("{scheme}", "mongodb").replace("{}", secret)
    sink = MemoryAudit()
    with pytest.raises(BeanieError):
        await _service(orders, sink).find(name)
    event = sink.events[-1]
    assert event.collection is not None
    assert event.error is not None
    assert secret not in event.collection
    assert secret not in event.error
    assert secret not in str(event.to_dict())
