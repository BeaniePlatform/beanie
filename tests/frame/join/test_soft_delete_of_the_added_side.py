"""`join`, `lookup` and `concat` of a model with soft delete leave the rows
marked as deleted out of the added side, like a link and `find()` do;
`with_deleted=True` brings them back (docs/frame/join.md "Soft delete",
docs/frame/index.md "Soft delete", docs/frame/reshape.md "concat")."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import PydanticObjectId
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftSupplier(Document):
    name: str

    class Settings:
        use_soft_delete = True


class PlainSupplier(Document):
    name: str


class Product(Document):
    name: str
    supplier_id: PydanticObjectId | None = None


@pytest.fixture
async def shop():
    async with init(SoftSupplier, PlainSupplier, Product) as database:
        live = await SoftSupplier(name="live").insert()
        gone = await SoftSupplier(name="gone").insert()
        await gone.delete()
        await Product(name="a", supplier_id=live.id).insert()
        await Product(name="b", supplier_id=gone.id).insert()
        await PlainSupplier(name="p").insert()
        yield database


def products():
    return Product.find().frame()


def by_name(rows):
    return {row["name"]: row for row in rows}


async def test_a_left_join_leaves_a_deleted_row_of_the_right_side_out(shop):
    rows = by_name(
        await products()
        .join(SoftSupplier, left_on="supplier_id", how="left")
        .to_list()
    )
    assert rows["a"]["softsupplier"]["name"] == "live"
    assert "softsupplier" not in rows["b"]


async def test_an_inner_join_drops_the_row_whose_match_is_deleted(shop):
    rows = await products().join(SoftSupplier, left_on="supplier_id").to_list()
    assert [row["name"] for row in rows] == ["a"]


async def test_with_deleted_brings_the_marked_row_back_in_a_join(shop):
    rows = by_name(
        await products()
        .join(
            SoftSupplier, left_on="supplier_id", how="left", with_deleted=True
        )
        .to_list()
    )
    assert rows["b"]["softsupplier"]["name"] == "gone"
    assert rows["b"]["softsupplier"]["_deleted_at"] is not None


async def test_a_lookup_leaves_a_deleted_row_out_and_with_deleted_keeps_it(
    shop,
):
    plain = by_name(
        await products().lookup(SoftSupplier, left_on="supplier_id").to_list()
    )
    assert plain["b"]["softsupplier"] == []
    assert [x["name"] for x in plain["a"]["softsupplier"]] == ["live"]
    wide = by_name(
        await products()
        .lookup(SoftSupplier, left_on="supplier_id", with_deleted=True)
        .to_list()
    )
    assert [x["name"] for x in wide["b"]["softsupplier"]] == ["gone"]


async def test_a_concat_of_a_model_leaves_the_deleted_rows_out(shop):
    def names(rows):
        return sorted(r["name"] for r in rows)

    rows = await (
        PlainSupplier.find()
        .frame()
        .select("name")
        .concat(SoftSupplier)
        .to_list()
    )
    assert names(rows) == ["live", "p"]
    wide = await (
        PlainSupplier.find()
        .frame()
        .select("name")
        .concat(SoftSupplier, with_deleted=True)
        .to_list()
    )
    assert names(wide) == ["gone", "live", "p"]


def test_the_pipeline_shows_the_filter_of_the_right_side(shop):
    built = products().join(SoftSupplier, left_on="supplier_id", how="left")
    lookup = built.get_aggregation_pipeline()[0]["$lookup"]
    assert lookup["pipeline"] == [{"$match": {"_deleted_at": None}}]
    wide = products().join(
        SoftSupplier, left_on="supplier_id", how="left", with_deleted=True
    )
    assert "pipeline" not in wide.get_aggregation_pipeline()[0]["$lookup"]


def test_a_model_without_soft_delete_gets_no_filter(shop):
    built = products().join(PlainSupplier, left_on="supplier_id", how="left")
    assert "pipeline" not in built.get_aggregation_pipeline()[0]["$lookup"]
    concat = PlainSupplier.find().frame().concat(Product)
    assert concat.get_aggregation_pipeline()[-1] == {
        "$unionWith": Product.beanie_model.collection_name
    }


async def test_a_collection_by_name_is_not_filtered(shop):
    rows = await (
        PlainSupplier.find()
        .frame()
        .select("name")
        .concat(SoftSupplier.beanie_model.collection_name)
        .select("name")
        .to_list()
    )
    assert sorted(r["name"] for r in rows) == ["gone", "live", "p"]


def test_with_deleted_on_a_collection_by_name_is_refused(shop):
    with pytest.raises(QueryError, match="with_deleted"):
        PlainSupplier.find().frame().concat(
            SoftSupplier.beanie_model.collection_name, with_deleted=True
        )


def test_with_deleted_on_a_model_without_soft_delete_is_refused(shop):
    with pytest.raises(QueryError, match="soft delete"):
        products().join(
            PlainSupplier, left_on="supplier_id", with_deleted=True
        )


async def test_a_concat_of_a_frame_adds_its_rows_and_refuses_with_deleted(
    shop,
):
    other = SoftSupplier.find(with_deleted=True).frame().select("name")
    rows = (
        await PlainSupplier.find()
        .frame()
        .select("name")
        .concat(other)
        .to_list()
    )
    assert sorted(r["name"] for r in rows) == ["gone", "live", "p"]
    with pytest.raises(
        QueryError,
        match="a Frame brings its own filters, so state them on that Frame",
    ):
        PlainSupplier.find().frame().concat(other, with_deleted=True)


def test_with_deleted_on_a_model_with_soft_delete_is_accepted_by_a_concat(
    shop,
):
    built = (
        PlainSupplier.find().frame().concat(SoftSupplier, with_deleted=True)
    )
    assert built.get_aggregation_pipeline()[-1] == {
        "$unionWith": SoftSupplier.beanie_model.collection_name
    }


def test_a_concat_of_a_frame_with_deleted_names_the_frame(shop):
    with pytest.raises(QueryError, match="Frame") as caught:
        Product.find().frame().concat(
            SoftSupplier.find().frame(), with_deleted=True
        )
    assert "object at 0x" not in str(caught.value)
