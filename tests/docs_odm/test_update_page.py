"""docs/odm/update.md: the examples of the page (the parts that do not depend
on the Update actions, which are being changed in #826), with the results
that the page promises."""

import pytest

from beanie import Document
from beanie.exceptions import StateManagementOffError
from beanie.operators import Inc, Pull, Push, Set
from beanie.queries import UpdateResponse


class UpProduct(Document):
    name: str
    price: float = 0
    stock: int = 0
    tags: list[str] = []

    class Settings:
        name = "doc_up_product"


class UpTracked(Document):
    name: str
    price: float = 0

    class Settings:
        name = "doc_up_tracked"
        use_state_management = True


@pytest.fixture
async def world(fresh):
    db = await fresh(UpProduct, UpTracked)
    await UpProduct(name="Tony's", price=5, stock=3).insert()
    await UpProduct(name="Milka", price=4, stock=0).insert()
    return db


async def stored(world, name):
    return await world["doc_up_product"].find_one({"name": name})


async def test_save_writes_the_whole_document_and_inserts_a_new_one(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    product.price = 6.5
    await product.save()
    assert (await stored(world, "Tony's"))["price"] == pytest.approx(6.5)
    fresh_one = UpProduct(name="New", price=1)
    await fresh_one.save()
    assert fresh_one.id is not None
    assert (await stored(world, "New"))["price"] == pytest.approx(1)


async def test_replace_never_inserts(world):
    with pytest.raises(ValueError, match=r"\w"):
        await UpProduct(name="New").replace()
    assert await stored(world, "New") is None


async def test_save_changes_needs_state_management(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    with pytest.raises(StateManagementOffError):
        await product.save_changes()
    tracked = await UpTracked(name="t", price=1).insert()
    tracked.price = 2
    await tracked.save_changes()
    assert (await UpTracked.get(tracked.id)).price == pytest.approx(2)


async def test_set_and_inc_change_the_database_and_the_object(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    returned = await product.set({UpProduct.price: 6.5})
    assert returned is product
    await product.inc({UpProduct.stock: 2})
    assert product.price == pytest.approx(6.5)
    assert product.stock == 5
    row = await stored(world, "Tony's")
    assert row["price"] == pytest.approx(6.5)
    assert row["stock"] == 5


async def test_update_with_several_operators(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    await product.update(Push({UpProduct.tags: "new"}))
    await product.update(Set({UpProduct.price: 1}), Inc({UpProduct.stock: 1}))
    row = await stored(world, "Tony's")
    assert row["tags"] == ["new"]
    assert row["price"] == pytest.approx(1)
    assert row["stock"] == 4
    await product.update(Pull({UpProduct.tags: "new"}))
    assert (await stored(world, "Tony's"))["tags"] == []


async def test_a_plain_dictionary_is_an_update(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    await product.update({"$set": {"price": 5.5}})
    assert (await stored(world, "Tony's"))["price"] == pytest.approx(5.5)


async def test_update_on_a_query_changes_every_match(world):
    result = await UpProduct.find(UpProduct.stock > 0).update(
        Set({UpProduct.price: 0.5})
    )
    assert result.modified_count == 1
    assert (await stored(world, "Tony's"))["price"] == pytest.approx(0.5)
    assert (await stored(world, "Milka"))["price"] == pytest.approx(4)


async def test_update_all_changes_every_document(world):
    await UpProduct.update_all(Inc({UpProduct.stock: 100}))
    assert (await stored(world, "Tony's"))["stock"] == 103
    assert (await stored(world, "Milka"))["stock"] == 100


async def test_find_one_update_changes_the_first_match_only(world):
    await UpProduct(name="Tony's", price=9).insert()
    result = await UpProduct.find_one(UpProduct.name == "Tony's").update(
        Inc({UpProduct.stock: 1})
    )
    assert result.modified_count == 1
    stocks = [
        row["stock"]
        for row in await world["doc_up_product"]
        .find({"name": "Tony's"})
        .to_list()
    ]
    assert sorted(stocks) == [0, 4]


async def test_response_type_gives_the_document_before_or_after(world):
    query = UpProduct.find_one(UpProduct.name == "Tony's")
    new = await query.update(
        Inc({UpProduct.stock: 1}),
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    assert new.stock == 4
    old = await query.update(
        Inc({UpProduct.stock: 1}),
        response_type=UpdateResponse.OLD_DOCUMENT,
    )
    assert old.stock == 4
    assert (await stored(world, "Tony's"))["stock"] == 5


async def test_the_last_of_two_sets_of_the_same_field_wins(world):
    product = await UpProduct.find_one(UpProduct.name == "Tony's")
    await product.update(Set({UpProduct.price: 1}), Set({UpProduct.stock: 5}))
    row = await stored(world, "Tony's")
    assert row["price"] == pytest.approx(1)
    assert row["stock"] == 5
    await product.update(Set({UpProduct.price: 2}), Set({UpProduct.price: 3}))
    assert (await stored(world, "Tony's"))["price"] == pytest.approx(3)


async def test_upsert_inserts_only_when_nothing_matches(world):
    query = UpProduct.find(UpProduct.name == "Gum")
    await query.upsert(
        Set({UpProduct.price: 3}),
        on_insert=UpProduct(name="Gum", price=3),
    )
    assert await UpProduct.find(UpProduct.name == "Gum").count() == 1
    await query.upsert(
        Set({UpProduct.price: 7}),
        on_insert=UpProduct(name="Gum", price=3),
    )
    assert await UpProduct.find(UpProduct.name == "Gum").count() == 1
    assert (await stored(world, "Gum"))["price"] == pytest.approx(7)
