"""Examples of contracts/interface/odm-write-insertmany.md (#944):
insert_many(), insert_one(), delete_all().

`test_ok_*` is a correct behavior, `test_err_*` an error. The body of the
test is copied into the contract (`await fresh(...)` becomes
`init_beanie(...)`).
"""

from typing import Annotated

import pytest
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.actions import Insert, after_event, before_event
from beanie.bulk import BulkWriter
from beanie.exceptions import ExternalError, QueryError
from beanie.fields import Indexed, Link, WriteRules


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0

    class Settings:
        name = "iface_many_products"


class Stamped(Document):
    name: str

    class Settings:
        name = "iface_many_stamped"
        use_revision = True


# ------------------------------------------------------------ insert_many()


async def test_ok_insert_many_result_and_order(fresh):
    await fresh(Product)
    products = [Product(name=f"Item {i}", price=i) for i in range(3)]
    result = await Product.insert_many(products)
    assert len(result.inserted_ids) == 3  # the pymongo result
    assert result.inserted_ids == [p.id for p in products]  # in list order
    names = [p.name for p in await Product.find_all().to_list()]
    assert names == ["Item 0", "Item 1", "Item 2"]


async def test_ok_insert_many_ids_are_set_before_the_write(fresh):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_item"

        @before_event(Insert)
        def look(self):
            seen.append(self.id is not None)

    await fresh(Item)
    await Item.insert_many([Item(name="a"), Item(name="b")])
    assert seen == [True, True]  # the id is there in the before hooks


async def test_ok_insert_many_a_generator(fresh):
    await fresh(Product)
    result = await Product.insert_many(Product(name=f"g{i}") for i in range(2))
    assert len(result.inserted_ids) == 2


async def test_ok_insert_many_hooks_before_all_then_the_write_then_after(
    fresh,
):
    seen = []

    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_item2"

        @before_event(Insert)
        def before(self):
            seen.append(f"before {self.name}")

        @after_event(Insert)
        def after(self):
            seen.append(f"after {self.name}")

    await fresh(Item)
    await Item.insert_many([Item(name="a"), Item(name="b")])
    assert seen == ["before a", "before b", "after a", "after b"]


async def test_ok_insert_many_validates_every_document_first(fresh):
    class Checked(Document):
        price: float

        class Settings:
            name = "iface_many_checked"
            validate_on_save = True

    await fresh(Checked)
    broken = Checked.model_construct(price="not a number")
    with pytest.raises((ValidationError, PydanticSerializationError)):
        await Checked.insert_many([broken])  # decision 67 A: as insert()
    assert await Checked.find_all().count() == 0


async def test_ok_insert_many_each_document_has_its_revision(fresh):
    await fresh(Stamped)
    docs = [Stamped(name="a"), Stamped(name="b")]
    await Stamped.insert_many(docs)
    assert (
        docs[0].beanie_state.revision_id != docs[1].beanie_state.revision_id
    )  # one for each


async def test_ok_insert_many_a_subclass_is_accepted(fresh):
    # a class family is set up with its root and its children together
    # (BEANI-1908, decision 48 A)
    class Animal(Document):
        name: str

        class Settings:
            name = "iface_many_animals"
            is_root = True

    class Dog(Animal):
        pass

    await fresh(Animal, Dog)
    await Animal.insert_many([Dog(name="sub")])
    assert await Dog.find_all().count() == 1


async def test_ok_insert_many_link_rule_write_shared_link_once(fresh):
    class Publisher(Document):
        name: str

        class Settings:
            name = "iface_many_publishers"

    class Book(Document):
        title: str
        publisher: Link[Publisher]

        class Settings:
            name = "iface_many_books"

    await fresh(Publisher, Book)
    shared = Publisher(name="Shared")
    books = [
        Book(title="a", publisher=shared),
        Book(title="b", publisher=shared),
    ]
    await Book.insert_many(books, link_rule=WriteRules.WRITE)
    assert await Publisher.find_all().count() == 1  # written once
    assert await Book.find_all().count() == 2


async def test_ok_insert_many_in_a_session(fresh):
    database = await fresh(Product)
    async with database.client.start_session() as session:
        await session.start_transaction()
        await Product.insert_many([Product(name="a")], session=session)
        await session.abort_transaction()
    assert await Product.find_all().count() == 0  # rolled back


async def test_ok_insert_many_driver_argument_ordered(fresh):
    await fresh(Product)
    await Product(name="dup").insert()
    with pytest.raises(BulkWriteError):
        await Product.insert_many(
            [Product(name="dup"), Product(name="fine")], ordered=False
        )
    names = {p.name for p in await Product.find_all().to_list()}
    assert "fine" in names  # unordered: the second was written anyway


async def test_ok_insert_many_with_a_bulk_writer_queues(fresh):
    await fresh(Product)
    async with BulkWriter() as writer:
        result = await Product.insert_many(
            [Product(name="a"), Product(name="b")], bulk_writer=writer
        )
        assert result is None  # nothing is sent yet, nothing to return
        assert len(writer.operations) == 2  # one operation for each document
    assert await Product.find_all().count() == 2


async def test_err_insert_many_empty_list(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="at least one"):
        await Product.insert_many([])


