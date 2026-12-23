"""Iterative migration into another collection and unknown output field checks."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from bson import ObjectId
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field

from beanie import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._iterative import (
    DummyOutput,
    IterativeMigration,
)
from tests.support.commands import CommandLog
from tests.support.database import init, init_on, scratch_database

# Ignore nested-write deprecation warnings here: unknown-name checks exercise
# nested DummyOutput writes; deprecation warnings are verified in
# test_nested_output_deprecation.py.
pytestmark = [
    pytest.mark.feature,
    pytest.mark.filterwarnings(
        "ignore:writing into the nested name:DeprecationWarning"
    ),
]

ONE = ObjectId("000000000000000000000001")
TWO = ObjectId("000000000000000000000002")


class MoveSource(Document):
    label: str


class MoveTarget(Document):
    title: str


async def _relabel(
    input_document: MoveSource, output_document: MoveTarget
) -> None:
    await asyncio.sleep(0)
    output_document.title = input_document.label


async def _typo(
    input_document: MoveSource, output_document: MoveTarget
) -> None:
    await asyncio.sleep(0)
    output_document.titel = input_document.label


async def _seed_source() -> None:
    await MoveSource.get_pymongo_collection().insert_many(
        [{"_id": ONE, "label": "a"}, {"_id": TWO, "label": "b"}]
    )


async def test_the_rows_arrive_in_the_other_collection() -> None:
    async with init(MoveSource, MoveTarget):
        await _seed_source()
        await iterative_migration()(_relabel).run(session=None)
        target = MoveTarget.get_pymongo_collection()
        rows = [row async for row in target.find({}).sort("_id")]
        assert [(row["_id"], row["title"]) for row in rows] == [
            (ONE, "a"),
            (TWO, "b"),
        ]


async def test_the_rows_arrive_in_groups_of_batch_size() -> None:
    log = CommandLog()
    async with scratch_database("move_batch", listeners=[log]) as database:
        await init_on(database, MoveSource, MoveTarget)
        await _seed_source()
        log.clear()
        await iterative_migration(batch_size=1)(_relabel).run(session=None)
        target_name = MoveTarget.get_pymongo_collection().name
        update_sizes = [
            len(cmd["updates"])
            for cmd in log.commands
            if cmd.get("update") == target_name
        ]
        assert update_sizes == [1, 1]
        assert (
            await MoveTarget.get_pymongo_collection().count_documents({}) == 2
        )


async def test_the_source_collection_is_left_as_it_was() -> None:
    async with init(MoveSource, MoveTarget):
        await _seed_source()
        await iterative_migration()(_relabel).run(session=None)
        source = MoveSource.get_pymongo_collection()
        rows = [row async for row in source.find({}).sort("_id")]
        assert [row["label"] for row in rows] == ["a", "b"]


async def test_a_name_the_output_class_does_not_have_is_refused() -> None:
    async with init(MoveSource, MoveTarget):
        await _seed_source()
        with pytest.raises(MigrationDefinitionError) as caught:
            await iterative_migration()(_typo).run(session=None)
        assert "titel" in str(caught.value)
        assert "MoveTarget" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "output model" in caught.value.beanie_hint
        assert (
            await MoveTarget.get_pymongo_collection().count_documents({}) == 0
        )


# ---- which names of output_document are known


class InnerPart(BaseModel):
    city: str = ""


class OtherPart(BaseModel):
    kind: str = ""


class WideRecord(Document):
    plain: str = ""
    renamed: str = Field("", alias="Renamed")
    choice: str = Field(
        "", validation_alias=AliasChoices("first_name", "second_name")
    )
    path: str = Field("", validation_alias=AliasPath("outer", "inner"))
    address: InnerPart = InnerPart()
    maybe: InnerPart | None = None
    free: dict[str, Any] = {}
    by_key: dict[str, InnerPart] = {}
    many: list[InnerPart] = []
    either: InnerPart | OtherPart | None = None


class OpenRecord(Document):
    plain: str = ""

    model_config = ConfigDict(extra="allow")


async def _migrate_wide(
    input_document: WideRecord, output_document: WideRecord
) -> None:
    await asyncio.sleep(0)


async def _migrate_open(
    input_document: WideRecord, output_document: OpenRecord
) -> None:
    await asyncio.sleep(0)


def _refused_by(
    output_class: type[Document], assign: Callable[[DummyOutput], None]
) -> MigrationDefinitionError | None:
    function = _migrate_open if output_class is OpenRecord else _migrate_wide
    migration = IterativeMigration(function, [], 10)
    output = DummyOutput()
    assign(output)
    try:
        migration._refuse_unknown_names(output)
    except MigrationDefinitionError as error:
        return error
    return None


def _assign_plain(output: DummyOutput) -> None:
    output.plain = "x"


def _assign_renamed_alias(output: DummyOutput) -> None:
    output.Renamed = "x"


def _assign_renamed_field(output: DummyOutput) -> None:
    output.renamed = "x"


def _assign_first_choice(output: DummyOutput) -> None:
    output.first_name = "x"


def _assign_second_choice(output: DummyOutput) -> None:
    output.second_name = "x"


def _assign_choice_field(output: DummyOutput) -> None:
    output.choice = "x"


def _assign_alias_path_root(output: DummyOutput) -> None:
    output.outer = "x"


def _assign_address_city(output: DummyOutput) -> None:
    output.address.city = "x"


def _assign_maybe_city(output: DummyOutput) -> None:
    output.maybe.city = "x"


def _assign_free_key(output: DummyOutput) -> None:
    output.free.anything = "x"


def _assign_free_deep_key(output: DummyOutput) -> None:
    output.free.deeper.anything = "x"


def _assign_dict_of_model_known(output: DummyOutput) -> None:
    output.by_key.first.city = "x"


def _assign_dict_of_model_any(output: DummyOutput) -> None:
    output.by_key.first.anything = "x"


def _assign_list_of_model(output: DummyOutput) -> None:
    output.many.first.city = "x"


def _assign_union_first(output: DummyOutput) -> None:
    output.either.city = "x"


def _assign_union_second(output: DummyOutput) -> None:
    output.either.kind = "x"


def _read_unknown_top_level(output: DummyOutput) -> None:
    _ = output.typo


def _read_unknown_nested(output: DummyOutput) -> None:
    _ = output.address.typo


@pytest.mark.parametrize(
    "assign",
    [
        _assign_plain,
        _assign_renamed_alias,
        _assign_renamed_field,
        _assign_first_choice,
        _assign_second_choice,
        _assign_choice_field,
        _assign_alias_path_root,
        _assign_address_city,
        _assign_maybe_city,
        _assign_free_key,
        _assign_free_deep_key,
        _assign_dict_of_model_known,
        _assign_dict_of_model_any,
        _assign_list_of_model,
        _assign_union_first,
        _assign_union_second,
        _read_unknown_top_level,
        _read_unknown_nested,
    ],
)
def test_a_known_name_is_accepted(
    assign: Callable[[DummyOutput], None],
) -> None:
    assert _refused_by(WideRecord, assign) is None


def _typo_top_level(output: DummyOutput) -> None:
    output.plian = "x"


def _typo_nested_parent(output: DummyOutput) -> None:
    output.adress.city = "x"


def _typo_nested_field(output: DummyOutput) -> None:
    output.address.cty = "x"


def _typo_optional_nested_field(output: DummyOutput) -> None:
    output.maybe.cty = "x"


@pytest.mark.parametrize(
    "assign, word",
    [
        (_typo_top_level, "plian"),
        (_typo_nested_parent, "adress"),
        (_typo_nested_field, "address.cty"),
        (_typo_optional_nested_field, "maybe.cty"),
    ],
)
def test_a_name_that_is_not_known_is_refused_at_every_level(
    assign: Callable[[DummyOutput], None], word: str
) -> None:
    error = _refused_by(WideRecord, assign)
    assert error is not None
    assert word in str(error)
    assert "WideRecord" in str(error)
    assert error.beanie_hint is not None
    assert "output model" in error.beanie_hint


def test_a_class_that_keeps_extra_values_accepts_any_name() -> None:
    def assign_extra(output: DummyOutput) -> None:
        output.whatever = "x"

    assert _refused_by(OpenRecord, assign_extra) is None
