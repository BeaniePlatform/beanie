"""insert_many with link_rule=WriteRules.WRITE (row L9): the plan over all
objects, the linked documents written once and before the owners, the owners
in one insert per collection, the back linked documents after the owners, the
hooks once per object."""

from typing import Annotated

import pytest
from bson import ObjectId
from pydantic import Field
from pymongo.errors import BulkWriteError

from beanie import Document
from beanie.actions import (
    Insert,
    Save,
    Update,
    after_event,
    before_event,
)
from beanie.exceptions import DocumentNotSavedError, QueryError
from beanie.fields import BackLink, Indexed, Link, WriteRules
from tests.support.database import init, require_replica_set

pytestmark = pytest.mark.feature

CALLS: list[str] = []


class Customer(Document):
    name: str = ""

    @before_event(Insert)
    def c_before_insert(self):
        CALLS.append(f"customer-before-insert:{self.name}")

    @after_event(Insert)
    def c_after_insert(self):
        CALLS.append(f"customer-after-insert:{self.name}")

    @before_event(Save)
    def c_before_save(self):
        CALLS.append(f"customer-before-save:{self.name}")

    @before_event(Update)
    def c_before_update(self):
        CALLS.append(f"customer-before-update:{self.name}")


class Order(Document):
    number: Annotated[int, Indexed(unique=True)] = 0
    customer: Link[Customer] | None = None
    customers: list[Link[Customer]] = Field(default_factory=list)

    @before_event(Insert)
    def o_before_insert(self):
        CALLS.append(f"order-before-insert:{self.number}")
        if self.number < 0:
            raise ValueError("stop")

    @after_event(Insert)
    def o_after_insert(self):
        CALLS.append(f"order-after-insert:{self.number}")


class Author(Document):
    name: str = ""
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class Book(Document):
    title: str = ""
    author: Link[Author] | None = None

    @before_event(Insert)
    def b_before_insert(self):
        CALLS.append(f"book-before-insert:{self.title}")


class Plain(Document):
    n: int = 0


class Slugged(Document):
    title: str = ""
    slug: str = ""

    @before_event(Insert)
    def make_slug(self):
        self.slug = self.title.lower()


class Seen(Document):
    n: int = 0

    @before_event(Insert)
    def look_before(self):
        CALLS.append(f"seen-before:{self.id}")

    @after_event(Insert)
    def look_after(self):
        CALLS.append(f"seen-after:{self.id}")


@pytest.fixture(autouse=True)
def _clean_calls():
    CALLS.clear()
    yield
    CALLS.clear()


@pytest.fixture
async def database():
    async with init(Customer, Order) as database:
        yield database


@pytest.fixture
async def author_database():
    async with init(Author, Book) as database:
        yield database


@pytest.fixture
async def plain_database():
    async with init(Customer, Order, Plain) as database:
        yield database


@pytest.fixture
async def slugged_database():
    async with init(Slugged) as database:
        yield database


@pytest.fixture
async def seen_database():
    async with init(Seen) as database:
        yield database


async def count(model) -> int:
    return await model.get_pymongo_collection().count_documents({})


async def test_linked_documents_are_written_before_the_owners(database):
    ann, bob = Customer(name="ann"), Customer(name="bob")
    orders = [
        Order(number=1, customer=ann),
        Order(number=2, customer=bob),
    ]
    result = await Order.insert_many(orders, link_rule=WriteRules.WRITE)
    assert len(result.inserted_ids) == 2
    assert await count(Customer) == 2
    stored = await Order.find(fetch_links=True).sort("number").to_list()
    assert [o.customer.name for o in stored] == ["ann", "bob"]


async def test_one_linked_document_in_two_owners_is_written_once(database):
    ann = Customer(name="ann")
    await Order.insert_many(
        [Order(number=1, customer=ann), Order(number=2, customer=ann)],
        link_rule=WriteRules.WRITE,
    )
    assert await count(Customer) == 1
    assert CALLS.count("customer-before-insert:ann") == 1
    assert CALLS.count("customer-after-insert:ann") == 1


async def test_a_linked_document_that_is_stored_already_is_saved(database):
    ann = await Customer(name="ann").insert()
    ann.name = "anna"
    CALLS.clear()
    await Order.insert_many(
        [Order(number=1, customer=ann)], link_rule=WriteRules.WRITE
    )
    assert await count(Customer) == 1
    assert (await Customer.get(ann.id)).name == "anna"
    assert CALLS.count("customer-before-save:anna") == 1
    assert "customer-before-insert:anna" not in CALLS


