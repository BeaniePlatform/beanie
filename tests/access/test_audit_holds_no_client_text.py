"""Feature tests (SEC-AUDIT S3-008, S3-009, S3-010): the audit event and the
refusals hold names and shape, never a text the client typed as a value, and
never an unbounded list of client names."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import BeanieError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

SECRET_HASH = "$2b$12$SECRETHASHVALUE"
SECRET_TEXT = "hunter2-secret-value"


class Ledger(Document):
    owner: str = ""
    api_key: str = ""

    class Settings:
        name = "s3_ledger"


class Tree(Document):
    label: str = ""
    parent: str = ""

    class Settings:
        name = "s3_tree"


@pytest.fixture
async def shop() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("s3_audit_text") as db:
        await init_on(db, Ledger, Tree)
        await db["s3_tree"].insert_many([{"label": "a", "parent": ""}])
        yield db


def _service(db: AsyncDatabase[Any]) -> tuple[DataService, MemoryAudit]:
    sink = MemoryAudit()
    service = DataService(
        db,
        Policy(mode=Mode.FULL),
        audit=sink,
        models={"s3_ledger": Ledger, "s3_tree": Tree},
    )
    return service, sink


def _event_of(sink: MemoryAudit, operation: str) -> dict[str, Any]:
    found = [e.to_dict() for e in sink.events if e.operation == operation]
    assert found, f"no audit event of {operation!r}: {sink.events!r}"
    return found[-1]


@pytest.mark.parametrize(
    "stage",
    [
        {
            "$graphLookup": {
                "from": "s3_tree",
                "startWith": "$label",
                "connectFromField": "parent",
                "connectToField": "label",
                "as": "up",
                "restrictSearchWithMatch": {"api_key": SECRET_HASH},
            }
        },
        {
            "$vectorSearch": {
                "index": "v",
                "path": "vec",
                "queryVector": [0.1, 0.2],
                "numCandidates": 10,
                "limit": 1,
                "filter": {"api_key": SECRET_HASH},
            }
        },
    ],
)
async def test_a_dollar_text_value_in_a_filter_of_a_stage_is_not_audited(
    shop: AsyncDatabase[Any], stage: dict[str, Any]
) -> None:
    service, sink = _service(shop)
    # a server without the stage refuses it; the event is the point
    with contextlib.suppress(BeanieError):
        await service.aggregate("s3_tree", [stage])
    event = _event_of(sink, "aggregate")
    assert isinstance(event["ok"], bool)
    audited = json.dumps(event, default=str)
    assert next(iter(stage)) in audited  # the stage name is kept
    assert SECRET_HASH not in audited


@pytest.mark.parametrize(
    "filter",
    [
        {"password": {"$oid": SECRET_TEXT}},
        {"_id": {"$in": SECRET_TEXT}},
        {"_id": SECRET_TEXT},
    ],
)
async def test_a_refused_id_or_extended_json_does_not_echo_the_value(
    shop: AsyncDatabase[Any], filter: dict[str, Any]
) -> None:
    service, sink = _service(shop)
    with pytest.raises(BeanieError) as caught:
        await service.delete("s3_ledger", filter, dry_run=True)
    assert str(caught.value)
    assert caught.value.beanie_hint
    assert SECRET_TEXT not in str(caught.value)
    assert SECRET_TEXT not in caught.value.beanie_hint
    event = _event_of(sink, "delete")
    assert event["ok"] is False
    assert event["error"]
    assert SECRET_TEXT not in json.dumps(event, default=str)


async def test_the_audit_of_an_insert_cuts_the_field_names(
    shop: AsyncDatabase[Any],
) -> None:
    service, sink = _service(shop)
    invented = {f"field_{number:05d}_" + "x" * 50: 1 for number in range(3000)}
    asked = len(json.dumps(invented))
    with pytest.raises(BeanieError) as caught:
        await service.insert("s3_ledger", [invented])
    assert str(caught.value)
    assert caught.value.beanie_hint
    event = _event_of(sink, "insert")
    assert event["ok"] is False
    audited = json.dumps(event, default=str)
    assert "field_00000_" in json.dumps(event["detail"])  # the first are kept
    assert "field_02999_" not in audited  # the late one is cut
    cut = event["detail"]["fields"]
    assert "more" in str(cut[-1])  # the cut says how much it left out
    assert len(audited) < asked / 10


async def test_the_audit_of_an_insert_names_the_fields_of_a_written_document(
    shop: AsyncDatabase[Any],
) -> None:
    service, sink = _service(shop)
    await service.insert("s3_ledger", [{"owner": "ann", "api_key": "k"}])
    detail = _event_of(sink, "insert")["detail"]
    assert detail["fields"] == ["api_key", "owner"]
    assert "ann" not in json.dumps(detail)


async def test_a_field_path_in_a_pipeline_stays_a_name_in_the_audit(
    shop: AsyncDatabase[Any],
) -> None:
    service, sink = _service(shop)
    await service.aggregate(
        "s3_tree", [{"$group": {"_id": "$label", "n": {"$sum": 1}}}]
    )
    assert "$label" in json.dumps(_event_of(sink, "aggregate"), default=str)
