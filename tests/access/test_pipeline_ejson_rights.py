"""Decoded-pipeline rights, audit trail, and `$unionWith` target parsing."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._pipeline import source_of
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import MalformedQueryError, PolicyError, QueryError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.explore._spec import parse_query
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class OrderEntry(Document):
    code: str

    class Settings:
        name = "orders"


class VaultEntry(Document):
    code: str
    card: str

    class Settings:
        name = "vault"


MODELS: dict[str, type[Document]] = {
    "orders": OrderEntry,
    "vault": VaultEntry,
}


@pytest.fixture
async def ledger() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("acc_pipeline_ejson") as db:
        await init_on(db, OrderEntry, VaultEntry, skip_indexes=True)
        await db["orders"].insert_one({"code": "A1"})
        await db["vault"].insert_one({"code": "A1", "card": "4111-SECRET"})
        yield db


def _service(
    db: AsyncDatabase[Any],
    roles: list[AccessRole],
    *,
    audit: MemoryAudit | None = None,
) -> DataService:
    policy = Policy(mode=Mode.READ_ONLY, person=effective(roles))
    return DataService(db, policy, models=MODELS, audit=audit)


def _orders_and_extra_roles(
    extra_rights: frozenset[Right],
) -> list[AccessRole]:
    return [
        AccessRole(
            name="orders_reader",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights=frozenset({Right.READ, Right.QUERY}),
        ),
        AccessRole(
            name="all_other",
            mode=Mode.READ_ONLY,
            collections=Collections.ALL,
            rights=extra_rights,
        ),
    ]


def _assert_vault_refusal(
    error: PolicyError, extra_rights: frozenset[Right]
) -> None:
    text = str(error).lower()
    assert "vault" in text
    assert error.beanie_hint
    if extra_rights:
        assert "view" in text
        assert "not among the rights" in text
    else:
        assert "not available under this policy" in text


SYMBOL_JOIN_PIPELINES: list[list[dict[str, Any]]] = [
    [{"$unionWith": {"$symbol": "vault"}}],
    [{"$unionWith": {"coll": {"$symbol": "vault"}}}],
    [{"$lookup": {"from": {"$symbol": "vault"}, "pipeline": [], "as": "hit"}}],
    [
        {
            "$graphLookup": {
                "from": {"$symbol": "vault"},
                "startWith": "$code",
                "connectFromField": "code",
                "connectToField": "code",
                "as": "hit",
            }
        }
    ],
    [{"$facet": {"branch": [{"$unionWith": {"$symbol": "vault"}}]}}],
    [
        {
            "$lookup": {
                "from": "orders",
                "pipeline": [{"$unionWith": {"$symbol": "vault"}}],
                "as": "hit",
            }
        }
    ],
]


@pytest.mark.parametrize(
    "extra_rights",
    [frozenset(), frozenset({Right.HISTORY})],
)
@pytest.mark.parametrize("pipeline", SYMBOL_JOIN_PIPELINES)
async def test_ejson_symbol_joins_are_refused_without_view(
    ledger: AsyncDatabase[Any],
    extra_rights: frozenset[Right],
    pipeline: list[dict[str, Any]],
) -> None:
    service = _service(ledger, _orders_and_extra_roles(extra_rights))
    with pytest.raises(PolicyError) as caught:
        await service.aggregate("orders", pipeline)
    _assert_vault_refusal(caught.value, extra_rights)


@pytest.mark.parametrize(
    "extra_rights",
    [frozenset(), frozenset({Right.HISTORY})],
)
@pytest.mark.parametrize("pipeline", SYMBOL_JOIN_PIPELINES)
async def test_explain_refuses_ejson_symbol_joins_without_view(
    ledger: AsyncDatabase[Any],
    extra_rights: frozenset[Right],
    pipeline: list[dict[str, Any]],
) -> None:
    service = _service(ledger, _orders_and_extra_roles(extra_rights))
    with pytest.raises(PolicyError) as caught:
        await service.explain("orders", pipeline)
    _assert_vault_refusal(caught.value, extra_rights)


@pytest.mark.parametrize("pipeline", SYMBOL_JOIN_PIPELINES)
async def test_authorized_symbol_join_records_target_in_reads_and_audit(
    ledger: AsyncDatabase[Any],
    pipeline: list[dict[str, Any]],
) -> None:
    audit = MemoryAudit()
    full_reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    service = _service(ledger, [full_reader], audit=audit)
    runner = QueryRunner(service)
    result = await runner.run({"collection": "orders", "pipeline": pipeline})
    assert "4111-SECRET" in json.dumps(result.page.documents, default=str)
    assert "vault" in result.query.reads
    aggregate_events = [
        event for event in audit.events if event.operation == "aggregate"
    ]
    explain_events = [
        event for event in audit.events if event.operation == "explain"
    ]
    assert len(aggregate_events) == 1
    assert len(explain_events) == 1
    assert "vault" in aggregate_events[0].detail.get("reads", [])
    assert "vault" in explain_events[0].detail.get("reads", [])

    planned = await runner.plan({"collection": "orders", "pipeline": pipeline})
    assert "vault" in planned.query.reads
    plan_events = [
        event for event in audit.events if event.operation == "explain"
    ]
    assert len(plan_events) == 2
    assert "vault" in plan_events[-1].detail.get("reads", [])


@pytest.mark.parametrize(
    "stage,body",
    [
        ("$unionWith", {}),
        ("$unionWith", {"pipeline": [{"$match": {}}]}),
        ("$unionWith", {"pipeline": []}),
        (
            "$unionWith",
            {"pipeline": [{"$match": {}}, {"$documents": [{"x": 1}]}]},
        ),
        ("$unionWith", {"coll": None}),
        ("$unionWith", {"coll": None, "pipeline": [{"$match": {}}]}),
        ("$unionWith", {"coll": "", "pipeline": [{"$documents": [{"x": 1}]}]}),
        ("$unionWith", {"$symbol": "vault"}),
        ("$unionWith", {"$symbol": ""}),
        ("$unionWith", {"coll": 123}),
        ("$unionWith", {"coll": ["vault"]}),
        ("$lookup", {"from": {"$symbol": "vault"}}),
        ("$graphLookup", {"from": 42}),
    ],
)
def test_source_of_refuses_unparseable_or_non_documents_unionwith(
    stage: str, body: Any
) -> None:
    with pytest.raises(QueryError) as caught:
        source_of(stage, body)
    text = str(caught.value)
    assert text.startswith(f"{stage}:")
    assert "collection" in text.lower() or "documents" in text.lower()
    assert caught.value.beanie_hint


def test_source_of_allows_unionwith_with_documents_pipeline() -> None:
    assert (
        source_of("$unionWith", {"pipeline": [{"$documents": [{"x": 1}]}]})
        is None
    )


def test_parse_query_refuses_invalid_ejson_and_malformed_unionwith() -> None:
    with pytest.raises(MalformedQueryError) as bad_ejson:
        parse_query(
            {
                "collection": "orders",
                "pipeline": [{"$match": {"_id": {"$oid": "not-an-oid"}}}],
            }
        )
    assert "extended json" in str(bad_ejson.value).lower()
    assert bad_ejson.value.beanie_hint

    with pytest.raises(MalformedQueryError) as bad_union:
        parse_query({"collection": "orders", "pipeline": [{"$unionWith": {}}]})
    assert "$unionWith:" in str(bad_union.value)
    assert bad_union.value.beanie_hint


async def test_data_service_aggregate_refuses_malformed_unionwith_with_query_error(
    ledger: AsyncDatabase[Any],
) -> None:
    full_reader = AccessRole(
        name="reader",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    service = _service(ledger, [full_reader])
    with pytest.raises(QueryError) as caught:
        await service.aggregate("orders", [{"$unionWith": {}}])
    assert "$unionWith:" in str(caught.value)
    assert caught.value.beanie_hint
