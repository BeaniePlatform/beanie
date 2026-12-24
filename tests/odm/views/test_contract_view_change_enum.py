"""Contract tests for ViewChange enum, on_view_change validation, and
recreate_views alias handling."""

import logging
import warnings

import pytest

from beanie import Document, View, ViewConfig
from beanie.documents import ViewChange
from beanie.exceptions import InitError, ViewChangedError
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.contract

VIEW_NAME = "catalog_premium_view"


class CatalogItem(Document):
    price: int


def make_catalog_view(minimum: int) -> type[View]:
    class CatalogView(View):
        price: int

        beanie_config = ViewConfig(
            name=VIEW_NAME,
            source=CatalogItem,
            pipeline=[{"$match": {"price": {"$gt": minimum}}}],
        )

    return CatalogView


@pytest.fixture
async def seeded_database():
    async with scratch_database("view_change_enum") as database:
        await init_on(database, CatalogItem)
        await CatalogItem.insert_many(
            [CatalogItem(price=amount) for amount in range(10)]
        )
        await init_on(database, CatalogItem, make_catalog_view(5))
        yield database


async def _row_count(view: type[View]) -> int:
    return len(await view.find_all().to_list())


def test_view_change_enum_members_and_string_spellings() -> None:
    assert [member.value for member in ViewChange] == [
        "raise",
        "recreate",
        "warn",
    ]
    assert ViewChange.RAISE == "raise"
    assert ViewChange.RECREATE == "recreate"
    assert ViewChange.WARN == "warn"
    assert ViewChange("raise") is ViewChange.RAISE
    assert ViewChange("recreate") is ViewChange.RECREATE
    assert ViewChange("warn") is ViewChange.WARN


async def test_default_on_view_change_raises_with_enum_and_hint(
    seeded_database,
) -> None:
    with pytest.raises(ViewChangedError) as caught:
        await init_on(seeded_database, CatalogItem, make_catalog_view(2))

    message = str(caught.value)
    assert "ViewChange.RECREATE" in message
    assert "ViewChange.WARN" in message
    assert caught.value.beanie_hint
    assert "ViewChange.RECREATE" in caught.value.beanie_hint


@pytest.mark.parametrize("mode", [ViewChange.RAISE, "raise"])
async def test_raise_mode_refuses_changed_view(
    seeded_database, mode: ViewChange | str
) -> None:
    with pytest.raises(ViewChangedError) as caught:
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(2),
            on_view_change=mode,
        )

    assert VIEW_NAME in str(caught.value)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("mode", [ViewChange.RECREATE, "recreate"])
async def test_recreate_mode_rebuilds_view(
    seeded_database, mode: ViewChange | str
) -> None:
    changed = make_catalog_view(2)
    await init_on(
        seeded_database,
        CatalogItem,
        changed,
        on_view_change=mode,
    )
    assert await _row_count(changed) == 7


@pytest.mark.parametrize("mode", [ViewChange.WARN, "warn"])
async def test_warn_mode_logs_and_keeps_old_view(
    seeded_database, caplog: pytest.LogCaptureFixture, mode: ViewChange | str
) -> None:
    changed = make_catalog_view(2)
    with caplog.at_level(logging.WARNING):
        await init_on(
            seeded_database,
            CatalogItem,
            changed,
            on_view_change=mode,
        )

    assert any(VIEW_NAME in record.getMessage() for record in caplog.records)
    assert await _row_count(changed) == 4


@pytest.mark.parametrize("bad_mode", ["explode", "", "RAISE", None])
async def test_invalid_on_view_change_raises_init_error_with_hint(
    seeded_database, bad_mode: object
) -> None:
    with pytest.raises(InitError) as caught:
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            on_view_change=bad_mode,
        )

    message = str(caught.value)
    assert "ViewChange" in message
    assert "recreate" in message
    assert repr(bad_mode) in message
    assert caught.value.beanie_hint
    assert "ViewChange.RECREATE" in caught.value.beanie_hint


async def test_recreate_views_true_warns_and_recreates(
    seeded_database,
) -> None:
    changed = make_catalog_view(2)
    with pytest.warns(DeprecationWarning, match="on_view_change"):
        await init_on(
            seeded_database,
            CatalogItem,
            changed,
            recreate_views=True,
        )
    assert await _row_count(changed) == 7


async def test_recreate_views_false_is_quiet(seeded_database) -> None:
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            recreate_views=False,
        )
    assert recorded == []


async def test_recreate_views_true_with_recreate_mode_warns_and_succeeds(
    seeded_database,
) -> None:
    with pytest.warns(DeprecationWarning, match="recreate_views"):
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            recreate_views=True,
            on_view_change=ViewChange.RECREATE,
        )


async def test_recreate_views_true_with_warn_mode_raises_init_error_with_hint(
    seeded_database,
) -> None:
    with pytest.raises(InitError, match="recreate_views") as caught:
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            recreate_views=True,
            on_view_change=ViewChange.WARN,
        )

    assert caught.value.beanie_hint
    assert "on_view_change" in caught.value.beanie_hint


@pytest.mark.parametrize("mode", [ViewChange.RAISE, "raise"])
async def test_recreate_views_true_with_raise_mode_raises_init_error_with_hint(
    seeded_database, mode: ViewChange | str
) -> None:
    with pytest.raises(InitError, match="recreate_views") as caught:
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            recreate_views=True,
            on_view_change=mode,
        )

    assert "raise" in str(caught.value)
    assert caught.value.beanie_hint
    assert "on_view_change" in caught.value.beanie_hint


async def test_recreate_views_never_drops_plain_collection(
    seeded_database,
) -> None:
    await seeded_database.drop_collection(VIEW_NAME)
    await seeded_database[VIEW_NAME].insert_one({"price": 100})

    with (
        pytest.warns(DeprecationWarning, match="recreate_views"),
        pytest.raises(ViewChangedError, match="not a view") as caught,
    ):
        await init_on(
            seeded_database,
            CatalogItem,
            make_catalog_view(5),
            recreate_views=True,
        )

    assert caught.value.beanie_hint
    assert await seeded_database[VIEW_NAME].count_documents({}) == 1