async def test_err_insert_many_not_a_document(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="expected Product"):
        await Product.insert_many([{"name": "x"}])


async def test_err_insert_many_a_document_of_another_class(fresh):
    class Other(Document):
        name: str

        class Settings:
            name = "iface_many_other"

    await fresh(Product, Other)
    with pytest.raises(QueryError, match="element 0"):
        await Product.insert_many([Other(name="x")])


async def test_err_insert_many_duplicate_stops_the_ordered_write(fresh):
    await fresh(Product)
    await Product(name="dup").insert()
    docs = [Product(name="ok"), Product(name="dup"), Product(name="late")]
    with pytest.raises(BulkWriteError) as caught:
        await Product.insert_many(docs)
    assert isinstance(caught.value, ExternalError)
    names = {p.name for p in await Product.find_all().to_list()}
    assert "ok" in names  # before the failure: stays
    assert "late" not in names  # after the failure: not written
    assert all(doc.id is not None for doc in docs)  # the ids stay


# ------------------------------------------------------------- insert_one()


async def test_ok_insert_one(fresh):
    await fresh(Product)
    product = Product(name="Tea")
    result = await Product.insert_one(product)  # the same as insert()
    assert result is product
    assert product.id is not None


async def test_ok_insert_one_with_a_bulk_writer_returns_document(fresh):
    await fresh(Product)
    writer = BulkWriter()
    product = Product(name="a")
    result = await Product.insert_one(product, bulk_writer=writer)
    assert result is product  # queued; returns the document
    assert product.id is not None
    assert await Product.find_all().count() == 0
    await writer.commit()
    assert await Product.find_all().count() == 1


async def test_err_insert_one_not_an_instance(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="takes an instance"):
        await Product.insert_one({"name": "x"})


# -------------------------------------------------------------- delete_all()


async def test_ok_delete_all(fresh):
    await fresh(Product)
    await Product.insert_many([Product(name="a"), Product(name="b")])
    result = await Product.delete_all()
    assert result.deleted_count == 2  # the pymongo DeleteResult
    assert await Product.find_all().count() == 0


async def test_ok_delete_all_keeps_the_collection_and_its_indexes(fresh):
    await fresh(Product)
    await Product(name="a").insert()
    await Product.delete_all()
    indexes = await Product.get_pymongo_collection().index_information()
    assert "name_1" in indexes  # the unique index is still there


async def test_ok_delete_all_soft_delete_class_marks_the_rows(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_items"
            use_soft_delete = True

    await fresh(Item)
    await Item(name="a").insert()
    await Item.delete_all()
    assert await Item.find_all().count() == 0  # not visible any more
    rows = await Item.get_pymongo_collection().count_documents({})
    assert rows == 1  # but still in the collection, marked as deleted


async def test_ok_delete_all_hard(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_items2"
            use_soft_delete = True

    await fresh(Item)
    await Item(name="a").insert()
    await Item.delete_all(hard=True)  # really removes the live rows
    assert await Item.get_pymongo_collection().count_documents({}) == 0


async def test_ok_delete_all_with_a_bulk_writer(fresh):
    await fresh(Product)
    await Product(name="a").insert()
    writer = BulkWriter()
    result = await Product.delete_all(bulk_writer=writer)
    assert result is None  # queued
    assert await Product.find_all().count() == 1
    await writer.commit()
    assert await Product.find_all().count() == 0


async def test_err_delete_all_unknown_argument(fresh):
    await fresh(Product)
    # the driver refuses the name, and it comes out as a QueryError (a
    # TypeError) with the driver error as its cause (BEANI-2058, row 786 C)
    with pytest.raises(TypeError, match="argument 'nonsense' of delete"):
        await Product.delete_all(nonsense=1)


async def test_err_delete_all_hard_leaves_the_rows_already_marked(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_items3"
            use_soft_delete = True

    await fresh(Item)
    await Item(name="a").insert()
    await Item.delete_all()  # marks the row
    result = await Item.delete_all(hard=True)  # no error, nothing removed
    assert result.deleted_count == 0
    assert await Item.get_pymongo_collection().count_documents({}) == 1


async def test_ok_delete_all_hard_with_deleted_removes_marked_rows(fresh):
    class Item(Document):
        name: str

        class Settings:
            name = "iface_many_items4"
            use_soft_delete = True

    await fresh(Item)
    await Item(name="a").insert()
    await Item.delete_all()  # marks the row
    await Item.delete_all(hard=True, with_deleted=True)
    assert await Item.get_pymongo_collection().count_documents({}) == 0


async def test_ok_delete_all_with_children(fresh):
    class Animal(Document):
        name: str

        class Settings:
            name = "iface_many_animals"
            is_root = True

    class Dog(Animal):
        pass

    await fresh(Animal, Dog)
    await Animal(name="generic").insert()
    await Dog(name="rex").insert()
    await Dog.delete_all()  # only the dogs
    assert await Animal.find_all(with_children=True).count() == 1
    await Dog(name="rex2").insert()
    await Animal.delete_all(with_children=True)  # the root and its children
    assert await Animal.find_all(with_children=True).count() == 0
