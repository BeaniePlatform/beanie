"""docs/odm/find.md: the examples of the page, with the results that the page
promises."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import OperatorValueError, QueryError
from beanie.operators import NE, In, Or, RegEx, Text
from tests.support.process import REPOSITORY


class FpCategory(BaseModel):
    name: str


class FpProduct(Document):
    name: str
    price: float
    stock: int = 0
    created: int = 0
    category: FpCategory

    class Settings:
        name = "doc_fp_product"


class FpView(BaseModel):
    name: str
    price: float


@pytest.fixture
async def products(fresh):
    await fresh(FpProduct)
    rows = [
        ("Tony's", 3.0, "Chocolate", 10, 1),
        ("Twix", 4.0, "Candy", 2, 2),
        ("Mars", 8.0, "Chocolate", 1, 3),
        ("Gum", 12.0, "Candy", 4, 4),
    ]
    for name, price, category, stock, created in rows:
        await FpProduct(
            name=name,
            price=price,
            stock=stock,
            created=created,
            category=FpCategory(name=category),
        ).insert()


def names(items):
    return [item.name for item in items]


async def test_get_and_find_one(products):
    tony = await FpProduct.find_one(FpProduct.name == "Tony's")
    assert tony is not None
    assert tony.price == pytest.approx(3.0)
    assert (await FpProduct.get(str(tony.id))).id == tony.id
    assert await FpProduct.find_one(FpProduct.name == "nobody") is None


async def test_find_and_find_many_are_the_same(products):
    query = FpProduct.find(FpProduct.price < 10)
    assert sorted(names(await query.to_list())) == ["Mars", "Tony's", "Twix"]
    assert len(await query.to_list(2)) == 2
    seen = [product.name async for product in query]
    assert sorted(seen) == ["Mars", "Tony's", "Twix"]
    many = await FpProduct.find_many(FpProduct.price < 10).to_list()
    assert sorted(names(many)) == sorted(seen)


async def test_comparisons_and_nested_fields(products):
    found = await FpProduct.find(
        FpProduct.price >= 5, FpProduct.category.name == "Chocolate"
    ).to_list()
    assert names(found) == ["Mars"]


async def test_operators(products):
    found = await FpProduct.find(
        Or(
            In(FpProduct.category.name, ["Candy"]),
            RegEx(FpProduct.name, "^Tony"),
        )
    ).to_list()
    assert sorted(names(found)) == ["Gum", "Tony's", "Twix"]


async def test_a_dict_value_that_looks_like_an_operator_is_refused(products):
    with pytest.raises(OperatorValueError):
        await FpProduct.find_one(FpProduct.name == {"$ne": "x"})
    found = await FpProduct.find_one(NE(FpProduct.name, "Gum"))
    assert found is not None
    assert found.name != "Gum"
    whole = await FpProduct.find_one({"name": {"$ne": "Gum"}})
    assert whole is not None
    assert whole.name != "Gum"


def test_text_inside_or_is_refused_and_beside_conditions_is_accepted(
    products,
):
    inside_or = FpProduct.find(Or(Text("cat"), FpProduct.price < 5))
    with pytest.raises(QueryError):
        inside_or.build_aggregation_pipeline()
    beside = FpProduct.find(Text("cat"), FpProduct.price < 5)
    stages = beside.build_aggregation_pipeline()
    assert "$text" in stages[0]["$match"]


async def test_join_with_and_or_not(products):
    both = await FpProduct.find(
        (FpProduct.price > 1) & (FpProduct.stock < 5)
    ).to_list()
    assert sorted(names(both)) == ["Gum", "Mars", "Twix"]
    either = await FpProduct.find(
        (FpProduct.category.name == "Candy") | ~(FpProduct.price < 5)
    ).to_list()
    assert sorted(names(either)) == ["Gum", "Mars", "Twix"]
    # the page: without parentheses Python reads a > (1 & b) < 5; the
    # `1 & b` with a field is a QueryError (a TypeError too), as is a
    # comparison joined with a field: both say "parentheses"
    with pytest.raises(QueryError, match="parentheses"):
        FpProduct.find(FpProduct.price > 1 & FpProduct.stock < 5)
    with pytest.raises(QueryError, match="parentheses"):
        FpProduct.find((FpProduct.price > 1) & FpProduct.stock)


async def test_a_plain_dictionary_goes_to_mongodb(products):
    found = await FpProduct.find({"price": {"$lt": 10}}).to_list()
    assert len(found) == 3


async def test_a_field_is_a_str_with_its_path(fresh):
    await fresh(FpProduct)
    assert str(FpProduct.category) == "category"
    assert str(FpProduct.category) + ".name" == "category.name"


async def test_criteria_added_by_chaining(products):
    query = FpProduct.find(FpProduct.price < 10).find(
        FpProduct.name == "Tony's"
    )
    assert names(await query.to_list()) == ["Tony's"]


async def test_find_all_takes_limit_and_sort(products):
    found = await FpProduct.find_all(limit=2, sort="-price").to_list()
    assert names(found) == ["Gum", "Mars"]
    assert len(await FpProduct.all(skip=3).to_list()) == 1


async def test_sort_skip_limit(products):
    found = await (
        FpProduct.find(FpProduct.price > 0)
        .sort("-price")
        .skip(1)
        .limit(2)
        .to_list()
    )
    assert names(found) == ["Mars", "Twix"]
    mixed = await (
        FpProduct.find()
        .sort([FpProduct.category.name, -FpProduct.price])
        .to_list()
    )
    assert names(mixed) == ["Gum", "Twix", "Mars", "Tony's"]


@pytest.mark.parametrize("bad", [None, [], [None]])
def test_sort_needs_a_key(products, bad):
    with pytest.raises(QueryError):
        FpProduct.find().sort(bad)


async def test_sort_id_text_is_refused(products):
    with pytest.raises(QueryError):
        FpProduct.find().sort("id")
    found = await FpProduct.find().sort("_id").to_list()
    assert len(found) == 4


async def test_changing_the_sort_of_a_query(products):
    query = FpProduct.find().sort("-created", "name")
    query = query.sort("price")
    with pytest.raises(QueryError, match="already has the field"):
        query.sort("-name")
    assert names(await query.to_list()) == ["Gum", "Mars", "Twix", "Tony's"]
    flipped = query.clear_sort().sort("created", "name")
    assert names(await flipped.to_list()) == ["Tony's", "Twix", "Mars", "Gum"]
    merged = FpProduct.find().sort("-created", "name")
    merged = merged.sort("price", merge=True)
    merged = merged.sort("created", merge=True)
    # name, price, created: `created` is now the weakest key
    assert names(await merged.to_list()) == ["Gum", "Mars", "Tony's", "Twix"]


@pytest.mark.parametrize("bad", [-1, "x", 1.5, True])
def test_skip_and_limit_take_whole_numbers(products, bad):
    with pytest.raises(QueryError):
        FpProduct.find().skip(bad)
    with pytest.raises(QueryError):
        FpProduct.find().limit(bad)


async def test_zero_and_none_clear_skip_and_limit(products):
    query = FpProduct.find().sort("price").skip(2).limit(1)
    assert names(await query.to_list()) == ["Mars"]
    assert len(await query.skip(0).limit(0).to_list()) == 4
    assert len(await query.skip(None).limit(None).to_list()) == 4


async def test_a_query_is_a_description_that_runs_again(products):
    query = FpProduct.find(FpProduct.price > 5).sort("price")
    first = [product async for product in query]
    second = [product async for product in query]
    assert names(first) == names(second) == ["Mars", "Gum"]
    async for _ in query:
        break
    assert names([p async for p in query]) == ["Mars", "Gum"]


async def test_projection_gives_view_instances(products):
    by_argument = await FpProduct.find(
        FpProduct.price > 5, projection_model=FpView
    ).to_list()
    by_call = (
        await FpProduct.find(FpProduct.price > 5).project(FpView).to_list()
    )
    for views in (by_argument, by_call):
        assert all(type(view) is FpView for view in views)
        assert sorted(names(views)) == ["Gum", "Mars"]


async def test_counting_and_checking(products):
    query = FpProduct.find(FpProduct.price > 5)
    assert await query.count() == 2
    assert await query.exists() is True
    assert await FpProduct.find().skip(4).exists() is False
    first = await query.sort("price").first_or_none()
    assert first.name == "Mars"
    assert await query.count() == 2  # the query is not changed
    assert sorted(await FpProduct.find().distinct("category.name")) == [
        "Candy",
        "Chocolate",
    ]
    assert await FpProduct.count() == 4


async def test_a_step_returns_a_new_query(products):
    cheap = FpProduct.find(FpProduct.price < 10).sort("price")

    first = await cheap.limit(2).to_list()
    second = await cheap.to_list()
    assert len(first) == 2
    assert len(second) == 3

    query = FpProduct.find().sort("price")
    query.limit(2)  # the result is dropped: nothing changes
    assert len(await query.to_list()) == 4
    query = query.limit(2)
    assert len(await query.to_list()) == 2


class FpAliased(Document):
    price: int = Field(default=0, alias="pr")

    class Settings:
        name = "doc_fp_aliased"


async def test_a_dict_filter_uses_stored_names(fresh):
    # decision of Roman 2026-12-04, question 775 C (BEANI-2182)
    await fresh(FpAliased)
    await FpAliased.insert_one(FpAliased(pr=5))
    assert await FpAliased.find({"price": 5}).to_list() == []
    assert await FpAliased.find({"zzz": 5}).to_list() == []
    assert len(await FpAliased.find({"pr": 5}).to_list()) == 1
    assert len(await FpAliased.find(FpAliased.price == 5).to_list()) == 1


async def test_see_what_a_query_sends(products):
    path = REPOSITORY / "docs" / "odm" / "find.md"
    page = path.read_text(encoding="utf-8")
    section = page.split("## See what a query sends")[1].split("## Options")[0]
    for name in ("to_pipeline()", "explain()", "verbosity", "QueryError"):
        assert name in section
    query = FpProduct.find(FpProduct.price < 10).sort("-price")
    assert 'query = Product.find(Product.price < 10).sort("-price")' in section
    stages = query.to_pipeline()
    assert stages[:2] == [
        {"$match": {"price": {"$lt": 10}}},
        {"$sort": {"price": -1}},
    ]
    assert next(iter(stages[2])) == "$project"
    assert len(stages) == 3
    plan = await query.explain()
    assert "winningPlan" in plan["queryPlanner"]
    stats = await query.explain("executionStats")
    assert stats["executionStats"]["nReturned"] == 3
    with pytest.raises(QueryError):
        await query.explain("everything")


async def test_raw_documents_and_on_error_collect_examples(products):
    from beanie.queries import OnError, ReadResult, RowError

    path = REPOSITORY / "docs" / "odm" / "find.md"
    page = path.read_text(encoding="utf-8")
    assert "## Raw documents" in page
    assert "## Handling broken stored rows" in page

    raw_rows = (
        await FpProduct.find(FpProduct.price > 5)
        .sort("-price")
        .raw()
        .to_list()
    )
    assert [type(r) for r in raw_rows] == [dict, dict]
    assert [r["name"] for r in raw_rows] == ["Gum", "Mars"]

    names_only = (
        await FpProduct.find(FpProduct.price > 5)
        .sort("name")
        .raw({"name": 1, "_id": 0})
        .to_list()
    )
    assert names_only == [{"name": "Gum"}, {"name": "Mars"}]

    raw_one = await FpProduct.find_one(FpProduct.name == "Tony's").raw()
    assert isinstance(raw_one, dict)
    assert raw_one["name"] == "Tony's"

    await FpProduct.get_pymongo_collection().insert_one(
        {"name": "Broken", "price": "bad-price", "category": {"name": "Candy"}}
    )
    result = await FpProduct.find(on_error=OnError.COLLECT).to_list()
    assert isinstance(result, ReadResult)
    assert len(result.documents) == 4
    assert len(result.errors) == 1
    assert isinstance(result.errors[0], RowError)
    inspected = await FpProduct.find_one({"_id": result.errors[0].id}).raw()
    assert inspected is not None
    assert inspected["price"] == "bad-price"
