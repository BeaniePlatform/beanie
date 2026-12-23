"""Soft delete is a setting of the class: `Settings.use_soft_delete = True`,
`delete(hard=True)`, `with_deleted` and `hard` never raise on a class without
it (rows D1, D2, D17, D18, D19, D25, LO2)."""

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    BeanieError,
    QueryError,
    SoftDeleteNotEnabledError,
)
from beanie.fields import DeleteRules, Link
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftNote(Document):
    name: str = ""

    class Settings:
        is_root = True
        use_soft_delete = True


class SoftSubNote(SoftNote):
    extra: str = ""


class Tag(Document):
    name: str = ""


class Draft(Document):
    deleted_at: str = "mine"


class Customer(Document):
    name: str = ""

    class Settings:
        use_soft_delete = True


class Order(Document):
    customer: Link[Customer] | None = None
    customers: list[Link[Customer]] = []


@pytest.fixture
async def database():
    async with init(
        SoftNote, SoftSubNote, Tag, Draft, Customer, Order
    ) as database:
        yield database


async def row(model, document):
    return await model.get_pymongo_collection().find_one({"_id": document.id})


# the setting decides what the class has


def test_the_setting_decides_what_the_class_has(database):
    assert "beanie_deleted_at" in SoftNote.model_fields
    assert "beanie_deleted_at" not in Tag.model_fields


def test_a_plain_class_may_use_the_name_for_its_own_field(database):
    assert Draft.model_fields["deleted_at"].annotation is str
    assert Draft().deleted_at == "mine"


async def test_a_subclass_without_its_own_settings_keeps_the_setting(
    database,
):
    assert "beanie_deleted_at" in SoftSubNote.model_fields
    sub = await SoftSubNote(name="s").insert()
    await sub.delete()
    assert sub.is_deleted()
    assert await SoftSubNote.get(sub.id) is None


# delete and hard


async def test_delete_marks_a_note_and_hard_removes_it(database):
    note = await SoftNote(name="n").insert()
    assert (await note.delete()).deleted_count == 1
    assert note.is_deleted()
    assert (await row(SoftNote, note))["_deleted_at"] is not None
    result = await note.delete(hard=True)
    assert result.deleted_count == 1
    assert await row(SoftNote, note) is None


async def test_hard_on_a_plain_class_equals_delete(database):
    tag = await Tag(name="t").insert()
    result = await tag.delete(hard=True)
    assert result.deleted_count == 1
    other = await Tag(name="u").insert()
    assert (await other.delete()).deleted_count == 1


async def test_a_plain_class_has_no_marked_rows_and_no_null_key(database):
    tag = await Tag(name="t").insert()
    assert "_deleted_at" not in await row(Tag, tag)


# the cascade


async def test_hard_goes_down_the_links_and_removes_marked_ones_too(database):
    one = await Customer(name="one").insert()
    two = await Customer(name="two").insert()
    order = await Order(customer=one, customers=[two]).insert()
    await two.delete()
    loaded = await Order.get(order.id, fetch_links=True, with_deleted=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS, hard=True)
    assert await row(Order, order) is None
    assert await row(Customer, one) is None
    assert await row(Customer, two) is None


async def test_without_hard_a_plain_owner_marks_its_soft_links(database):
    one = await Customer(name="one").insert()
    order = await Order(customer=one).insert()
    loaded = await Order.get(order.id, fetch_links=True)
    await loaded.delete(link_rule=DeleteRules.DELETE_LINKS)
    assert await row(Order, order) is None
    assert (await row(Customer, one))["_deleted_at"] is not None


async def test_hard_cascade_on_a_bulk_writer(database):
    one = await Customer(name="one").insert()
    order = await Order(customer=one).insert()
    loaded = await Order.get(order.id, fetch_links=True)
    async with BulkWriter() as writer:
        await loaded.delete(
            link_rule=DeleteRules.DELETE_LINKS, hard=True, bulk_writer=writer
        )
        assert await row(Order, order) is not None
        assert await row(Customer, one) is not None
    assert await row(Order, order) is None
    assert await row(Customer, one) is None


# the query forms


# with_deleted never raises


async def test_with_deleted_on_a_plain_class_never_raises(database):
    tag = await Tag(name="t").insert()
    assert await Tag.find(with_deleted=True).count() == 1
    assert (await Tag.get(tag.id, with_deleted=True)).name == "t"
    assert await Tag.find_one(with_deleted=True) is not None
    assert await Tag.count() == 1
    await Tag.find_all(with_deleted=True).to_list()
    await Tag.find(with_deleted=True).distinct("name")
    await Tag.update_all({"$set": {"name": "x"}}, with_deleted=True)
    await Tag.find(with_deleted=True).aggregate([]).to_list()


async def test_with_deleted_on_a_plain_owner_shows_marked_links(database):
    one = await Customer(name="one").insert()
    order = await Order(customer=one).insert()
    await one.delete()
    hidden = await Order.get(order.id, fetch_links=True)
    assert isinstance(hidden.customer, Link)
    shown = await Order.get(order.id, fetch_links=True, with_deleted=True)
    assert isinstance(shown.customer, Customer)


# restore and is_deleted


async def test_restore_on_a_class_without_the_setting_raises(database):
    tag = await Tag(name="t").insert()
    assert tag.is_deleted() is False
    with pytest.raises(SoftDeleteNotEnabledError) as caught:
        await tag.restore()
    assert isinstance(caught.value, BeanieError)
    assert "Tag" in str(caught.value)
    assert "use_soft_delete" in str(caught.value)


async def test_the_query_form_of_restore_raises_the_same_on_a_plain_class(
    database,
):
    await Tag(name="t").insert()
    with pytest.raises(SoftDeleteNotEnabledError):
        await Tag.find(with_deleted=True).restore()
    with pytest.raises(QueryError):
        await Tag.find_one(with_deleted=True).restore()
    assert issubclass(SoftDeleteNotEnabledError, QueryError)
