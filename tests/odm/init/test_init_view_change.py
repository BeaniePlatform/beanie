"""docs/odm/init.md "Views": a view in the database that is not the one the
class declares raises `ViewChangedError`; `on_view_change` chooses what to do
instead. `recreate_views=True` is the old name of `ViewChange.RECREATE`."""

import logging

import pytest

from beanie import Document, View, init_beanie
from beanie.documents import ViewChange
from beanie.exceptions import InitError, ViewChangedError
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

VIEW = "view_change_expensive"


class Product(Document):
    price: int


def make_view(minimum: int) -> type[View]:
    class Expensive(View):
        price: int

        class Settings:
            name = VIEW
            source = Product
            pipeline = [{"$match": {"price": {"$gt": minimum}}}]

    return Expensive


@pytest.fixture
async def database():
    async with scratch_database("view_change") as database:
        await init_beanie(database=database, document_models=[Product])
        await Product.insert_many(
            [Product(price=amount) for amount in range(10)]
        )
        await init_beanie(
            database=database, document_models=[Product, make_view(5)]
        )
        yield database


async def count(view: type[View]) -> int:
    return len(await view.find_all().to_list())


@pytest.mark.parametrize("choice", [ViewChange.RAISE, "raise"])
async def test_raise_refuses_a_changed_view(database, choice):
    with pytest.raises(ViewChangedError):
        await init_beanie(
            database=database,
            document_models=[Product, make_view(2)],
            on_view_change=choice,
        )


async def test_a_changed_view_is_an_error_that_names_the_way_out_by_default(
    database,
):
    with pytest.raises(ViewChangedError) as caught:
        await init_beanie(
            database=database, document_models=[Product, make_view(2)]
        )

    assert f"the view '{VIEW}' is not as declared" in str(caught.value)
    assert "on_view_change=ViewChange.RECREATE" in str(caught.value)
    assert "on_view_change=ViewChange.WARN" in str(caught.value)
    assert "on_view_change=ViewChange.RECREATE" in caught.value.beanie_hint


@pytest.mark.parametrize("choice", [ViewChange.RECREATE, "recreate"])
async def test_recreate_builds_the_view_again(database, choice):
    changed = make_view(2)

    await init_beanie(
        database=database,
        document_models=[Product, changed],
        on_view_change=choice,
    )

    assert await count(changed) == 7


@pytest.mark.parametrize("choice", [ViewChange.WARN, "warn"])
async def test_warn_logs_and_keeps_the_old_view(database, caplog, choice):
    changed = make_view(2)

    with caplog.at_level(logging.WARNING):
        await init_beanie(
            database=database,
            document_models=[Product, changed],
            on_view_change=choice,
        )

    assert any(VIEW in record.getMessage() for record in caplog.records)
    assert "not as declared" in caplog.text
    assert await count(changed) == 4


@pytest.mark.parametrize("choice", ["explode", "", "RAISE", None])
async def test_an_unknown_choice_names_the_members(database, choice):
    with pytest.raises(InitError) as caught:
        await init_beanie(
            database=database,
            document_models=[Product, make_view(5)],
            on_view_change=choice,
        )

    assert str(caught.value) == (
        "on_view_change must be a ViewChange member or one of "
        f"'raise', 'recreate', 'warn', got {choice!r}"
    )


async def test_recreate_views_is_the_old_name_and_warns(database):
    changed = make_view(2)

    with pytest.warns(DeprecationWarning, match="on_view_change"):
        await init_beanie(
            database=database,
            document_models=[Product, changed],
            recreate_views=True,
        )

    assert await count(changed) == 7


async def test_recreate_views_false_is_quiet(database):
    await init_beanie(
        database=database,
        document_models=[Product, make_view(5)],
        recreate_views=False,
    )


async def test_recreate_views_with_the_same_choice_is_fine(database):
    with pytest.warns(DeprecationWarning, match="recreate_views"):
        await init_beanie(
            database=database,
            document_models=[Product, make_view(5)],
            recreate_views=True,
            on_view_change=ViewChange.RECREATE,
        )


async def test_recreate_views_against_another_choice_is_refused(database):
    with pytest.raises(InitError, match="recreate_views"):
        await init_beanie(
            database=database,
            document_models=[Product, make_view(5)],
            recreate_views=True,
            on_view_change=ViewChange.WARN,
        )


async def test_recreate_views_never_drops_a_plain_collection(database):
    await database.drop_collection(VIEW)
    await database[VIEW].insert_one({"price": 100})

    with (
        pytest.warns(DeprecationWarning, match="recreate_views"),
        pytest.raises(ViewChangedError, match="not a view"),
    ):
        await init_beanie(
            database=database,
            document_models=[Product, make_view(5)],
            recreate_views=True,
        )

    assert await database[VIEW].count_documents({}) == 1
