"""Scenario tests for Links, BackLinks, 3-level polymorphic links,
non-ObjectId (UUID, int, str) link targets, and Optional[Link] save_changes
(odm-core.md ODM-05, ODM-31, ODM-32, ODM-33)."""

from uuid import UUID, uuid4

import pytest
from bson import Binary, DBRef
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Author(Document):
    name: str
    books: list[BackLink["Book"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class Book(Document):
    title: str
    author: Link[Author]


class Vehicle(Document):
    label: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class ElectricCar(Car):
    battery_kwh: int


class Fleet(Document):
    name: str
    lead: Link[Vehicle]
    vehicles: list[Link[Vehicle]] = Field(default_factory=list)


class Customer(Document):
    name: str


class OrderKeepNulls(Document):
    code: str
    customer: Link[Customer] | None = None

    class Settings:
        use_state_management = True
        keep_nulls = True


class OrderDropNulls(Document):
    code: str
    customer: Link[Customer] | None = None

    class Settings:
        use_state_management = True
        keep_nulls = False


class UuidAuthor(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str
    books: list[BackLink["UuidBook"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class UuidBook(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str
    author: Link[UuidAuthor]
    coauthor: Link[UuidAuthor] | None = None
    reviewers: list[Link[UuidAuthor]] = Field(default_factory=list)

    class Settings:
        use_state_management = True


class IntAuthor(Document):
    id: int
    name: str
    books: list[BackLink["IntBook"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class IntBook(Document):
    id: int
    title: str
    author: Link[IntAuthor]


class StrAuthor(Document):
    id: str
    name: str
    books: list[BackLink["StrBook"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class StrBook(Document):
    id: str
    title: str
    author: Link[StrAuthor]


class UuidAsset(Document):
    id: UUID = Field(default_factory=uuid4)
    label: str

    class Settings:
        is_root = True


class UuidFolder(Document):
    id: UUID = Field(default_factory=uuid4)
    item: Link[UuidAsset]


async def test_link_and_backlink_write_fetch_and_cascade_delete():
    async with init(Author, Book):
        book = await Book(
            title="Analytical Engine",
            author=Author(name="Ada"),
        ).insert(link_rule=WriteRules.WRITE)

        assert await Author.count() == 1
        assert await Book.count() == 1

        fetched = await Book.find_one(Book.id == book.id, fetch_links=True)
        assert fetched is not None
        assert isinstance(fetched.author, Author)
        assert fetched.author.name == "Ada"

        unfetched = await Book.get(book.id)
        assert unfetched is not None
        await unfetched.fetch_link(Book.author)
        assert isinstance(unfetched.author, Author)
        assert unfetched.author.name == "Ada"

        loaded_author = await Author.find_one(
            Author.name == "Ada", fetch_links=True
        )
        assert loaded_author is not None
        assert len(loaded_author.books) == 1
        assert isinstance(loaded_author.books[0], Book)
        assert loaded_author.books[0].id == book.id
        assert loaded_author.books[0].title == "Analytical Engine"

        await fetched.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await Book.count() == 0
        assert await Author.count() == 0


async def test_three_level_polymorphic_link_resolves_electric_car():
    async with init(Vehicle, Car, ElectricCar, Fleet):
        ev = await ElectricCar(
            label="Model EV", doors=4, battery_kwh=82
        ).insert()
        sedan = await Car(label="Sedan", doors=4).insert()
        fleet = await Fleet(
            name="City Fleet",
            lead=ev,
            vehicles=[ev, sedan],
        ).insert()

        loaded = await Fleet.find_one(Fleet.id == fleet.id, fetch_links=True)
        assert loaded is not None
        assert type(loaded.lead) is ElectricCar
        assert loaded.lead.id == ev.id
        assert loaded.lead.label == "Model EV"
        assert loaded.lead.doors == 4
        assert loaded.lead.battery_kwh == 82

        assert [type(v) for v in loaded.vehicles] == [ElectricCar, Car]
        assert loaded.vehicles[0].battery_kwh == 82
        assert loaded.vehicles[1].doors == 4


async def test_optional_link_reassign_and_clear_via_save_changes():
    async with init(Customer, OrderKeepNulls, OrderDropNulls):
        first_customer = await Customer(name="Alice").insert()
        second_customer = await Customer(name="Bob").insert()

        for order_cls, expect_key_present in (
            (OrderKeepNulls, True),
            (OrderDropNulls, False),
        ):
            order = await order_cls(
                code="ORD-1", customer=first_customer
            ).insert()

            order.customer = second_customer
            await order.save_changes()

            reassigned = await order_cls.find_one(
                order_cls.id == order.id, fetch_links=True
            )
            assert reassigned is not None
            assert isinstance(reassigned.customer, Customer)
            assert reassigned.customer.id == second_customer.id
            assert reassigned.customer.name == "Bob"

            reassigned.customer = None
            await reassigned.save_changes()

            raw_row = await order_cls.find_one(order_cls.id == order.id).raw()
            assert raw_row is not None
            if expect_key_present:
                assert "customer" in raw_row
                assert raw_row["customer"] is None
            else:
                assert "customer" not in raw_row

            cleared = await order_cls.find_one(
                order_cls.id == order.id, fetch_links=True
            )
            assert cleared is not None
            assert cleared.customer is None


async def test_uuid_link_and_backlink_end_to_end():
    async with init(UuidAuthor, UuidBook):
        ada = UuidAuthor(name="Ada")
        grace = UuidAuthor(name="Grace")
        alan = await UuidAuthor(name="Alan").insert()
        book = await UuidBook(
            title="Analytical Engine",
            author=ada,
            coauthor=grace,
            reviewers=[grace, alan],
        ).insert(link_rule=WriteRules.WRITE)

        assert isinstance(book.id, UUID)
        assert isinstance(ada.id, UUID)
        assert await UuidAuthor.count() == 3
        assert await UuidBook.count() == 1

        author_collection = UuidAuthor.beanie_model.collection_name
        raw_book = await UuidBook.find_one(UuidBook.id == book.id).raw()
        assert raw_book is not None
        assert raw_book["author"] == DBRef(
            author_collection, Binary.from_uuid(ada.id)
        )
        assert raw_book["coauthor"] == DBRef(
            author_collection, Binary.from_uuid(grace.id)
        )
        assert raw_book["reviewers"] == [
            DBRef(author_collection, Binary.from_uuid(grace.id)),
            DBRef(author_collection, Binary.from_uuid(alan.id)),
        ]

        fetched = await UuidBook.find_one(
            UuidBook.id == book.id, fetch_links=True
        )
        assert fetched is not None
        assert isinstance(fetched.author, UuidAuthor)
        assert fetched.author.id == ada.id
        assert fetched.author.name == "Ada"
        assert isinstance(fetched.coauthor, UuidAuthor)
        assert fetched.coauthor.id == grace.id
        assert [r.id for r in fetched.reviewers] == [grace.id, alan.id]

        unfetched = await UuidBook.get(book.id)
        assert unfetched is not None
        assert isinstance(unfetched.author, Link)
        assert unfetched.author.ref.id == ada.id
        await unfetched.fetch_link(UuidBook.author)
        await unfetched.fetch_link(UuidBook.coauthor)
        await unfetched.fetch_link(UuidBook.reviewers)
        assert isinstance(unfetched.author, UuidAuthor)
        assert unfetched.author.id == ada.id
        assert isinstance(unfetched.coauthor, UuidAuthor)
        assert unfetched.coauthor.id == grace.id
        assert all(isinstance(r, UuidAuthor) for r in unfetched.reviewers)
        assert [r.id for r in unfetched.reviewers] == [grace.id, alan.id]

        by_link_id = await UuidBook.find_one(UuidBook.author.id == ada.id)
        assert by_link_id is not None
        assert by_link_id.id == book.id

        by_link_name = await UuidBook.find_one(
            UuidBook.author.name == "Ada", fetch_links=True
        )
        assert by_link_name is not None
        assert by_link_name.id == book.id

        loaded_author = await UuidAuthor.find_one(
            UuidAuthor.id == ada.id, fetch_links=True
        )
        assert loaded_author is not None
        assert len(loaded_author.books) == 1
        assert isinstance(loaded_author.books[0], UuidBook)
        assert loaded_author.books[0].id == book.id
        assert loaded_author.books[0].title == "Analytical Engine"

        unfetched_author = await UuidAuthor.get(ada.id)
        assert unfetched_author is not None
        await unfetched_author.fetch_link(UuidAuthor.books)
        assert len(unfetched_author.books) == 1
        assert isinstance(unfetched_author.books[0], UuidBook)
        assert unfetched_author.books[0].id == book.id

        fetched.title = "Notes on the Engine"
        fetched.coauthor = alan
        await fetched.save_changes()

        updated = await UuidBook.find_one(
            UuidBook.id == book.id, fetch_links=True
        )
        assert updated is not None
        assert updated.title == "Notes on the Engine"
        assert isinstance(updated.coauthor, UuidAuthor)
        assert updated.coauthor.id == alan.id

        updated.coauthor = None
        await updated.save()

        saved = await UuidBook.find_one(
            UuidBook.id == book.id, fetch_links=True
        )
        assert saved is not None
        assert saved.coauthor is None

        await saved.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await UuidBook.count() == 0
        assert await UuidAuthor.count() == 0


@pytest.mark.parametrize(
    "author_cls, book_cls, author_id, book_id",
    [
        pytest.param(IntAuthor, IntBook, 101, 202, id="int-id"),
        pytest.param(StrAuthor, StrBook, "author-ada", "book-1", id="str-id"),
    ],
)
async def test_int_and_str_link_and_backlink_end_to_end(
    author_cls, book_cls, author_id, book_id
):
    async with init(author_cls, book_cls):
        author = author_cls(id=author_id, name="Ada")
        book = await book_cls(
            id=book_id,
            title="Analytical Engine",
            author=author,
        ).insert(link_rule=WriteRules.WRITE)

        assert book.id == book_id
        assert await author_cls.count() == 1
        assert await book_cls.count() == 1

        fetched = await book_cls.find_one(
            book_cls.id == book_id, fetch_links=True
        )
        assert fetched is not None
        assert isinstance(fetched.author, author_cls)
        assert fetched.author.id == author_id
        assert fetched.author.name == "Ada"

        unfetched = await book_cls.get(book_id)
        assert unfetched is not None
        await unfetched.fetch_link(book_cls.author)
        assert isinstance(unfetched.author, author_cls)
        assert unfetched.author.id == author_id

        by_link_id = await book_cls.find_one(book_cls.author.id == author_id)
        assert by_link_id is not None
        assert by_link_id.id == book_id

        by_link_name = await book_cls.find_one(
            book_cls.author.name == "Ada", fetch_links=True
        )
        assert by_link_name is not None
        assert by_link_name.id == book_id

        loaded_author = await author_cls.find_one(
            author_cls.id == author_id, fetch_links=True
        )
        assert loaded_author is not None
        assert len(loaded_author.books) == 1
        assert isinstance(loaded_author.books[0], book_cls)
        assert loaded_author.books[0].id == book_id

        fetched.title = "Updated Engine"
        await fetched.save()
        reloaded = await book_cls.get(book_id)
        assert reloaded is not None
        assert reloaded.title == "Updated Engine"

        await fetched.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await book_cls.count() == 0
        assert await author_cls.count() == 0


async def test_uuid_dangling_link_on_root_family_returns_unfetched_link():
    async with init(UuidAsset, UuidFolder):
        asset = await UuidAsset(label="Spec").insert()
        folder = await UuidFolder(item=asset).insert()
        await asset.delete()

        reloaded = await UuidFolder.get(folder.id)
        assert reloaded is not None
        await reloaded.fetch_link(UuidFolder.item)
        assert isinstance(reloaded.item, Link)
        assert reloaded.item.ref.id == asset.id
