"""Examples of contracts/interface/odm-write-save.md (#944): save(),
save_changes(), replace(), replace_many().

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (the line `await fresh(...)` becomes the
call of the page), so the page shows code that ran and passed.
"""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import (
    Before,
    Insert,
    Replace,
    Save,
    SaveChanges,
    SkipActionsOn,
    Update,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.exceptions import (
    DocumentNotFoundError,
    DocumentNotSavedError,
    MissingIdError,
    NotSupportedError,
    QueryError,
    ReplaceError,
    RevisionConflictError,
    StateManagementOffError,
    StateNotSavedError,
    UsageError,
)
from beanie.fields import Indexed, Link, WriteRules


class Author(Document):
    name: str

    class Settings:
        name = "iface_save_authors"


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0
    note: str | None = None

    class Settings:
        name = "iface_save_products"
        use_state_management = True
        use_revision = True


# ----------------------------------------------------------------- save()


async def test_ok_save_inserts_a_new_document(fresh):
    await fresh(Product)
    product = Product(name="Tea", price=3)
    result = await product.save()  # not in the database: it is inserted
    assert result is product  # the same object comes back
    assert product.id is not None
    assert await Product.find_all().count() == 1


async def test_ok_save_updates_a_stored_document(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    product.price = 4
    await product.save()  # the whole document is written over the row
    assert (await Product.get(product.id)).price == 4
    assert await Product.find_all().count() == 1


async def test_ok_save_removes_a_field_the_model_does_not_know(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"extra": 1}}
    )  # a field that the model does not know
    product.price = 4
    await product.save()
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["price"] == 4
    assert "extra" not in row  # save() and replace() both drop it


