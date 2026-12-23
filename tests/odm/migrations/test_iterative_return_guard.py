"""Regression tests for @iterative_migration non-None return guard (U3b-128).

An iterative migration function must mutate `output_document` and return `None`.
Returning a document, dict, or any non-None value (truthy or falsy) used to be
silently ignored, rewriting every row with model defaults and destroying
existing field values.
"""

import asyncio
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.database_context import bound_database
from beanie._odm.utils.init.orchestrator import Initializer
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._iterative import IterativeMigration
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class LegacyArticle(Document):
    name: str

    class Settings:
        name = "articles"


class MigratedArticle(Document):
    title: str = ""

    class Settings:
        name = "articles"


async def _run_controller(
    database: AsyncDatabase[Any],
    controller: IterativeMigration,
) -> None:
    initializer = Initializer(
        database=database,
        document_models=list(controller.models),
        shared_collections=True,
    )
    with bound_database(database):
        await initializer
        await controller.run(session=None)


def _assert_return_guard_error(
    exc: MigrationDefinitionError, func_name: str
) -> None:
    message = str(exc)
    assert func_name in message
    assert "return" in message.lower()
    assert exc.beanie_hint is not None
    assert "output_document" in exc.beanie_hint


async def test_iterative_migration_returning_document_raises_before_write() -> (
    None
):
    async with scratch_database() as db:
        await db["articles"].insert_many(
            [{"name": "alpha"}, {"name": "beta"}]
        )

        @iterative_migration(batch_size=1)
        async def _bad_return_doc(
            input_document: LegacyArticle,
            output_document: MigratedArticle,
        ) -> Any:
            await asyncio.sleep(0)
            return MigratedArticle(title=input_document.name)

        with pytest.raises(MigrationDefinitionError) as exc:
            await _run_controller(db, _bad_return_doc)
        _assert_return_guard_error(exc.value, "_bad_return_doc")

        rows = await db["articles"].find({}, {"_id": 0}).to_list(length=None)
        assert sorted(r["name"] for r in rows) == ["alpha", "beta"]
        assert all("title" not in r for r in rows)


@pytest.mark.parametrize(
    "returned_value",
    [
        {"title": "converted"},
        True,
        False,
        0,
        "",
        {},
        [],
    ],
    ids=["dict", "true", "false", "zero", "empty_str", "empty_dict", "empty_list"],
)
async def test_iterative_migration_returning_non_none_raises_before_write(
    returned_value: Any,
) -> None:
    async with scratch_database() as db:
        await db["articles"].insert_many(
            [{"name": "alpha"}, {"name": "beta"}]
        )

        @iterative_migration(batch_size=1)
        async def _bad_return_value(
            input_document: LegacyArticle,
            output_document: MigratedArticle,
        ) -> Any:
            await asyncio.sleep(0)
            return returned_value

        with pytest.raises(MigrationDefinitionError) as exc:
            await _run_controller(db, _bad_return_value)
        _assert_return_guard_error(exc.value, "_bad_return_value")

        rows = await db["articles"].find({}, {"_id": 0}).to_list(length=None)
        assert sorted(r["name"] for r in rows) == ["alpha", "beta"]
        assert all("title" not in r for r in rows)


async def test_iterative_migration_mutating_output_and_returning_none_succeeds() -> (
    None
):
    async with scratch_database() as db:
        await db["articles"].insert_many(
            [{"name": "alpha"}, {"name": "beta"}]
        )

        @iterative_migration(batch_size=1)
        async def _good_migration(
            input_document: LegacyArticle,
            output_document: MigratedArticle,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.name

        await _run_controller(db, _good_migration)

        rows = await db["articles"].find({}, {"_id": 0}).to_list(length=None)
        assert sorted(r["title"] for r in rows) == ["alpha", "beta"]
