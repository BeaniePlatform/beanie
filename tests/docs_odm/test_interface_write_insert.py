"""Examples of the contract contracts/interface/odm-document-insert.md (#944).

Each test is ONE example of `Document.insert()`: `test_ok_*` a correct
behavior, `test_err_*` an error. The body of the test (without the line that
only prepares the database) is copied into the contract, so what Roman reads
is what ran here and passed.
"""

from typing import Annotated

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.actions import (
    After,
    Before,
    Insert,
    SkipActionsOn,
    ValidateOnSave,
    after_event,
    before_event,
)
from beanie.bulk import BulkWriter
from beanie.database import Database
from beanie.exceptions import (
    BeanieError,
    CollectionNotInitializedError,
    DatabaseMismatchError,
    DocumentNotSavedError,
    ExternalError,
    QueryError,
)
from beanie.fields import Indexed, Link, WriteRules
from tests.support.database import unique_database_name


class Author(Document):
    name: str

    class Settings:
        name = "sample_insert_authors"


class Product(Document):
    name: Annotated[str, Indexed(unique=True)]
    price: float = 0
    note: str | None = None

    class Settings:
        name = "sample_insert_products"


# ------------------------------------------------------- correct behavior


async def test_ok_simple(fresh):
    await fresh(Product)
    product = Product(name="Tea", price=3.5)
    assert product.id is None  # a new object has no id yet
    result = await product.insert()
    assert result is product  # the same object comes back
    assert product.id is not None  # the id was made by insert()
    assert await Product.find_all().count() == 1
    stored = await Product.get(product.id)
    assert (stored.name, stored.price) == ("Tea", 3.5)


