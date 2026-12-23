"""What a read through `DataService` may touch: the ids a `$match` turns into
the id type of the collection, the right to read a joined collection, and how
much of a result is read before the response limit cuts it."""

from __future__ import annotations

import json
from typing import Any

import pytest
from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._codec.ejson import to_ejson
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

HEX = "507f1f77bcf86cd799439011"


class Shelf(Document):
    label: str = ""
    note: str = ""

    class Settings:
        name = "shelves"


def _service(db: AsyncDatabase[Any], policy: Policy | None = None) -> Any:
    return DataService(
        db,
        policy or Policy(mode=Mode.FULL),
        models={"shelves": Shelf},
    )


# ------------------------------------------------- the ids of a $match


async def test_match_on_a_grouped_key_stays_the_text_it_is() -> None:
    async with scratch_database("rs_group") as db:
        await init_on(db, Shelf)
        await db["shelves"].insert_one({"_id": ObjectId(), "label": HEX})

        page = await _service(db).aggregate(
            "shelves",
            [
                {"$group": {"_id": "$label", "n": {"$sum": 1}}},
                {"$match": {"_id": HEX}},
            ],
        )

    assert page.documents == [{"_id": HEX, "n": 1}]


async def test_match_on_the_id_before_a_regroup_is_still_turned_into_the_id() -> (
    None
):
    async with scratch_database("rs_before") as db:
        await init_on(db, Shelf)
        await db["shelves"].insert_one({"_id": ObjectId(HEX), "label": "x"})

        page = await _service(db).aggregate(
            "shelves",
            [
                {"$match": {"_id": HEX}},
                {"$sort": {"label": 1}},
                {"$match": {"_id": HEX}},
                {"$group": {"_id": "$label", "n": {"$sum": 1}}},
            ],
        )

    assert page.documents == [{"_id": "x", "n": 1}]


async def test_match_inside_a_facet_after_a_group_stays_the_text_it_is() -> (
    None
):
    async with scratch_database("rs_facet") as db:
        await init_on(db, Shelf)
        await db["shelves"].insert_one({"_id": ObjectId(), "label": HEX})

        page = await _service(db).aggregate(
            "shelves",
            [
                {
                    "$facet": {
                        "hit": [
                            {"$group": {"_id": "$label"}},
                            {"$match": {"_id": HEX}},
                        ]
                    }
                }
            ],
        )

    assert page.documents == [{"hit": [{"_id": HEX}]}]


# ------------------------------------- the right to read a joined collection


def _two_roles() -> Policy:
    reads_shelves = AccessRole(
        name="shelves",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("shelves"),),
        rights=frozenset({Right.READ, Right.QUERY}),
    )
    queries_only = AccessRole(
        name="secrets",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("secrets"),),
        rights=frozenset({Right.QUERY}),
    )
    return Policy(
        mode=Mode.READ_ONLY, person=effective([reads_shelves, queries_only])
    )


class Secret(Document):
    label: str = ""
    key: str = ""

    class Settings:
        name = "secrets"


def _guarded(db: AsyncDatabase[Any]) -> DataService:
    return DataService(
        db, _two_roles(), models={"shelves": Shelf, "secrets": Secret}
    )


async def test_a_join_into_a_collection_without_the_read_right_is_refused() -> (
    None
):
    async with scratch_database("rs_join") as db:
        await db["shelves"].insert_one({"label": "a"})
        await db["secrets"].insert_one({"label": "a", "key": "hidden"})
        guarded = _guarded(db)

        with pytest.raises(
            PolicyError, match="not among the rights you hold on 'secrets'"
        ):
            await guarded.aggregate(
                "shelves",
                [
                    {
                        "$lookup": {
                            "from": "secrets",
                            "localField": "label",
                            "foreignField": "label",
                            "as": "found",
                        }
                    }
                ],
            )
        with pytest.raises(
            PolicyError, match="not among the rights you hold on 'secrets'"
        ):
            await guarded.explain(
                "shelves",
                [{"$unionWith": {"coll": "secrets", "pipeline": []}}],
            )


