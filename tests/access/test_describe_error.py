"""`describe_error` is a public name of `beanie.platform.access`: the words of
an error that are safe to show, with its hint.
"""

from __future__ import annotations

import pytest
from pymongo.errors import BulkWriteError

import beanie.platform.access as access
from beanie.exceptions import AccessError
from beanie.platform.access import describe_error
from tests.support.database import scratch_database

pytestmark = pytest.mark.contract


def test_the_text_of_an_error_carries_its_hint() -> None:
    error = AccessError("no way in", hint="Ask an administrator.")
    assert describe_error(error) == "no way in. Ask an administrator."


def test_a_plain_error_is_its_own_words() -> None:
    assert describe_error(KeyError("x")) == "'x'"


def test_the_name_is_listed_in_the_public_names() -> None:
    assert "describe_error" in access.__all__


async def test_a_batch_refused_for_more_than_duplicate_keys_keeps_the_generic_text() -> (
    None
):
    async with scratch_database("describe_bulk") as db:
        await db.create_collection(
            "parts",
            validator={
                "$jsonSchema": {"properties": {"qty": {"bsonType": "int"}}}
            },
        )
        await db["parts"].create_index("sku", unique=True)
        await db["parts"].insert_one({"sku": "a", "qty": 1})
        with pytest.raises(BulkWriteError) as mixed:
            await db["parts"].insert_many(
                [{"sku": "a", "qty": 1}, {"sku": "b", "qty": "x"}],
                ordered=False,
            )
        with pytest.raises(BulkWriteError) as only_duplicates:
            await db["parts"].insert_many(
                [{"sku": "a", "qty": 1}, {"sku": "a", "qty": 2}],
                ordered=False,
            )
    assert describe_error(mixed.value) == (
        "the database refused the request (BulkWriteError, code 65)"
    )
    assert describe_error(only_duplicates.value) == (
        "the database refused the request (DuplicateKey, code 11000)"
    )
