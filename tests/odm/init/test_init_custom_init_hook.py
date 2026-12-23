"""docs/odm/init.md "`custom_init`: a hook for one class": an async classmethod
that `init_beanie` awaits once, after the class is set up. Anything else with
this name is a `ModelError` that says how to write it."""

import pytest

from beanie import Document, View, init_beanie
from beanie.exceptions import ModelError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Account(Document):
    title: str = ""

    @classmethod
    async def custom_init(cls) -> None:
        CALLS.append(cls.__name__)


class Plain(Document):
    title: str = ""


class AccountView(View):
    title: str = ""

    class Settings:
        source = Plain
        pipeline = []

    @classmethod
    async def custom_init(cls) -> None:
        CALLS.append(cls.__name__)


class SyncHook(Document):
    title: str = ""

    @classmethod
    def custom_init(cls) -> None:
        return None


class InstanceHook(Document):
    title: str = ""

    async def custom_init(cls) -> None:
        return None


class StaticHook(Document):
    title: str = ""

    @staticmethod
    async def custom_init() -> None:
        return None


@pytest.fixture(autouse=True)
def calls() -> None:
    CALLS.clear()


@pytest.fixture
async def database():
    async with scratch_database("hook") as database:
        yield database


async def test_the_hook_is_awaited_once_for_a_document_and_a_view(database):
    await init_beanie(
        database=database, document_models=[Account, Plain, AccountView]
    )

    assert sorted(CALLS) == ["Account", "AccountView"]


async def test_a_class_without_the_hook_runs_the_default_that_does_nothing(
    database,
):
    await init_beanie(database=database, document_models=[Plain])

    assert CALLS == []
    assert await Plain.custom_init() is None
    assert await View.custom_init() is None


@pytest.mark.parametrize(
    "model",
    [SyncHook, InstanceHook, StaticHook],
    ids=lambda hooked: hooked.__name__,
)
async def test_a_hook_that_is_not_an_async_classmethod_is_a_model_error(
    database, model: type[Document]
):
    with pytest.raises(ModelError) as caught:
        await init_beanie(database=database, document_models=[model])

    assert "custom_init must be an async classmethod" in str(caught.value)
    assert model.__name__ in str(caught.value)
    assert "async def custom_init(cls)" in caught.value.beanie_hint