@pytest.mark.parametrize(
    "stage",
    [
        {
            "$lookup": {
                "from": "secrets",
                "let": {"label": "$label"},
                "pipeline": [
                    {"$match": {"$expr": {"$eq": ["$label", "$$label"]}}}
                ],
                "as": "found",
            }
        },
        {
            "$graphLookup": {
                "from": "secrets",
                "startWith": "$label",
                "connectFromField": "label",
                "connectToField": "label",
                "as": "found",
            }
        },
    ],
    ids=["lookup-let-pipeline", "graph-lookup"],
)
async def test_every_join_form_needs_the_read_right_on_the_joined_collection(
    stage: dict[str, Any],
) -> None:
    async with scratch_database("rs_join_forms") as db:
        await db["shelves"].insert_one({"label": "a"})
        await db["secrets"].insert_one({"label": "a", "key": "hidden"})
        guarded = _guarded(db)

        with pytest.raises(
            PolicyError, match="not among the rights you hold on 'secrets'"
        ):
            await guarded.aggregate("shelves", [stage])


# --------------------------------- the ids inside a joined sub-pipeline


class Crate(Document):
    label: str = ""

    class Settings:
        name = "crates"


@pytest.mark.parametrize("join", ["lookup", "union"])
async def test_a_match_on_the_id_inside_a_join_reads_the_id_type_of_the_joined(
    join: str,
) -> None:
    async with scratch_database("rs_join_ids") as db:
        await init_on(db, Shelf, Crate)
        await db["shelves"].insert_one({"label": "s"})
        await db["crates"].insert_one({"_id": ObjectId(HEX), "label": "c"})
        service = DataService(
            db,
            Policy(mode=Mode.FULL),
            models={"shelves": Shelf, "crates": Crate},
        )
        inner = [{"$match": {"_id": HEX}}]
        stage = (
            {"$lookup": {"from": "crates", "pipeline": inner, "as": "found"}}
            if join == "lookup"
            else {"$unionWith": {"coll": "crates", "pipeline": inner}}
        )

        page = await service.aggregate("shelves", [stage])

    if join == "lookup":
        assert [c["label"] for c in page.documents[0]["found"]] == ["c"]
    else:
        assert [d["label"] for d in page.documents] == ["s", "c"]


# ------------------------------------------- how much is read before a cut


async def test_a_cut_result_does_not_read_the_rest_of_the_cursor() -> None:
    log = CommandLog()
    async with scratch_database("rs_cut", listeners=[log]) as db:
        await init_on(db, Shelf)
        await db["shelves"].insert_many(
            [{"label": str(n), "note": "x" * 5000} for n in range(150)]
        )
        service = _service(db, Policy(mode=Mode.FULL, max_response_bytes=5000))
        log.clear()

        found = await service.find("shelves", limit=200)
        by_find = list(log.names)
        log.clear()
        grouped = await service.aggregate(
            "shelves", [{"$sort": {"label": 1}}], limit=200
        )
        by_aggregate = list(log.names)

    assert found.truncated
    assert 0 < len(found.documents) < 150
    assert grouped.truncated
    assert 0 < len(grouped.documents) < 150
    assert "getMore" not in by_find
    assert "getMore" not in by_aggregate
    # the cursor that was left half read is closed, not left to time out
    assert "killCursors" in by_find
    assert "killCursors" in by_aggregate


@pytest.mark.parametrize(
    "facet", [{"a": "text"}, {"a": [5]}], ids=["not-a-list", "not-a-stage"]
)
async def test_a_malformed_facet_is_refused_in_words(
    facet: dict[str, Any],
) -> None:
    async with scratch_database("rs_bad_facet") as db:
        await init_on(db, Shelf)

        with pytest.raises(PolicyError):
            await _service(db).aggregate("shelves", [{"$facet": facet}])


async def test_what_fits_the_limits_exactly_is_not_cut() -> None:
    async with scratch_database("rs_exact") as db:
        await init_on(db, Shelf)
        await db["shelves"].insert_many(
            [{"label": str(n), "note": "y" * 20} for n in range(3)]
        )
        # a first look gives the exact size of the three documents
        whole = await _service(db).find("shelves", sort={"label": 1})
        size = sum(len(json.dumps(to_ejson(doc))) for doc in whole.documents)
        exact = Policy(
            mode=Mode.FULL,
            max_response_bytes=size,
            max_string_len=20,
            max_limit=3,
            default_limit=3,
        )

        page = await _service(db, exact).find("shelves", sort={"label": 1})
        values = await _service(db, exact).distinct("shelves", "label")

    assert len(page.documents) == 3
    assert not page.truncated
    assert page.notes == ()
    assert len(values.documents) == 3
    assert not values.truncated
