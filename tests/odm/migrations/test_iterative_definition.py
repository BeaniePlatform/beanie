"""Unit tests for declaring and validating @iterative_migration functions."""

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from beanie import Document
from beanie.exceptions import (
    MigrationAnnotationError,
    MigrationDefinitionError,
)
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._base import BaseMigrationController

if TYPE_CHECKING:
    from decimal import Decimal

    class MissingModel:
        pass


pytestmark = pytest.mark.unit


class SourceNote(Document):
    label: str


class TargetNote(Document):
    title: str


class ExtraNote(Document):
    priority: int = 0


class AuditNote(Document):
    sequence: int = 0


async def _relabel(
    input_document: SourceNote, output_document: TargetNote
) -> None:
    await asyncio.sleep(0)
    output_document.title = input_document.label


async def _missing_input(output_document: TargetNote) -> None:
    await asyncio.sleep(0)


async def _missing_output(input_document: SourceNote) -> None:
    await asyncio.sleep(0)


async def _int_input(input_document: int, output_document: TargetNote) -> None:
    await asyncio.sleep(0)


async def _unannotated_input(
    input_document: Any, output_document: TargetNote
) -> None:
    await asyncio.sleep(0)


async def _no_annotations(input_document, output_document):
    await asyncio.sleep(0)


async def _bad_string_input(
    input_document: "MissingModel",
    output_document: TargetNote,
) -> None:
    await asyncio.sleep(0)


async def _type_checking_only(
    input_document: "Decimal", output_document: "TargetNote"
) -> None:
    await asyncio.sleep(0)


def test_decorator_gives_a_migration_controller() -> None:
    migration = iterative_migration()(_relabel)
    assert isinstance(migration, BaseMigrationController)
    assert migration.batch_size == 10000
    assert migration.models == [SourceNote, TargetNote]


def test_models_list_extra_classes_first_in_given_order() -> None:
    migration = iterative_migration(
        document_models=[AuditNote, ExtraNote], batch_size=5
    )(_relabel)
    assert migration.models == [AuditNote, ExtraNote, SourceNote, TargetNote]
    assert migration.batch_size == 5


def test_object_can_be_called_with_anything_and_does_nothing() -> None:
    migration = iterative_migration()(_relabel)
    assert migration(1, "two", key=3) is None


def test_function_with_self_is_accepted() -> None:
    class Holder:
        @iterative_migration()
        async def go(
            self, input_document: SourceNote, output_document: TargetNote
        ) -> None:
            await asyncio.sleep(0)

    assert Holder.go.models == [SourceNote, TargetNote]


@pytest.mark.parametrize(
    "function, missing",
    [
        (_missing_input, "input_document"),
        (_missing_output, "output_document"),
    ],
)
def test_missing_parameter_is_named_in_the_error(
    function: Any, missing: str
) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration()(function)
    assert missing in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Add the parameter" in caught.value.beanie_hint


@pytest.mark.parametrize(
    "function", [_int_input, _unannotated_input, _no_annotations]
)
def test_annotation_that_is_not_a_document_class_is_refused(
    function: Any,
) -> None:
    with pytest.raises(MigrationAnnotationError, match="Document") as caught:
        iterative_migration()(function)
    assert isinstance(caught.value, MigrationDefinitionError)
    assert caught.value.beanie_hint is not None
    assert "Document class" in caught.value.beanie_hint


def test_bad_annotation_error_is_also_a_type_error() -> None:
    with pytest.raises(TypeError, match="Document"):
        iterative_migration()(_int_input)


def test_text_annotations_are_resolved_to_classes() -> None:
    async def deferred(
        input_document: "SourceNote", output_document: "TargetNote"
    ) -> None:
        await asyncio.sleep(0)

    assert iterative_migration()(deferred).models == [SourceNote, TargetNote]


@pytest.mark.parametrize(
    "function, expected_name",
    [
        (_bad_string_input, "_bad_string_input"),
        (_type_checking_only, "_type_checking_only"),
    ],
)
def test_unknown_text_annotation_names_the_function(
    function: Any, expected_name: str
) -> None:
    with pytest.raises(MigrationAnnotationError) as caught:
        iterative_migration()(function)
    assert expected_name in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "module level" in caught.value.beanie_hint
    assert "TYPE_CHECKING" in caught.value.beanie_hint


def test_plain_function_is_refused_and_named() -> None:
    def not_async(
        input_document: SourceNote, output_document: TargetNote
    ) -> None:
        return None

    plain_fn: Any = not_async
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration()(plain_fn)
    assert "not_async" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "async def" in caught.value.beanie_hint


@pytest.mark.parametrize("size", [1, 2, 10000])
def test_batch_size_from_one_is_accepted(size: int) -> None:
    assert iterative_migration(batch_size=size)(_relabel).batch_size == size


@pytest.mark.parametrize("size", [0, -1, -100, "5", 2.5, None, True, False])
def test_batch_size_must_be_an_integer_from_one(size: Any) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration(batch_size=size)(_relabel)
    assert "batch_size" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "whole number from 1" in caught.value.beanie_hint


@pytest.mark.parametrize("flag", ["yes", 1, 0, None])
def test_run_actions_must_be_a_boolean(flag: Any) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration(run_actions=flag)(_relabel)
    assert "run_actions" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "run_actions=True" in caught.value.beanie_hint
    assert "run_actions=False" in caught.value.beanie_hint
