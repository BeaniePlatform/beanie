"""Deprecation warnings and log records for nested writes on DummyOutput.

Writing into a nested name of `output_document` (`output_document.address.city = "x"`)
still writes the value, emits a DeprecationWarning, and logs a WARNING record naming
the written path and the explicit replacement form. Explicit whole-value assignment,
top-level assignment, and plain reads emit neither.
"""

import asyncio
import copy
import logging

import pytest
from bson import ObjectId
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._iterative import DummyOutput, _lay_over
from tests.support.database import init

pytestmark = pytest.mark.feature

ONE = ObjectId("000000000000000000000001")
LOGGER = "beanie.migrations"


class PlacePart(BaseModel):
    city: str = ""
    postal: str = ""


class NestedSource(Document):
    label: str


class NestedTarget(Document):
    label: str = ""
    address: PlacePart = PlacePart()


def _two_writes(output: DummyOutput) -> None:
    output.address.city = "x"
    output.address.postal = "9"


def test_a_nested_write_warns_with_the_path_and_the_explicit_form() -> None:
    output = DummyOutput()
    with pytest.warns(DeprecationWarning, match="output_document") as caught:
        output.address.city = "x"
    text = str(caught[0].message)
    assert "output_document.address.city" in text
    assert "output_document.address = " in text
    assert "will be removed" in text


def test_the_warning_points_at_the_line_of_the_migration_function() -> None:
    output = DummyOutput()
    with pytest.warns(DeprecationWarning, match="output_document") as caught:
        output.address.city = "x"
    assert caught[0].filename == __file__


def test_a_deeper_write_names_the_whole_path() -> None:
    output = DummyOutput()
    with pytest.warns(
        DeprecationWarning, match=r"output_document\.region\.city\.code"
    ):
        output.region.city.code = 1


def test_every_use_warns_not_only_the_first() -> None:
    output = DummyOutput()
    with pytest.warns(DeprecationWarning, match="output_document") as caught:
        _two_writes(output)
    assert len(caught) == 2


def test_a_nested_write_still_writes_the_same_data() -> None:
    output = DummyOutput()
    with pytest.warns(DeprecationWarning, match="output_document"):
        output.address.city = "x"
    assert _lay_over({"address": {"postal": "1"}}, output) == {
        "address": {"city": "x", "postal": "1"}
    }


def test_a_nested_write_makes_a_warning_record_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    output = DummyOutput()
    with (
        caplog.at_level(logging.WARNING, logger=LOGGER),
        pytest.warns(DeprecationWarning, match="output_document"),
    ):
        output.address.city = "x"
    records = [record for record in caplog.records if record.name == LOGGER]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert "output_document.address.city" in message
    assert "output_document.address = " in message


def test_a_top_level_assignment_and_a_read_do_not_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    output = DummyOutput()
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        output.name = "x"
        output.address = PlacePart(city="x")
        _ = output.address
        _ = output.other.deep
    assert [record for record in caplog.records if record.name == LOGGER] == []


def test_a_nested_write_on_a_copy_warns_too() -> None:
    output = DummyOutput()
    _ = output.address
    clone = copy.deepcopy(output)
    with pytest.warns(
        DeprecationWarning, match=r"output_document\.address\.city"
    ):
        clone.address.city = "x"


async def _explicit(
    input_document: NestedSource, output_document: NestedTarget
) -> None:
    await asyncio.sleep(0)
    output_document.address = PlacePart(city=input_document.label)


async def _nested(
    input_document: NestedSource, output_document: NestedTarget
) -> None:
    await asyncio.sleep(0)
    output_document.address.city = input_document.label


async def _typo(
    input_document: NestedSource, output_document: NestedTarget
) -> None:
    await asyncio.sleep(0)
    output_document.adress.city = input_document.label


async def test_the_explicit_form_runs_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(NestedSource, NestedTarget, skip_search_indexes=True):
        await NestedSource.get_pymongo_collection().insert_one(
            {"_id": ONE, "label": "a"}
        )
        with caplog.at_level(logging.WARNING, logger=LOGGER):
            await iterative_migration()(_explicit).run(session=None)
        stored = await NestedTarget.get_pymongo_collection().find_one(
            {"_id": ONE}
        )
        assert stored is not None
        assert stored["address"]["city"] == "a"
        assert [
            record for record in caplog.records if record.name == LOGGER
        ] == []


async def test_the_nested_form_writes_the_same_row_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with init(NestedSource, NestedTarget, skip_search_indexes=True):
        await NestedSource.get_pymongo_collection().insert_one(
            {"_id": ONE, "label": "a"}
        )
        with (
            caplog.at_level(logging.WARNING, logger=LOGGER),
            pytest.warns(DeprecationWarning, match=r"address\.city"),
        ):
            await iterative_migration()(_nested).run(session=None)
        stored = await NestedTarget.get_pymongo_collection().find_one(
            {"_id": ONE}
        )
        assert stored is not None
        assert stored["address"] == {"city": "a", "postal": ""}
        assert (
            len([record for record in caplog.records if record.name == LOGGER])
            == 1
        )


async def test_a_typo_in_a_nested_name_is_reported_and_refused() -> None:
    async with init(NestedSource, NestedTarget, skip_search_indexes=True):
        await NestedSource.get_pymongo_collection().insert_one(
            {"_id": ONE, "label": "a"}
        )
        with (
            pytest.warns(DeprecationWarning, match=r"adress\.city"),
            pytest.raises(MigrationDefinitionError, match="adress") as caught,
        ):
            await iterative_migration()(_typo).run(session=None)
        assert caught.value.beanie_hint is not None
        assert "output model" in caught.value.beanie_hint
        assert (
            await NestedTarget.get_pymongo_collection().count_documents({})
            == 0
        )