async def test_a_new_linked_document_runs_only_the_insert_hooks(database):
    await Order.insert_many(
        [Order(number=1, customer=Customer(name="ann"))],
        link_rule=WriteRules.WRITE,
    )
    assert "customer-before-save:ann" not in CALLS
    assert "customer-before-update:ann" not in CALLS
    assert "customer-before-insert:ann" in CALLS


async def test_lists_of_links_and_empty_lists(database):
    ann, bob = Customer(name="ann"), Customer(name="bob")
    await Order.insert_many(
        [
            Order(number=1, customers=[ann, bob]),
            Order(number=2, customers=[]),
            Order(number=3, customers=[bob]),
        ],
        link_rule=WriteRules.WRITE,
    )
    assert await count(Customer) == 2
    assert await count(Order) == 3


async def test_back_linked_documents_are_written_after_the_owners(
    author_database,
):
    first, second = Author(name="a1"), Author(name="a2")
    first.books = [
        Book(title="b1", author=first),
        Book(title="b2", author=first),
    ]
    second.books = [Book(title="b3", author=second)]
    await Author.insert_many([first, second], link_rule=WriteRules.WRITE)
    assert await count(Author) == 2
    assert await count(Book) == 3
    stored = await Author.find(fetch_links=True).sort("name").to_list()
    assert [sorted(b.title for b in a.books) for a in stored] == [
        ["b1", "b2"],
        ["b3"],
    ]


async def test_the_ids_of_the_owners_are_set_in_the_order_of_the_list(
    database,
):
    orders = [Order(number=n) for n in (3, 1, 2)]
    result = await Order.insert_many(orders)
    assert [o.id for o in orders] == list(result.inserted_ids)
    assert [(await Order.get(i)).number for i in result.inserted_ids] == [
        3,
        1,
        2,
    ]


async def test_an_empty_list_of_owners_is_the_same_error(database):
    with pytest.raises(QueryError, match="at least one") as raised:
        await Order.insert_many([], link_rule=WriteRules.WRITE)
    assert "insert_many needs at least one document" in str(raised.value)
    assert raised.value.beanie_hint == (
        "Pass a list with at least one document, or skip the call when the "
        "list is empty."
    )


async def test_an_element_of_another_class_is_the_same_error(plain_database):
    with pytest.raises(QueryError, match="element 1"):
        await Order.insert_many(
            [Order(number=1), Plain()], link_rule=WriteRules.WRITE
        )
    assert await count(Order) == 0


async def test_without_a_link_rule_links_are_not_written(database):
    ann = await Customer(name="ann").insert()
    ann.name = "changed"
    CALLS.clear()
    await Order.insert_many([Order(number=1, customer=ann)])
    assert (await Customer.get(ann.id)).name == "ann"
    assert not [c for c in CALLS if c.startswith("customer")]


async def test_a_new_linked_document_without_a_link_rule_is_refused(database):
    with pytest.raises(DocumentNotSavedError):
        await Order.insert_many(
            [Order(number=1, customer=Customer(name="ann"))]
        )
    assert await count(Order) == 0


async def test_a_failure_of_the_owners_leaves_the_linked_written(database):
    await Order(number=7).insert()
    with pytest.raises(BulkWriteError):
        await Order.insert_many(
            [Order(number=7, customer=Customer(name="ann"))],
            link_rule=WriteRules.WRITE,
        )
    assert await count(Customer) == 1
    assert await count(Order) == 1


@pytest.mark.replica_set
async def test_a_transaction_is_all_or_nothing(database):
    await require_replica_set(database.client)
    await Order(number=7).insert()
    async with database.client.start_session() as session:
        with pytest.raises(BulkWriteError):
            async with await session.start_transaction():
                await Order.insert_many(
                    [Order(number=7, customer=Customer(name="ann"))],
                    link_rule=WriteRules.WRITE,
                    session=session,
                )
    assert await count(Customer) == 0
    assert await count(Order) == 1


@pytest.mark.replica_set
async def test_the_session_is_used_for_the_linked_documents(database):
    await require_replica_set(database.client)
    async with (
        database.client.start_session() as session,
        await session.start_transaction(),
    ):
        await Order.insert_many(
            [Order(number=1, customer=Customer(name="ann"))],
            link_rule=WriteRules.WRITE,
            session=session,
        )
        assert await count(Customer) == 0
    assert await count(Customer) == 1