async def test_ok_save_runs_the_save_hooks_only(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_save_hooked"

        @before_event(Insert)
        def on_insert(self):
            seen.append("insert")

        @before_event(Save)
        def on_save(self):
            seen.append("save")

        @before_event(Update)
        def on_update(self):
            seen.append("update")

    await fresh(Hooked)
    doc = Hooked(name="a")
    await doc.save()  # a new document: Save, not Insert
    await doc.save()  # a stored document: Save, not Update
    assert seen == ["save", "save"]


async def test_ok_save_hook_changes_the_row(fresh):
    class Stamped(Document):
        name: str
        stamp: str = ""

        class Settings:
            name = "iface_save_stamped"

        @before_event(Save)
        def put_stamp(self):
            self.stamp = "set by the hook"

    await fresh(Stamped)
    doc = await Stamped(name="a").save()
    row = await Stamped.get_pymongo_collection().find_one({"_id": doc.id})
    assert row["stamp"] == "set by the hook"  # the hook runs before the write


async def test_ok_save_makes_a_new_revision(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    first = product.beanie_state.revision_id
    product.price = 5
    await product.save()
    assert (
        product.beanie_state.revision_id != first
    )  # every write gives a new revision id
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["_revision_id"] is not None  # stored too


async def test_ok_save_ignore_revision(fresh):
    await fresh(Product)
    first = await Product(name="Tea", price=1).insert()
    second = await Product.get(first.id)
    first.price = 2
    await first.save()
    second.price = 3
    await second.save(ignore_revision=True)  # overwrite on purpose
    assert (await Product.get(first.id)).price == 3


async def test_ok_save_state_is_saved_after_the_write(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    product.price = 9
    assert product.beanie_state.is_changed
    await product.save()
    assert not product.beanie_state.is_changed  # the saved state moved


async def test_ok_save_removes_a_none_field_when_keep_nulls_is_off(fresh):
    class Trimmed(Document):
        name: str
        note: str | None = None

        class Settings:
            name = "iface_save_trimmed"
            keep_nulls = False

    await fresh(Trimmed)
    doc = await Trimmed(name="a", note="n").insert()
    doc.note = None
    await doc.save()
    row = await Trimmed.get_pymongo_collection().find_one({"_id": doc.id})
    assert "note" not in row  # the field is removed from the row


async def test_ok_save_link_rule_write(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "iface_save_books"

    await fresh(Author, Book)
    book = Book(title="B", author=Author(name="A"))
    await book.save(link_rule=WriteRules.WRITE)
    assert await Author.find_all().count() == 1  # the author was written
    assert await Book.find_all().count() == 1


async def test_ok_save_skip_actions(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "iface_save_skip"

        @before_event(Save)
        def before(self):
            seen.append("before")

    await fresh(Logged)
    await Logged(name="a").save(skip_actions=[Before])
    await Logged(name="b").save(skip_actions_on=SkipActionsOn.OWNER)
    assert seen == []  # no hook ran, both rows were written
    assert await Logged.find_all().count() == 2


async def test_ok_save_soft_deleted_needs_with_deleted(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_save_items"
            use_soft_delete = True

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.delete()  # marked as deleted, still in the collection
    item.name = "b"
    await item.save(with_deleted=True)  # a marked row is written on request
    row = await Item.get_pymongo_collection().find_one({"_id": item.id})
    assert row["name"] == "b"
    assert row["_deleted_at"] is not None  # and it stays marked


async def test_ok_save_in_a_session(fresh):
    database = await fresh(Product)
    product = await Product(name="Tea").insert()
    product.price = 2
    async with database.client.start_session() as session:
        await session.start_transaction()
        await product.save(session=session)
        await session.abort_transaction()  # roll back
    assert (await Product.get(product.id)).price == 0  # not written


async def test_ok_save_with_a_bulk_writer(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    product.price = 2
    writer = BulkWriter()
    await product.save(bulk_writer=writer)  # queued, not sent
    assert len(writer.operations) == 1
    assert (await Product.get(product.id)).price == 1  # the row is not changed
    result = await writer.commit()  # sent now
    assert result.modified_count == 1
    assert (await Product.get(product.id)).price == 2


async def test_err_save_session_together_with_a_bulk_writer(fresh):
    database = await fresh(Product)
    product = await Product(name="Tea").insert()
    async with database.client.start_session() as session:
        with pytest.raises(NotSupportedError, match="BulkWriter"):
            await product.save(session=session, bulk_writer=BulkWriter())


async def test_err_save_stale_copy(fresh):
    await fresh(Product)
    first = await Product(name="Tea", price=1).insert()
    second = await Product.get(first.id)
    first.price = 2
    await first.save()
    second.price = 3
    with pytest.raises(RevisionConflictError) as caught:
        await second.save()  # second has an old revision id
    assert "changed by someone else" in str(caught.value)  # BEANI-1682
    assert (await Product.get(first.id)).price == 2  # nothing was written


async def test_err_save_duplicate_unique_index(fresh):
    await fresh(Product)
    await Product(name="Tea").insert()
    with pytest.raises(DuplicateKeyError) as caught:
        await Product(name="Tea").save()
    assert "name_1" in str(caught.value.__cause__)  # the driver names it
    assert await Product.find_all().count() == 1


async def test_err_save_link_without_id(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "iface_save_books2"

    await fresh(Author, Book)
    book = Book(title="B", author=Author(name="A"))  # the author is new
    with pytest.raises(DocumentNotSavedError, match="without id"):
        await book.save()  # DO_NOTHING cannot point to a missing row
    assert await Book.find_all().count() == 0


async def test_err_save_skip_actions_and_skip_actions_on(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="cannot go together"):
        await Product(name="a").save(
            skip_actions=[Before], skip_actions_on=SkipActionsOn.OWNER
        )


async def test_err_save_on_conflict_is_removed(fresh):
    await fresh(Product)
    with pytest.raises(UsageError, match="on_conflict"):
        await Product(name="a").save(on_conflict="RAISE")


async def test_err_save_soft_deleted_without_with_deleted(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_save_items2"
            use_soft_delete = True

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.delete()
    with pytest.raises(DocumentNotFoundError, match="with_deleted=True"):
        await item.save()  # a marked row is not found by a write


# ---------------------------------------------------------- save_changes()


async def test_ok_save_changes_sends_only_changed_fields(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"note": "set elsewhere"}}
    )  # someone else changes `note` in the database
    product.price = 2
    await product.save_changes()  # only `price` is sent
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["price"] == 2
    assert row["note"] == "set elsewhere"  # the other field was not touched


async def test_ok_save_changes_nothing_changed(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    result = await product.save_changes()  # nothing to write
    assert result is None  # no request was sent, None comes back


async def test_ok_save_changes_returns_the_document(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    product.price = 5
    result = await product.save_changes()
    assert result is product


async def test_ok_save_changes_runs_its_own_hooks_only(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_save_changes_hooked"
            use_state_management = True

        @before_event(SaveChanges)
        def on_save_changes(self):
            seen.append("save_changes")

        @before_event(Save)
        def on_save(self):
            seen.append("save")

        @before_event(Update)
        def on_update(self):
            seen.append("update")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    doc.name = "b"
    await doc.save_changes()
    assert seen == ["save_changes"]


async def test_ok_save_changes_nested_field(fresh):
    class Shop(Document):
        name: str
        address: dict

        class Settings:
            name = "iface_save_changes_shop"
            use_state_management = True

    await fresh(Shop)
    shop = await Shop(
        name="a", address={"city": "Oslo", "street": "x"}
    ).insert()
    shop.address["city"] = "Bergen"
    assert shop.beanie_state.changes() == {"address.city": "Bergen"}
    await shop.save_changes()
    assert (await Shop.get(shop.id)).address["city"] == "Bergen"


async def test_ok_save_changes_removes_none_when_keep_nulls_is_off(fresh):
    class Trimmed(Document):
        name: str
        note: str | None = None

        class Settings:
            name = "iface_save_changes_trimmed"
            use_state_management = True
            keep_nulls = False

    await fresh(Trimmed)
    doc = await Trimmed(name="a", note="n").insert()
    doc.note = None
    await doc.save_changes()
    row = await Trimmed.get_pymongo_collection().find_one({"_id": doc.id})
    assert "note" not in row  # `$unset` was sent for the field


async def test_err_save_changes_state_management_off(fresh):
    class Plain(Document):
        name: str

        class Settings:
            name = "iface_save_changes_plain"

    await fresh(Plain)
    doc = await Plain(name="a").insert()
    with pytest.raises(StateManagementOffError):
        await doc.save_changes()  # needs use_state_management = True


async def test_err_save_changes_never_stored(fresh):
    await fresh(Product)
    with pytest.raises(StateNotSavedError):
        await Product(name="a").save_changes()  # no saved state yet


async def test_err_save_changes_stale_copy(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    first.price = 2
    await first.save()
    second.price = 3
    with pytest.raises(RevisionConflictError):
        await second.save_changes()


async def test_err_save_changes_unknown_argument(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    product.price = 2
    with pytest.raises(TypeError, match="unexpected keyword"):
        await product.save_changes(nonsense=1)


# ------------------------------------------------------------- replace()


async def test_ok_replace_overwrites_the_whole_row(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=3).insert()
    await Product.get_pymongo_collection().update_one(
        {"_id": product.id}, {"$set": {"extra": 1}}
    )  # a field that the model does not know
    product.price = 4
    await product.replace()
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["price"] == 4
    assert "extra" not in row  # replace writes only what the object has


async def test_ok_replace_runs_the_replace_hooks(fresh):
    seen = []

    class Hooked(Document):
        name: str

        class Settings:
            name = "iface_replace_hooked"

        @before_event(Replace)
        def on_replace(self):
            seen.append("replace")

        @before_event(Save)
        def on_save(self):
            seen.append("save")

    await fresh(Hooked)
    doc = await Hooked(name="a").insert()
    await doc.replace()
    assert seen == ["replace"]


async def test_ok_replace_new_revision_and_state(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    first = product.beanie_state.revision_id
    product.price = 7
    await product.replace()
    assert product.beanie_state.revision_id != first
    assert not product.beanie_state.is_changed


async def test_ok_replace_link_rule_write(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "iface_replace_books"

    await fresh(Author, Book)
    book = await Book(
        title="B", author=await Author(name="A").insert()
    ).insert()
    book.author = Author(name="New")  # a new author, no id yet
    await book.replace(link_rule=WriteRules.WRITE)
    assert await Author.find_all().count() == 2  # the new one was inserted


async def test_err_replace_without_id(fresh):
    await fresh(Product)
    with pytest.raises(MissingIdError):
        await Product(name="a").replace()  # replace never inserts


async def test_err_replace_row_is_gone_plain_class(fresh):
    class Plain(Document):
        name: str

        class Settings:
            name = "iface_replace_plain"

    await fresh(Plain)
    doc = await Plain(name="a").insert()
    await doc.delete()
    with pytest.raises(DocumentNotFoundError):
        await doc.replace()


async def test_err_replace_row_is_gone_revision_class(fresh):
    await fresh(Product)
    product = await Product(name="a").insert()
    await product.delete()
    # the row is not there: a not found, not a revision conflict (BEANI-1681)
    with pytest.raises(DocumentNotFoundError) as caught:
        await product.replace()
    assert "is not in the collection" in str(caught.value)


async def test_err_replace_stale_copy(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    first.price = 2
    await first.replace()
    with pytest.raises(RevisionConflictError):
        await second.replace()


# -------------------------------------------------------- replace_many()


async def test_ok_replace_many(fresh):
    await fresh(Product)
    first = await Product(name="a", price=1).insert()
    second = await Product(name="b", price=2).insert()
    first.price, second.price = 10, 20
    await Product.replace_many([first, second])
    prices = sorted(p.price for p in await Product.find_all().to_list())
    assert prices == [10, 20]


async def test_err_replace_many_empty_list(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="at least one"):
        await Product.replace_many([])


async def test_err_replace_many_same_document_twice(fresh):
    await fresh(Product)
    product = await Product(name="a").insert()
    with pytest.raises(ReplaceError, match="twice"):
        await Product.replace_many([product, product])


async def test_err_replace_many_document_without_id(fresh):
    await fresh(Product)
    with pytest.raises(ReplaceError, match="without an id"):
        await Product.replace_many([Product(name="new")])


async def test_err_replace_many_one_row_is_missing_nothing_is_written(fresh):
    await fresh(Product)
    stored = await Product(name="a", price=1).insert()
    stored.price = 99
    gone = await Product(name="b").insert()
    await gone.delete()
    with pytest.raises(ReplaceError, match="not in the database"):
        await Product.replace_many([stored, gone])
    assert (await Product.get(stored.id)).price == 1  # all or none
