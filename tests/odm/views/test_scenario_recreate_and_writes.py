"""Scenario tests for view pipeline evolution (on_view_change RAISE vs
RECREATE) and read-only write/delete refusal on Views (odm-core.md ODM-46)."""

import pytest

from beanie import Document, View
from beanie.documents import ViewChange
from beanie.exceptions import NotSupportedError, ViewChangedError
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.scenario


class Product(Document):
    title: str
    price: int


class NarrowProductView(View):
    title: str
    price: int

    class Settings:
        name = "scenario_product_view"
        source = Product
        pipeline = [{"$match": {"price": {"$lt": 10}}}]


class WideProductView(View):
    title: str
    price: int

    class Settings:
        name = "scenario_product_view"
        source = Product
        pipeline = [{"$match": {"price": {"$lt": 20}}}]


async def test_view_pipeline_update_recreate_and_read_only_refusal() -> None:
    async with scratch_database("odm_view_recreate") as database:
        await init_on(database, Product, NarrowProductView)
        await Product.insert_many(
            [
                Product(title="cheap", price=5),
                Product(title="medium", price=15),
                Product(title="expensive", price=25),
            ]
        )

        initial = await NarrowProductView.find_all().to_list()
        assert [row.title for row in initial] == ["cheap"]

        with pytest.raises(ViewChangedError) as caught:
            await init_on(
                database,
                Product,
                WideProductView,
                on_view_change=ViewChange.RAISE,
            )
        assert "scenario_product_view" in str(caught.value)
        assert "ViewChange.RECREATE" in caught.value.beanie_hint

        await init_on(
            database,
            Product,
            WideProductView,
            on_view_change=ViewChange.RECREATE,
        )
        updated = await WideProductView.find_all().sort("price").to_list()
        assert [row.title for row in updated] == ["cheap", "medium"]

        with pytest.raises(NotSupportedError) as update_err:
            await WideProductView.find().update({"$set": {"price": 1}})
        assert "WideProductView is a view" in str(update_err.value)
        assert "update is not allowed" in str(update_err.value)
        assert "Write to the source collection" in update_err.value.beanie_hint
        assert "WideProductView.find()" in update_err.value.beanie_hint

        with pytest.raises(NotSupportedError) as delete_err:
            await WideProductView.find().delete()
        assert "WideProductView is a view" in str(delete_err.value)
        assert "delete is not allowed" in str(delete_err.value)
        assert "Write to the source collection" in delete_err.value.beanie_hint
        assert "WideProductView.find()" in delete_err.value.beanie_hint
