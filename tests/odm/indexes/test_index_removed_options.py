"""Removing an index option from a model must be detected at `init_beanie`
(CORE-03-04): with `allow_index_dropping=True` the old server index is dropped
and recreated without the removed option; with `allow_index_dropping=False` an
`ExternalError` with `code='index_conflict'` and a hint is raised."""

from datetime import datetime
from typing import Any

import pytest
from pymongo import ASCENDING, IndexModel
from pymongo.collation import Collation

from beanie import Document
from beanie.exceptions import ExternalError
from tests.support.database import init_on, scratch_database
from tests.support.indexes import IndexCommandLog, index_state

pytestmark = pytest.mark.feature


def _session_model(**index_options: Any) -> type[Document]:
    index = IndexModel([("seen", ASCENDING)], **index_options)

    class SessionRecord(Document):
        seen: datetime
        active: bool = True

        class Settings:
            indexes = [index]

    return SessionRecord


@pytest.mark.parametrize(
    "removed_option, initial_options",
    [
        ("expireAfterSeconds", {"expireAfterSeconds": 3600}),
        ("expireAfterSeconds", {"expireAfterSeconds": 0}),
        ("unique", {"unique": True}),
        ("sparse", {"sparse": True}),
        ("hidden", {"hidden": True}),
        (
            "partialFilterExpression",
            {"partialFilterExpression": {"active": True}},
        ),
        ("collation", {"collation": Collation(locale="en", strength=2)}),
    ],
    ids=[
        "ttl_seconds",
        "ttl_zero",
        "unique",
        "sparse",
        "hidden",
        "partial_filter",
        "collation",
    ],
)
async def test_removing_index_option_recreates_index_when_dropping_is_allowed(
    removed_option: str,
    initial_options: dict[str, Any],
) -> None:
    log = IndexCommandLog()
    async with scratch_database("removed_opt", listeners=[log]) as database:
        await init_on(database, _session_model(**initial_options))
        before = await index_state(database["SessionRecord"])
        assert removed_option in before["seen_1"]
        log.clear()

        await init_on(
            database,
            _session_model(),
            allow_index_dropping=True,
        )
        after = await index_state(database["SessionRecord"])

    assert log.commands == [
        ("dropIndexes", "seen_1"),
        ("createIndexes", ["seen_1"]),
    ]
    assert removed_option not in after["seen_1"]
    assert after["seen_1"] == {"key": [("seen", 1)]}


async def test_removing_ttl_option_without_dropping_raises_index_conflict() -> (
    None
):
    async with scratch_database("removed_ttl_refusal") as database:
        await init_on(database, _session_model(expireAfterSeconds=3600))

        with pytest.raises(ExternalError) as caught:
            await init_on(
                database,
                _session_model(),
                allow_index_dropping=False,
            )

    assert caught.value.beanie_code == "index_conflict"
    assert "seen_1" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "allow_index_dropping=True" in caught.value.beanie_hint
