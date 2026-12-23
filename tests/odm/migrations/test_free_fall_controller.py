"""Unit tests for `free_fall_migration` and `BaseMigrationController`."""

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import MigrationDefinitionError
from beanie.migrations._controllers._base import BaseMigrationController
from beanie.migrations._controllers._free_fall import free_fall_migration

pytestmark = pytest.mark.unit


class SampleNote(Document):
    total: int = 0


class SecondaryNote(Document):
    label: str = ""


class PlainPayload(BaseModel):
    label: str = ""


async def test_the_function_gets_the_session_and_runs_once() -> None:
    calls: list[object] = []

    async def function(session: Any) -> None:
        await asyncio.sleep(0)
        calls.append(session)

    controller = free_fall_migration([SampleNote])(function)
    marker = object()
    await controller.run(marker)
    assert calls == [marker]
    assert controller.models == [SampleNote]
    assert controller.function is function


async def test_a_self_argument_is_given_none() -> None:
    seen: list[tuple[Any, Any]] = []

    async def method(self: Any, session: Any) -> None:
        await asyncio.sleep(0)
        seen.append((self, session))

    await free_fall_migration([])(method).run("session_token")
    assert seen == [(None, "session_token")]


def test_the_controller_is_not_meant_to_be_called() -> None:
    async def function(session: Any) -> None:
        await asyncio.sleep(0)

    assert free_fall_migration([])(function)() is None


def test_the_base_controller_needs_run_and_models() -> None:
    with pytest.raises(TypeError, match="abstract"):
        BaseMigrationController(lambda: None)

    class HalfController(BaseMigrationController):
        async def run(self, session: Any) -> None:
            await asyncio.sleep(0)

    with pytest.raises(TypeError, match="models"):
        HalfController(lambda: None)


def test_a_complete_controller_keeps_its_function() -> None:
    class WholeController(BaseMigrationController):
        async def run(self, session: Any) -> None:
            await asyncio.sleep(0)

        @property
        def models(self) -> list[type[Document]]:
            return []

    function = object()
    assert WholeController(function).function is function


def test_free_fall_migration_reuses_one_module_level_controller_class() -> (
    None
):
    async def first_fn(session: Any) -> None:
        await asyncio.sleep(0)

    async def second_fn(session: Any) -> None:
        await asyncio.sleep(0)

    first = free_fall_migration([SampleNote])(first_fn)
    second = free_fall_migration([SecondaryNote])(second_fn)

    assert isinstance(first, BaseMigrationController)
    assert type(first) is type(second)
    assert "<locals>" not in type(first).__qualname__
    assert first.models == [SampleNote]
    assert second.models == [SecondaryNote]


def test_free_fall_migration_refuses_non_async_function_at_decoration_time() -> (
    None
):
    def sync_step(session: Any) -> None:
        return None

    with pytest.raises(MigrationDefinitionError) as caught:
        free_fall_migration([SampleNote])(sync_step)

    assert "sync_step" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "async def" in caught.value.beanie_hint


@pytest.mark.parametrize(
    "bad_models",
    [
        [int],
        [PlainPayload],
        ["SampleNote"],
        [None],
        [SampleNote()],
        [SampleNote, PlainPayload],
    ],
)
def test_free_fall_migration_refuses_non_document_models_at_decoration_time(
    bad_models: Any,
) -> None:
    async def step(session: Any) -> None:
        await asyncio.sleep(0)

    with pytest.raises(MigrationDefinitionError) as caught:
        free_fall_migration(bad_models)(step)

    assert "Document" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Document" in caught.value.beanie_hint


@pytest.mark.parametrize("bad_container", [SampleNote, "SampleNote", 123])
def test_free_fall_migration_refuses_non_sequence_document_models(
    bad_container: Any,
) -> None:
    async def step(session: Any) -> None:
        await asyncio.sleep(0)

    with pytest.raises(MigrationDefinitionError) as caught:
        free_fall_migration(bad_container)(step)

    assert "document_models" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "document_models=" in caught.value.beanie_hint
