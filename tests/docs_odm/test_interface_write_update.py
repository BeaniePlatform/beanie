"""Examples of contracts/interface/odm-write-update.md (#944): update(),
set(), inc(), current_date(), update_all().

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes the call
of the page).
"""

from datetime import datetime
from typing import Annotated

import pytest

from beanie import Document
from beanie.actions import (
    Before,
    Save,
    SkipActionsOn,
    Update,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    DocumentNotFoundError,
    ExternalError,
    NotSupportedError,
    QueryError,
    RevisionConflictError,
    UpdateError,
    UsageError,
)
from beanie.fields import Indexed
from beanie.operators import Inc, Set


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0
    stock: int = 0
    tags: list[str] = []
    note: str | None = None

    class Settings:
        name = "iface_update_products"
        use_state_management = True
        use_revision = True


# --------------------------------------------------------------- update()


async def test_ok_update_set(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await product.update({"$set": {"price": 5}})
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["price"] == 5  # exactly what was passed is written


async def test_ok_update_refreshes_the_object(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    result = await product.update({"$set": {"price": 5}})
    assert result is product  # the same object comes back
    assert product.price == 5  # and it holds what the database holds


async def test_ok_update_operator_objects(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await product.update(Set({Product.price: 4}), Inc({Product.stock: 2}))
    assert (product.price, product.stock) == (4, 2)  # two operators, one call


async def test_ok_update_array_operator(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    await product.update({"$push": {"tags": "green"}})
    await product.update({"$addToSet": {"tags": "green"}})  # no duplicate
    assert product.tags == ["green"]


async def test_ok_update_pipeline(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await product.update([{"$set": {"price": {"$add": ["$price", 1]}}}])
    assert product.price == 4  # a list of stages is accepted


async def test_ok_update_array_filters(fresh):
    await fresh(Product)
    product = await Product(name="Tea", tags=["a", "b"]).insert()
    await product.update(
        {"$set": {"tags.$[t]": "x"}}, array_filters=[{"t": "a"}]
    )  # a driver argument is passed on
    assert product.tags == ["x", "b"]


async def test_ok_update_makes_a_new_revision(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    first = product.beanie_state.revision_id
    await product.update({"$set": {"price": 1}})
    assert product.beanie_state.revision_id != first


async def test_ok_update_ignore_revision(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    await first.update({"$set": {"price": 1}})
    await second.update({"$set": {"price": 2}}, ignore_revision=True)
    assert (await Product.get(first.id)).price == 2


async def test_ok_update_runs_update_hooks_for_side_effects(fresh):
    seen = []

    class Hooked(Document):
        name: str
        stamp: str = ""

        class Settings:
            name = "iface_update_hooked"

        @before_event(Update)
        def before(self):
            seen.append("before")
            self.stamp = "set by the hook"  # changes the object only

        @after_event(Update)
        def after(self):
            seen.append("after")

        @before_event(Save)
        def on_save(self):
            seen.append("save")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    seen.clear()
    await doc.update({"$set": {"name": "b"}})
    assert seen == ["before", "after"]  # Update hooks, not Save
    row = await Hooked.get_pymongo_collection().find_one({"_id": doc.id})
    assert row["stamp"] == ""  # what the hook changed is NOT written


async def test_ok_update_skip_actions(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_update_skip"

        @before_event(Update)
        def before(self):
            seen.append("before")

        @after_event(Update)
        def after(self):
            seen.append("after")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    await doc.update({"$set": {"name": "b"}}, skip_actions=[Before])
    assert seen == ["after"]
    seen.clear()
    await doc.update(
        {"$set": {"name": "c"}}, skip_actions_on=SkipActionsOn.OWNER
    )
    assert seen == []
    assert doc.name == "c"  # the update itself was done


async def test_ok_update_state_is_saved_after_the_write(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    await product.update({"$set": {"price": 9}})
    assert not product.beanie_state.is_changed  # the object matches the row


async def test_ok_update_with_a_bulk_writer(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    writer = BulkWriter()
    await product.update({"$set": {"price": 2}}, bulk_writer=writer)
    assert len(writer.operations) == 1  # queued, not sent
    assert (await Product.get(product.id)).price == 1
    await writer.commit()
    assert (await Product.get(product.id)).price == 2


async def test_ok_update_in_a_session(fresh):
    database = await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    async with database.client.start_session() as session:
        await session.start_transaction()
        await product.update({"$set": {"price": 2}}, session=session)
        await session.abort_transaction()
    assert (await Product.get(product.id)).price == 1  # rolled back


async def test_ok_update_soft_deleted_with_deleted(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_update_items"
            use_soft_delete = True

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.delete()
    await item.update({"$set": {"name": "b"}}, with_deleted=True)
    row = await Item.get_pymongo_collection().find_one({"_id": item.id})
    assert row["name"] == "b"
    assert row["_deleted_at"] is not None  # still marked as deleted


async def test_ok_update_upsert_inserts_the_whole_object_first(fresh):
    await fresh(Product)
    product = Product(name="Tea", price=1)  # not in the database
    await product.update({"$set": {"price": 9}}, upsert=True)
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["name"] == "Tea"  # step one: the whole object was inserted
    assert row["price"] == 9  # step two: the update was applied


async def test_ok_update_upsert_on_a_stored_document(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    await product.update({"$set": {"price": 9}}, upsert=True)
    assert await Product.find_all().count() == 1  # no second row
    assert (await Product.get(product.id)).price == 9


async def test_ok_update_without_arguments_only_makes_a_new_revision(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    first = product.beanie_state.revision_id
    await product.update()  # no expression at all
    assert (
        product.beanie_state.revision_id != first
    )  # the only thing that changed
    assert product.price == 3


async def test_err_update_body_is_not_a_mapping(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(UpdateError, match="must be a mapping"):
        await product.update({"$set": 5})


async def test_err_update_unsupported_expression(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(UpdateError, match="Unsupported update expression"):
        await product.update("price = 5")


async def test_err_update_unknown_operator(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(ExternalError) as caught:
        await product.update({"$nope": {"price": 1}})  # refused by the server
    assert "Unknown modifier" in str(caught.value.__cause__)


async def test_err_update_stale_copy(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    await first.update({"$set": {"price": 1}})
    with pytest.raises(RevisionConflictError):
        await second.update({"$set": {"price": 2}})
    assert (await Product.get(first.id)).price == 1


async def test_err_update_document_not_in_the_database(fresh):
    await fresh(Product)
    with pytest.raises(DocumentNotFoundError) as caught:
        await Product(name="new").update({"$set": {"price": 1}})  # not stored
    assert "not in the collection" in str(caught.value)  # BEANI-1682


async def test_err_update_soft_deleted_without_with_deleted(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_update_items2"
            use_soft_delete = True

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.delete()
    with pytest.raises(DocumentNotFoundError, match="with_deleted=True"):
        await item.update({"$set": {"name": "b"}})


async def test_err_update_on_conflict_is_removed(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(UsageError, match="on_conflict"):
        await product.update({"$set": {"price": 1}}, on_conflict="RAISE")


async def test_err_update_session_together_with_a_bulk_writer(fresh):
    database = await fresh(Product)
    product = await Product(name="Tea").insert()
    async with database.client.start_session() as session:
        with pytest.raises(NotSupportedError, match="BulkWriter"):
            await product.update(
                {"$set": {"price": 1}},
                session=session,
                bulk_writer=BulkWriter(),
            )


async def test_err_update_upsert_with_a_bulk_writer(fresh):
    await fresh(Product)
    product = Product(name="Tea")
    with pytest.raises(UpdateError, match="two steps"):
        await product.update(
            {"$set": {"price": 1}}, upsert=True, bulk_writer=BulkWriter()
        )


async def test_err_update_unknown_keyword(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    # the driver refuses the name, it comes out as a QueryError (BEANI-2058)
    with pytest.raises(QueryError, match="nonsense"):
        await product.update({"$set": {"price": 1}}, nonsense=1)


# ------------------------------------------- set(), inc(), current_date()


async def test_ok_set_with_a_field(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await product.set({Product.price: 8})
    assert (await Product.get(product.id)).price == 8


async def test_ok_set_with_a_name(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    await product.set({"price": 8, "note": "new"})  # field names as text
    assert (product.price, product.note) == (8, "new")


async def test_ok_set_runs_update_hooks(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_set_hooked"

        @before_event(Update)
        def before(self):
            seen.append("update")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    await doc.set({Hooked.name: "b"})
    assert seen == ["update"]


async def test_ok_inc(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3, stock=10).insert()
    await product.inc({Product.price: 0.5, Product.stock: -4})
    assert (product.price, product.stock) == (3.5, 6)  # a negative number
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["stock"] == 6


async def test_ok_inc_is_one_step_on_the_server(fresh):
    await fresh(Product)
    first = await Product(name="Tea", stock=0).insert()
    second = await Product.get(first.id)
    await first.inc({Product.stock: 1}, ignore_revision=True)
    await second.inc({Product.stock: 1}, ignore_revision=True)
    assert (await Product.get(first.id)).stock == 2  # no count was lost


async def test_ok_current_date(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$unset": {"seen_at": ""}}
    )
    await product.current_date({"seen_at": True})
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert isinstance(row["seen_at"], datetime)  # the date of the server


async def test_err_set_document_not_in_the_database(fresh):
    await fresh(Product)
    with pytest.raises(DocumentNotFoundError):
        await Product(name="new").set({Product.price: 1})


async def test_err_inc_not_a_number(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(ExternalError) as caught:
        await product.inc({Product.price: "a lot"})
    assert "non-numeric" in str(caught.value.__cause__)


async def test_err_set_stale_copy(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    await first.set({Product.price: 1})
    with pytest.raises(RevisionConflictError):
        await second.set({Product.price: 2})


# ----------------------------------------------------------- update_all()


async def test_ok_update_all(fresh):
    await fresh(Product)
    await Product.insert_many(
        [Product(name="a", price=1), Product(name="b", price=2)]
    )
    result = await Product.update_all({"$set": {"stock": 5}})
    assert result.modified_count == 2  # the pymongo UpdateResult
    assert {p.stock for p in await Product.find_all().to_list()} == {5}


async def test_ok_update_all_runs_no_hooks(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_update_all_hooked"

        @before_event(Update)
        def before(self):
            seen.append("update")

    await fresh(Hooked)
    await Hooked(name="a").insert()
    await Hooked.update_all({"$set": {"name": "b"}})
    assert seen == []  # a query runs no hooks


async def test_ok_update_all_with_a_bulk_writer(fresh):
    await fresh(Product)
    await Product(name="a", price=1).insert()
    writer = BulkWriter()
    await Product.update_all({"$set": {"price": 2}}, bulk_writer=writer)
    assert len(writer.operations) == 1
    await writer.commit()
    assert (await Product.find_one(Product.name == "a")).price == 2


async def test_ok_update_all_does_not_touch_marked_rows(fresh):
    class Item(Document):
        name: str
        flag: int = 0

        class Settings:
            name = "iface_update_all_items"
            use_soft_delete = True

    await fresh(Item)
    live = await Item(name="live").insert()
    gone = await Item(name="gone").insert()
    await gone.delete()
    await Item.update_all({"$set": {"flag": 1}})
    rows = {
        row["name"]: row
        async for row in Item.get_pymongo_collection().find({})
    }
    assert rows["live"]["flag"] == 1
    assert rows["gone"]["flag"] == 0  # a marked row is left alone
    assert live.id != gone.id


async def test_ok_update_all_with_deleted(fresh):
    class Item(Document):
        name: str
        flag: int = 0

        class Settings:
            name = "iface_update_all_items2"
            use_soft_delete = True

    await fresh(Item)
    gone = await Item(name="gone").insert()
    await gone.delete()
    await Item.update_all({"$set": {"flag": 1}}, with_deleted=True)
    row = await Item.get_pymongo_collection().find_one({"_id": gone.id})
    assert row["flag"] == 1


async def test_err_update_all_unknown_operator(fresh):
    await fresh(Product)
    await Product(name="a").insert()
    with pytest.raises(ExternalError) as caught:
        await Product.update_all({"$nope": {"price": 1}})
    assert "Unknown modifier" in str(caught.value.__cause__)


async def test_err_update_all_not_a_mapping(fresh):
    await fresh(Product)
    with pytest.raises(UpdateError, match="must be a mapping"):
        await Product.update_all({"$set": 5})