async def test_a_cycle_between_owner_and_linked_ends(author_database):
    author = Author(name="a")
    book = Book(title="b", author=author)
    author.books = [book]
    await Author.insert_many([author], link_rule=WriteRules.WRITE)
    assert await count(Author) == 1
    assert await count(Book) == 1


async def test_an_owner_that_is_also_linked_is_written_once(database):
    ann = Customer(name="ann")
    orders = [Order(number=1, customer=ann), Order(number=2)]
    await Order.insert_many(orders, link_rule=WriteRules.WRITE)
    assert await count(Order) == 2
    assert await count(Customer) == 1


async def test_the_owners_run_their_insert_hooks_once_each(database):
    await Order.insert_many([Order(number=1), Order(number=2)])
    assert CALLS == [
        "order-before-insert:1",
        "order-before-insert:2",
        "order-after-insert:1",
        "order-after-insert:2",
    ]


async def test_before_hooks_in_the_plan_after_hooks_after_the_write(database):
    await Order.insert_many(
        [Order(number=1, customer=Customer(name="ann"))],
        link_rule=WriteRules.WRITE,
    )
    assert CALLS.index("order-before-insert:1") < CALLS.index(
        "order-after-insert:1"
    )
    befores = [c for c in CALLS if "before" in c]
    afters = [c for c in CALLS if "after" in c]
    assert [*befores, *afters] == CALLS or CALLS[: len(befores)] == befores


async def test_a_hook_that_raises_sends_nothing(database):
    with pytest.raises(ValueError, match="stop"):
        await Order.insert_many(
            [Order(number=-1, customer=Customer(name="ann"))],
            link_rule=WriteRules.WRITE,
        )
    assert await count(Order) == 0
    assert await count(Customer) == 0


async def test_a_hook_may_change_a_field_before_the_write(slugged_database):
    await Slugged.insert_many([Slugged(title="ABC")])
    assert (await Slugged.find_one()).slug == "abc"


async def test_a_mass_insert_runs_the_hooks_for_every_object(database):
    orders = [Order(number=n) for n in range(1, 201)]
    await Order.insert_many(orders)
    assert CALLS.count("order-after-insert:200") == 1
    assert len([c for c in CALLS if c.startswith("order-before")]) == 200
    assert await count(Order) == 200


async def test_hooks_of_the_linked_ones_once_per_object(database):
    ann = Customer(name="ann")
    await Order.insert_many(
        [Order(number=n, customer=ann) for n in (1, 2, 3)],
        link_rule=WriteRules.WRITE,
    )
    assert CALLS.count("customer-before-insert:ann") == 1
    assert CALLS.count("customer-after-insert:ann") == 1
    assert CALLS.count("order-before-insert:1") == 1


async def test_owner_ids_are_set_for_the_after_hooks(seen_database):
    await Seen.insert_many([Seen(n=1), Seen(n=2)])
    after = [call for call in CALLS if call.startswith("seen-after:")]
    assert len(after) == 2
    assert all(call != "seen-after:None" for call in after)


async def test_after_a_failed_write_the_object_keeps_an_id_that_is_not_stored(
    database,
):
    await Order(number=7).insert()
    failing = Order(number=7)
    good = Order(number=8)
    with pytest.raises(BulkWriteError):
        await Order.insert_many([failing, good])
    assert failing.id is not None
    assert good.id is not None
    assert await Order.get(failing.id) is None
    assert await count(Order) == 1


async def test_a_back_linked_document_points_at_the_new_id_of_the_owner(
    author_database,
):
    author = Author(name="a")
    book = Book(title="b", author=author)
    author.books = [book]
    await Author.insert_many([author], link_rule=WriteRules.WRITE)
    stored = await Book.find_one(Book.title == "b", fetch_links=True)
    assert stored.author.id == author.id
    assert author.id is not None


async def test_the_hooks_of_an_owner_see_the_id(seen_database):
    # the id is made before the before hooks run
    await Seen.insert_many([Seen(n=1)])
    assert CALLS[0].startswith("seen-before:")
    assert CALLS[0] != "seen-before:None"
    assert CALLS[1].startswith("seen-after:")
    assert CALLS[1] != "seen-after:None"


async def test_an_id_that_is_given_is_kept(database):
    wanted = ObjectId()
    order = Order(number=1)
    order.id = wanted
    result = await Order.insert_many([order])
    assert result.inserted_ids == [wanted]
    assert order.id == wanted
