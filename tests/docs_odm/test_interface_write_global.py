"""Examples of the global rules of ODM write
(contracts/interface/odm-write-global.md, #944).

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes
`init_beanie(...)`).
"""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import (
    Before,
    Insert,
    SkipActionsOn,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.database import Database, add_database
from beanie.exceptions import (
    BeanieError,
    DatabaseMismatchError,
    DocumentNotFoundError,
    ExternalError,
    NotSupportedError,
    QueryError,
    RevisionConflictError,
    UsageError,
)
from beanie.fields import Indexed, Link, WriteRules
from tests.support.database import unique_database_name


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0
    stock: int = 0

    class Settings:
        name = "iface_global_products"
        use_state_management = True
        use_revision = True
        use_cache = True


# ----------------------------------------------------------- G1: results


async def test_ok_global_what_the_write_methods_return(fresh):
    await fresh(Product)
    product = Product(name="Tea")
    assert await product.insert() is product  # the same object
    assert await product.save() is product
    assert await product.replace() is product
    assert await product.update({"$set": {"price": 1}}) is product
    assert await product.set({Product.price: 2}) is product
    assert await product.inc({Product.stock: 1}) is product
    product.price = 5
    assert await product.save_changes() is product
    assert await product.save_changes() is None  # nothing changed: None
    many = await Product.insert_many([Product(name="a"), Product(name="b")])
    assert len(many.inserted_ids) == 2  # the driver result
    deleted = await product.delete()
    assert deleted.deleted_count == 1  # the driver result


# ------------------------------------------------------------- G2: the id


async def test_ok_global_the_id_is_made_before_the_hooks(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_global_item"

        @before_event(Insert)
        def look(self):
            seen.append(self.id is not None)

    await fresh(Item)
    await Item(name="a").insert()
    await Item.insert_one(Item(name="b"))
    await Item.insert_many([Item(name="c")])
    writer = BulkWriter()
    await Item.insert_one(Item(name="d"), bulk_writer=writer)
    assert seen == [True, True, True, True]  # the same in every way


# ---------------------------------------------------------- G3: the hooks


async def test_ok_global_skip_rules_are_the_same_everywhere(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    calls = [
        lambda **kw: product.save(**kw),
        lambda **kw: product.replace(**kw),
        lambda **kw: product.update({"$set": {"price": 1}}, **kw),
        lambda **kw: product.set({Product.price: 2}, **kw),
        lambda **kw: product.inc({Product.stock: 1}, **kw),
        lambda **kw: Product(name="x").insert(**kw),
        lambda **kw: product.delete(**kw),
    ]
    for call in calls:
        with pytest.raises(QueryError, match="cannot go together"):
            await call(
                skip_actions=[Before], skip_actions_on=SkipActionsOn.OWNER
            )  # both at once: refused by every method


# ---------------------------------------------------------- G4: the errors


async def test_ok_global_every_error_is_a_beanie_error(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    stale = await Product.get(product.id)
    await product.set({Product.price: 1})
    problems = [
        lambda: stale.save(),  # RevisionConflictError
        lambda: Product(name="new").update({"$set": {"price": 1}}),
        lambda: Product.insert_many([]),  # QueryError
        lambda: Product(name="x").save(on_conflict="RAISE"),  # UsageError
        lambda: Product(name="Tea").insert(),  # DuplicateKeyError
    ]
    for problem in problems:
        with pytest.raises(BeanieError):  # one except catches all of them
            await problem()


async def test_ok_global_a_driver_error_is_both(fresh):
    await fresh(Product)
    await Product(name="Tea").insert()
    with pytest.raises(DuplicateKeyError) as caught:  # the driver's name
        await Product(name="Tea").insert()
    assert isinstance(caught.value, ExternalError)  # and a BeanieError
    assert caught.value.__cause__ is not None  # the original stays


def test_ok_global_the_tree_of_the_write_errors():
    assert issubclass(QueryError, UsageError)  # a wrong call
    assert issubclass(RevisionConflictError, BeanieError)  # a wrong state
    assert issubclass(DocumentNotFoundError, BeanieError)  # nothing found
    assert issubclass(NotSupportedError, ExternalError)  # not supported
    assert issubclass(DatabaseMismatchError, UsageError)


# ------------------------------------------------------------ G5: revision


async def test_err_global_a_stale_copy_is_refused_by_every_write(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    calls = [
        lambda doc: doc.save(),
        lambda doc: doc.replace(),
        lambda doc: doc.update({"$set": {"price": 9}}),
        lambda doc: doc.set({Product.price: 9}),
        lambda doc: doc.inc({Product.stock: 9}),
    ]
    for call in calls:
        stale = await Product.get(first.id)
        await first.set({Product.price: first.price + 1})  # a newer revision
        with pytest.raises(RevisionConflictError):
            await call(stale)
        assert stale.beanie_state.revision_id != first.beanie_state.revision_id


async def test_ok_global_ignore_revision_in_every_write(fresh):
    await fresh(Product)
    first = await Product(name="Tea").insert()
    second = await Product.get(first.id)
    await first.set({Product.price: 1})
    await second.save(ignore_revision=True)
    await second.update({"$set": {"price": 3}}, ignore_revision=True)
    assert (await Product.get(first.id)).price == 3


# --------------------------------------------------------------- G6: state


async def test_ok_global_state_is_saved_after_every_write(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    assert not product.beanie_state.is_changed  # after insert
    product.price = 1
    await product.save()
    assert not product.beanie_state.is_changed  # after save
    product.price = 2
    await product.save_changes()
    assert not product.beanie_state.is_changed  # after save_changes
    await product.update({"$set": {"price": 3}})
    assert not product.beanie_state.is_changed  # after update


# --------------------------------------------------- G7: bulk_writer, session


async def test_ok_global_bulk_writer_in_every_write(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    writer = BulkWriter()
    # update() first: a queued save leaves unsaved changes on the object and
    # update() refuses those (BEANI-1688)
    await product.update({"$set": {"price": 3}}, bulk_writer=writer)
    product.price = 2
    await product.save(bulk_writer=writer)
    await product.replace(bulk_writer=writer, ignore_revision=True)
    await product.delete(bulk_writer=writer)
    assert len(writer.operations) == 4  # one operation for each call
    assert (await Product.get(product.id)).price == 1  # nothing sent yet


async def test_err_global_session_together_with_a_bulk_writer(fresh):
    database = await fresh(Product)
    product = await Product(name="Tea").insert()
    async with database.client.start_session() as session:
        for call in (
            lambda w: product.save(session=session, bulk_writer=w),
            lambda w: product.replace(session=session, bulk_writer=w),
            lambda w: product.update(
                {"$set": {"price": 1}}, session=session, bulk_writer=w
            ),
            lambda w: product.delete(session=session, bulk_writer=w),
        ):
            with pytest.raises(NotSupportedError, match="BulkWriter"):
                await call(BulkWriter())  # give the session to the writer


async def test_ok_global_session_in_every_write(fresh):
    database = await fresh(Product)
    async with database.client.start_session() as session:
        await session.start_transaction()
        product = await Product(name="Tea").insert(session=session)
        await product.save(session=session)
        await product.update({"$set": {"price": 5}}, session=session)
        await product.delete(session=session)
        await session.abort_transaction()
    assert await Product.find_all().count() == 0  # all of it rolled back


# ---------------------------------------------------- G8: marked rows


async def test_err_global_a_marked_row_needs_with_deleted_in_every_write(
    fresh,
):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_global_items"
            use_soft_delete = True

    await fresh(Item)
    item = await Item(name="a").insert()
    await item.delete()  # marked as deleted
    for call in (
        lambda: item.save(),
        lambda: item.replace(),
        lambda: item.update({"$set": {"name": "b"}}),
        lambda: item.set({Item.name: "b"}),
    ):
        with pytest.raises(DocumentNotFoundError, match="with_deleted=True"):
            await call()


# ---------------------------------------------------------- G9: link_rule


async def test_ok_global_link_rule_in_insert_save_replace(fresh):
    class Author(Document):
        name: str

        class Settings:
            name = "iface_global_authors"

    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "iface_global_books"

    await fresh(Author, Book)
    first = Book(title="a", author=Author(name="A1"))
    await first.insert(link_rule=WriteRules.WRITE)
    second = Book(title="b", author=Author(name="A2"))
    await second.save(link_rule=WriteRules.WRITE)
    first.author = Author(name="A3")
    await first.replace(link_rule=WriteRules.WRITE)
    assert await Author.find_all().count() == 3  # every new author written


# --------------------------------------------------------- G12: databases


async def test_ok_global_writes_go_to_the_block_database(fresh, cli):
    await fresh(Product)
    other = cli[unique_database_name("iface_global_other")]
    await add_database(other, document_models=[Product])
    async with Database(other):
        product = await Product(name="in other").insert()
        await product.set({Product.price: 1})
        await product.delete()
    assert await Product.find_all().count() == 0  # the default base is clean
    await cli.drop_database(other.name)


async def test_err_global_a_database_that_is_not_prepared(fresh, cli):
    await fresh(Product)
    other = cli[unique_database_name("iface_global_other2")]
    async with Database(other):
        with pytest.raises(DatabaseMismatchError, match="add_database"):
            await Product(name="a").insert()


# ----------------------------------------------- G13: on_conflict removed


async def test_err_global_on_conflict_is_removed_everywhere(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    for call in (
        lambda: product.save(on_conflict="RAISE"),
        lambda: product.replace(on_conflict="RAISE"),
        lambda: product.update({"$set": {"price": 1}}, on_conflict="RAISE"),
        lambda: product.set({Product.price: 1}, on_conflict="RAISE"),
        lambda: product.inc({Product.stock: 1}, on_conflict="RAISE"),
    ):
        with pytest.raises(UsageError, match="on_conflict"):
            await call()
    with pytest.raises(TypeError, match="on_conflict"):
        await product.save_changes(on_conflict="RAISE")


# ----------------------------------------------------------- G14: the cache


async def test_ok_global_every_write_clears_the_query_cache(fresh):
    await fresh(Product)
    product = await Product(name="Tea", price=1).insert()
    assert (await Product.find_all().to_list())[0].price == 1  # cached
    await product.set({Product.price: 2})
    assert (await Product.find_all().to_list())[0].price == 2  # not stale
    await Product(name="Coffee").insert()
    assert len(await Product.find_all().to_list()) == 2
    await product.delete()
    assert len(await Product.find_all().to_list()) == 1
