"""Unit tests guarding `@iterative_migration` against bare usage without `()`."""

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations import iterative_migration
from beanie.migrations._controllers._base import BaseMigrationController
from beanie.migrations._controllers._iterative import IterativeMigration

pytestmark = pytest.mark.unit


class LegacyNote(Document):
    label: str = ""


class UpdatedNote(Document):
    title: str = ""


class CompanionNote(Document):
    priority: int = 0


class PlainRecord(BaseModel):
    label: str = ""


def _assert_bare_decorator_error(
    exc: MigrationDefinitionError, func_name: str
) -> None:
    message = str(exc)
    assert "iterative_migration" in message
    assert func_name in message
    assert exc.beanie_hint is not None
    assert "@iterative_migration()" in exc.beanie_hint
    assert "parentheses" in exc.beanie_hint.lower()


def test_bare_iterative_migration_on_method_raises_at_decoration_time() -> (
    None
):
    bare_decorator: Any = iterative_migration

    with pytest.raises(MigrationDefinitionError) as caught:

        class Forward:
            @bare_decorator
            async def rename(
                self,
                input_document: LegacyNote,
                output_document: UpdatedNote,
            ) -> None:
                await asyncio.sleep(0)
                output_document.title = input_document.label

    _assert_bare_decorator_error(caught.value, "rename")


def test_bare_iterative_migration_on_function_raises_at_decoration_time() -> (
    None
):
    bare_decorator: Any = iterative_migration

    with pytest.raises(MigrationDefinitionError) as caught:

        @bare_decorator
        async def rename(
            input_document: LegacyNote,
            output_document: UpdatedNote,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.label

    _assert_bare_decorator_error(caught.value, "rename")


def test_bare_iterative_migration_on_sync_function_raises_at_decoration_time() -> (
    None
):
    bare_decorator: Any = iterative_migration

    with pytest.raises(MigrationDefinitionError) as caught:

        @bare_decorator
        def rename(
            input_document: LegacyNote,
            output_document: UpdatedNote,
        ) -> None:
            output_document.title = input_document.label

    _assert_bare_decorator_error(caught.value, "rename")


@pytest.mark.parametrize(
    "bad_container",
    [LegacyNote, "LegacyNote", b"LegacyNote", {LegacyNote}, 123],
    ids=["document_class", "str", "bytes", "set", "int"],
)
def test_iterative_migration_refuses_non_sequence_document_models(
    bad_container: Any,
) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration(bad_container)

    assert "document_models" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "document_models=" in caught.value.beanie_hint

    with pytest.raises(MigrationDefinitionError) as kw_caught:
        iterative_migration(document_models=bad_container)

    assert "document_models" in str(kw_caught.value)
    assert kw_caught.value.beanie_hint is not None
    assert "document_models=" in kw_caught.value.beanie_hint


@pytest.mark.parametrize(
    "bad_models",
    [
        [int],
        [PlainRecord],
        ["LegacyNote"],
        [None],
        [LegacyNote()],
        [LegacyNote, PlainRecord],
    ],
    ids=[
        "builtin_type",
        "pydantic_model",
        "string",
        "none",
        "document_instance",
        "mixed_valid_and_invalid",
    ],
)
def test_iterative_migration_refuses_non_document_items_in_document_models(
    bad_models: Any,
) -> None:
    with pytest.raises(MigrationDefinitionError) as caught:
        iterative_migration(bad_models)

    assert "Document" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Document" in caught.value.beanie_hint

    with pytest.raises(MigrationDefinitionError) as kw_caught:
        iterative_migration(document_models=bad_models)

    assert "Document" in str(kw_caught.value)
    assert kw_caught.value.beanie_hint is not None
    assert "Document" in kw_caught.value.beanie_hint


def test_iterative_migration_with_parentheses_and_options_still_works() -> (
    None
):
    class Forward:
        @iterative_migration()
        async def default_step(
            self,
            input_document: LegacyNote,
            output_document: UpdatedNote,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.label

        @iterative_migration(batch_size=25)
        async def batched_step(
            self,
            input_document: LegacyNote,
            output_document: UpdatedNote,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.label

        @iterative_migration(
            document_models=[CompanionNote],
            batch_size=10,
            run_actions=False,
        )
        async def explicit_step(
            self,
            input_document: LegacyNote,
            output_document: UpdatedNote,
        ) -> None:
            await asyncio.sleep(0)
            output_document.title = input_document.label

    assert isinstance(Forward.default_step, IterativeMigration)
    assert isinstance(Forward.default_step, BaseMigrationController)
    assert Forward.default_step.batch_size == 10000
    assert tuple(Forward.default_step.models) == (LegacyNote, UpdatedNote)

    assert isinstance(Forward.batched_step, IterativeMigration)
    assert Forward.batched_step.batch_size == 25
    assert tuple(Forward.batched_step.models) == (LegacyNote, UpdatedNote)

    assert isinstance(Forward.explicit_step, IterativeMigration)
    assert Forward.explicit_step.batch_size == 10
    assert Forward.explicit_step.run_actions is False
    assert tuple(Forward.explicit_step.models) == (
        CompanionNote,
        LegacyNote,
        UpdatedNote,
    )
