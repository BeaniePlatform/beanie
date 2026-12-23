"""A collection without a model is invisible: not listed, not readable and not
joinable. It is said once in the log when the service starts."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError
from beanie.platform.access._collection_rules import warn_unmodeled
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature

LOGGER = "beanie.platform.access"


class Pen(Document):
    colour: str

    class Settings:
        name = "umc_pens"


async def _service(database: AsyncDatabase[Any]) -> DataService:
    await init_on(database, Pen)
    await database["umc_pens"].insert_one({"colour": "blue"})
    await database["umc_tmp_import"].insert_one({"colour": "red"})
    return DataService(
        database, Policy(mode=Mode.READ_ONLY), models={"umc_pens": Pen}
    )


async def test_an_unmodeled_collection_is_not_listed() -> None:
    async with scratch_database("umc_list") as database:
        service = await _service(database)
        assert await service.collection_names() == ["umc_pens"]


async def test_an_unmodeled_collection_has_no_rights() -> None:
    async with scratch_database("umc_rights") as database:
        service = await _service(database)
        assert service.rights("umc_tmp_import") == frozenset()
        assert service.rights("umc_pens")


async def test_the_declared_schema_and_id_type_come_from_the_model() -> None:
    async with scratch_database("umc_declared") as database:
        service = await _service(database)
        assert "colour" in [
            f.name for f in service.declared("umc_pens").root.fields
        ]
        assert (
            service.id_type("umc_pens") == service.declared("umc_pens").id_type
        )


async def test_a_service_with_no_models_has_no_declared_schema() -> None:
    async with scratch_database("umc_bare") as database:
        await database["umc_pens"].insert_one({"colour": "blue"})
        bare = DataService(database, Policy(mode=Mode.READ_ONLY), models={})
        with pytest.raises(PolicyError) as caught:
            bare.declared("umc_pens")
        assert "no model" in caught.value.message


async def test_an_unmodeled_collection_cannot_be_read() -> None:
    async with scratch_database("umc_read") as database:
        service = await _service(database)
        with pytest.raises(PolicyError) as caught:
            await service.find("umc_tmp_import")
        assert "no model" in caught.value.message
        assert "--models" in (caught.value.beanie_hint or "")


async def test_a_lookup_into_an_unmodeled_collection_is_refused_with_a_hint() -> (
    None
):
    async with scratch_database("umc_lookup") as database:
        service = await _service(database)
        with pytest.raises(PolicyError) as caught:
            await service.aggregate(
                "umc_pens",
                [
                    {
                        "$lookup": {
                            "from": "umc_tmp_import",
                            "localField": "colour",
                            "foreignField": "colour",
                            "as": "same",
                        }
                    }
                ],
            )
        assert "umc_tmp_import" in caught.value.message
        assert "--models" in (caught.value.beanie_hint or "")


async def test_the_log_names_the_collections_that_have_no_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("umc_log") as database:
        await _service(database)
        await database["_beanie_admin_users"].insert_one({"n": 1})
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await warn_unmodeled(database, ["umc_pens"], "_beanie_admin")
        name = database.name
    assert [r.getMessage() for r in caplog.records if r.name == LOGGER] == [
        f"collections without a model are not shown in {name}: "
        "umc_tmp_import (add their models to --models to see them)"
    ]


async def test_the_log_is_silent_when_every_collection_has_a_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("umc_quiet") as database:
        await database["umc_pens"].insert_one({"colour": "blue"})
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await warn_unmodeled(database, ["umc_pens"], "_beanie_admin")
    assert not [r for r in caplog.records if r.name == LOGGER]


async def test_the_same_set_is_not_said_twice_but_a_new_one_is(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("umc_again") as database:
        await _service(database)
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            first = await warn_unmodeled(
                database, ["umc_pens"], "_beanie_admin"
            )
            again = await warn_unmodeled(
                database, ["umc_pens"], "_beanie_admin", first
            )
            await database["umc_more"].insert_one({"n": 1})
            await warn_unmodeled(
                database, ["umc_pens"], "_beanie_admin", again
            )
    assert first == again == frozenset({"umc_tmp_import"})
    texts = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(texts) == 2
    assert "umc_more, umc_tmp_import" in texts[1]


async def test_a_collection_name_with_a_line_break_cannot_forge_a_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The name of a collection is not the operator's text (audit S6-424):
    a line break or an escape character in it stays inside its own line."""
    async with scratch_database("umc_forged") as database:
        await _service(database)
        await database["umc_a\nthe direct notebook is on\x1b[2K"].insert_one(
            {"n": 1}
        )
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await warn_unmodeled(database, ["umc_pens"], "_beanie_admin")
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(lines) == 1
    assert "\n" not in lines[0]
    assert "\x1b" not in lines[0]
    assert "umc_a" in lines[0]


async def test_a_collection_name_with_letters_beyond_ascii_stays_readable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with scratch_database("umc_cafe") as database:
        await _service(database)
        await database["umc_café"].insert_one({"n": 1})
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await warn_unmodeled(database, ["umc_pens"], "_beanie_admin")
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert "umc_café" in lines[0]