async def test_ok_defaults_and_none(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()  # price and note not given
    row = await Product.get_pymongo_collection().find_one({"_id": product.id})
    assert row["price"] == 0  # the default is written
    assert row["note"] is None  # None is written as null


async def test_ok_keep_nulls_false(fresh):
    class Trimmed(Document):
        name: str
        note: str | None = None

        class Settings:
            name = "sample_insert_trimmed"
            keep_nulls = False

    await fresh(Trimmed)
    doc = await Trimmed(name="a").insert()
    row = await Trimmed.get_pymongo_collection().find_one({"_id": doc.id})
    assert "note" not in row  # None fields are left out


async def test_ok_id_given(fresh):
    from bson import ObjectId

    await fresh(Product)
    wanted = ObjectId()
    product = await Product(id=wanted, name="Tea").insert()
    assert product.id == wanted  # an id that was given stays
    assert await Product.get(wanted) is not None


async def test_ok_custom_id_type(fresh):
    from uuid import UUID, uuid4

    from pydantic import Field

    class Coupon(Document):
        id: UUID = Field(default_factory=uuid4)
        code: str

        class Settings:
            name = "sample_insert_coupons"

    await fresh(Coupon)
    coupon = await Coupon(code="A1").insert()
    assert isinstance(coupon.id, UUID)  # your own id type is kept
    assert (await Coupon.get(coupon.id)).code == "A1"


async def test_ok_hooks_order(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "sample_insert_logged"

        @before_event(Insert)
        def before(self):
            seen.append(("before", self.id is not None))

        @after_event(Insert)
        def after(self):
            seen.append(("after", self.id is not None))

    await fresh(Logged)
    await Logged(name="a").insert()
    # the before hook runs first, then the write, then the after hook;
    # the id is already there in both
    assert seen == [("before", True), ("after", True)]


async def test_ok_before_hook_changes_the_row(fresh):
    class Stamped(Document):
        name: str
        stamp: str = ""

        class Settings:
            name = "sample_insert_stamped"

        @before_event(Insert)
        def put_stamp(self):
            self.stamp = "set by the hook"

    await fresh(Stamped)
    doc = await Stamped(name="a").insert()
    row = await Stamped.get_pymongo_collection().find_one({"_id": doc.id})
    assert row["stamp"] == "set by the hook"  # the change is written


async def test_ok_validate_on_save_hook_runs(fresh):
    seen = []

    class Checked(Document):
        name: str

        class Settings:
            name = "sample_insert_checked"

        @before_event(ValidateOnSave)
        def check(self):
            seen.append("validate")

        @before_event(Insert)
        def before(self):
            seen.append("insert")

    await fresh(Checked)
    await Checked(name="a").insert()
    assert seen == ["validate", "insert"]  # ValidateOnSave comes first


async def test_ok_skip_a_direction(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "sample_insert_skip"

        @before_event(Insert)
        def before(self):
            seen.append("before")

        @after_event(Insert)
        def after(self):
            seen.append("after")

    await fresh(Logged)
    await Logged(name="a").insert(skip_actions=[Before])
    assert seen == ["after"]  # only the Before hooks were skipped
    seen.clear()
    await Logged(name="b").insert(skip_actions=[After])
    assert seen == ["before"]


async def test_ok_skip_a_hook_by_name(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "sample_insert_skip_name"

        @before_event(Insert)
        def first(self):
            seen.append("first")

        @before_event(Insert)
        def second(self):
            seen.append("second")

    await fresh(Logged)
    await Logged(name="a").insert(skip_actions=["first"])
    assert seen == ["second"]  # the hook named "first" was skipped


async def test_ok_skip_all_actions_of_the_owner(fresh):
    seen = []

    class Logged(Document):
        name: str

        class Settings:
            name = "sample_insert_skip_owner"

        @before_event(Insert)
        def before(self):
            seen.append("before")

    await fresh(Logged)
    await Logged(name="a").insert(skip_actions_on=SkipActionsOn.OWNER)
    assert seen == []
    assert await Logged.find_all().count() == 1  # still written


async def test_ok_skip_actions_of_the_links_too(fresh):
    seen = []

    class Tag(Document):
        label: str

        class Settings:
            name = "sample_insert_tag"

        @before_event(Insert)
        def before(self):
            seen.append("tag")

    class Post(Document):
        title: str
        tag: Link[Tag]

        class Settings:
            name = "sample_insert_post"

    await fresh(Tag, Post)
    post = Post(title="a", tag=Tag(label="x"))
    await post.insert(
        link_rule=WriteRules.WRITE,
        skip_actions_on=SkipActionsOn.OWNER_AND_LINKS,
    )
    assert seen == []  # the hook of the linked Tag did not run
    assert await Tag.find_all().count() == 1  # but the Tag was written


async def test_ok_link_rule_write(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "sample_insert_books"

    await fresh(Author, Book)
    book = Book(title="B", author=Author(name="A"))
    await book.insert(link_rule=WriteRules.WRITE)
    assert await Author.find_all().count() == 1  # the author was written first
    assert await Book.find_all().count() == 1


async def test_ok_link_rule_write_saves_an_author_with_an_id(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "sample_insert_books2"

    await fresh(Author, Book)
    author = await Author(name="A").insert()
    author.name = "A changed"
    await Book(title="B", author=author).insert(link_rule=WriteRules.WRITE)
    stored = await Author.get(author.id)
    assert stored.name == "A changed"  # a stored linked document is saved


async def test_ok_link_rule_write_a_list_of_links(fresh):
    class Shelf(Document):
        books: list[Link[Author]]

        class Settings:
            name = "sample_insert_shelves"

    await fresh(Author, Shelf)
    shelf = Shelf(books=[Author(name="A"), Author(name="B")])
    await shelf.insert(link_rule=WriteRules.WRITE)
    assert await Author.find_all().count() == 2


async def test_ok_link_rule_default_with_a_stored_link(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "sample_insert_books3"

    await fresh(Author, Book)
    author = await Author(name="A").insert()  # stored before
    await Book(title="B", author=author).insert()  # DO_NOTHING is default
    assert await Author.find_all().count() == 1  # the author is not written


async def test_ok_revision_id(fresh):
    class Part(Document):
        name: str

        class Settings:
            name = "sample_insert_parts"
            use_revision = True

    await fresh(Part)
    part = await Part(name="a").insert()
    assert (
        part.beanie_state.revision_id is not None
    )  # a new revision id is made
    row = await Part.get_pymongo_collection().find_one({"_id": part.id})
    assert row["_revision_id"] is not None


async def test_ok_state_is_saved_after_insert(fresh):
    class Tracked(Document):
        name: str

        class Settings:
            name = "sample_insert_tracked"
            use_state_management = True

    await fresh(Tracked)
    doc = Tracked(name="a")
    await doc.insert()
    assert not doc.beanie_state.is_changed  # saved state = inserted values
    doc.name = "b"
    assert doc.beanie_state.changes() == {"name": "b"}


async def test_ok_session_and_transaction(fresh):
    database = await fresh(Product)
    async with database.client.start_session() as session:
        await session.start_transaction()
        await Product(name="in transaction").insert(session=session)
        await session.abort_transaction()  # roll back
    assert await Product.find_all().count() == 0  # nothing was kept


async def test_ok_use_database_block(fresh, cli):
    from beanie.database import add_database

    await fresh(Product)
    other = cli[unique_database_name("sample_insert_other")]
    await add_database(other, document_models=[Product])
    async with Database(other):
        await Product(name="in other").insert()
    assert await Product.find_all().count() == 0  # not the default database
    assert await other["sample_insert_products"].count_documents({}) == 1
    await cli.drop_database(other.name)


async def test_ok_create_is_the_same(fresh):
    await fresh(Product)
    product = await Product(name="Tea").create()
    assert product.id is not None
    assert await Product.find_all().count() == 1


async def test_ok_cache_is_cleared_by_an_insert(fresh):
    class Cached(Document):
        name: str

        class Settings:
            name = "sample_insert_cached"
            use_cache = True

    await fresh(Cached)
    await Cached(name="a").insert()
    assert len(await Cached.find_all().to_list()) == 1  # now cached
    await Cached(name="b").insert()
    assert len(await Cached.find_all().to_list()) == 2  # not the old answer


async def test_ok_failed_insert_puts_the_revision_back(fresh):
    class Part(Document):
        code: Annotated[str, Indexed(unique=True)]

        class Settings:
            name = "sample_insert_parts_failed"
            use_revision = True

    await fresh(Part)
    await Part(code="A").insert()
    second = Part(code="A")
    with pytest.raises(DuplicateKeyError):
        await second.insert()
    assert (
        second.beanie_state.revision_id is None
    )  # the new revision id was taken back
    assert second.id is not None  # the id stays, it is not in the database
    assert await Part.find_all().count() == 1


# ------------------------------------------------------------------ errors


async def test_err_duplicate_unique_index(fresh):
    await fresh(Product)
    await Product(name="Tea").insert()
    with pytest.raises(DuplicateKeyError) as caught:
        await Product(name="Tea").insert()  # the same unique name
    assert isinstance(caught.value, ExternalError)  # and a BeanieError
    assert "name_1" in str(
        caught.value.__cause__
    )  # the driver names the index
    assert await Product.find_all().count() == 1  # nothing was written


async def test_err_the_same_object_twice(fresh):
    await fresh(Product)
    product = await Product(name="Tea").insert()
    with pytest.raises(DuplicateKeyError) as caught:
        await product.insert()  # the _id is already in the collection
    assert "_id_" in str(caught.value.__cause__)


async def test_err_skip_actions_and_skip_actions_on_together(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="cannot go together"):
        await Product(name="a").insert(
            skip_actions=[Before], skip_actions_on=SkipActionsOn.OWNER
        )
    assert await Product.find_all().count() == 0


async def test_err_wrong_skip_actions_on_value(fresh):
    await fresh(Product)
    with pytest.raises(QueryError, match="skip_actions_on must be"):
        await Product(name="a").insert(skip_actions_on="EVERYTHING")
    assert await Product.find_all().count() == 0


async def test_err_validation_on_save(fresh):
    from pydantic import ValidationError, field_validator

    class Checked(Document):
        price: float

        class Settings:
            name = "sample_insert_validated"
            validate_on_save = True

        @field_validator("price")
        @classmethod
        def not_negative(cls, value):
            if value < 0:
                raise ValueError("price must not be negative")
            return value

    await fresh(Checked)
    doc = Checked(price=1)
    doc.price = -5  # assignment is not checked, so the object is wrong now
    with pytest.raises(ValidationError, match="must not be negative"):
        await doc.insert()  # validate_on_save checks it before the write
    assert await Checked.find_all().count() == 0


async def test_err_linked_document_without_id_and_no_link_rule(fresh):
    class Book(Document):
        title: str
        author: Link[Author]

        class Settings:
            name = "sample_insert_books4"

    await fresh(Author, Book)
    book = Book(title="B", author=Author(name="A"))  # the author is new
    with pytest.raises(DocumentNotSavedError, match="without id"):
        await book.insert()  # DO_NOTHING cannot point to a missing row
    assert await Book.find_all().count() == 0


async def test_err_before_hook_raises(fresh):
    class Refusing(Document):
        name: str

        class Settings:
            name = "sample_insert_refusing"

        @before_event(Insert)
        def refuse(self):
            raise RuntimeError("not allowed")

    await fresh(Refusing)
    with pytest.raises(RuntimeError, match="not allowed"):
        await Refusing(name="a").insert()
    assert await Refusing.find_all().count() == 0  # nothing was written


async def test_err_after_hook_raises(fresh):
    class Late(Document):
        name: str

        class Settings:
            name = "sample_insert_late"

        @after_event(Insert)
        def fail(self):
            raise RuntimeError("too late")

    await fresh(Late)
    with pytest.raises(RuntimeError, match="too late"):
        await Late(name="a").insert()
    assert await Late.find_all().count() == 1  # the row is already written


async def test_err_model_not_initialized():
    class Unready(Document):
        name: str

    doc = Unready(name="a")  # a document can be made before init_beanie
    with pytest.raises(CollectionNotInitializedError) as caught:
        await doc.insert()
    assert isinstance(caught.value, BeanieError)
    assert "is not set up" in str(caught.value)


async def test_err_database_not_prepared(fresh, cli):
    await fresh(Product)
    other = cli[unique_database_name("sample_insert_unprepared")]
    async with Database(other):
        with pytest.raises(DatabaseMismatchError, match="add_database"):
            await Product(name="a").insert()


async def test_err_only_keywords_are_taken(fresh):
    await fresh(Product)
    with pytest.raises(TypeError, match="positional"):
        await Product(name="a").insert(WriteRules.WRITE)  # not by position


async def test_ok_bulk_writer_queues_and_returns_self(fresh):
    await fresh(Product)
    writer = BulkWriter()
    product = Product(name="a")
    result = await product.insert(bulk_writer=writer)
    assert result is product
    assert product.id is not None
    assert await Product.find_all().count() == 0  # queued; not sent yet
    await writer.commit()
    assert await Product.find_all().count() == 1


async def test_err_wrong_item_in_skip_actions_is_refused(fresh):
    await fresh(Product)
    with pytest.raises(QueryError):
        await Product(name="a").insert(skip_actions=[5])
    assert await Product.find_all().count() == 0  # nothing is written
