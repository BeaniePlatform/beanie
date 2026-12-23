"""What a write or a delete of a document with back links does: the back
linked documents are written only with `WriteRules.WRITE`, deleted only with
`DeleteRules.DELETE_LINKS`, and a fetched back link stays loaded after a
`save()`. Classes that point at each other initialize in any order."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, DeleteRules, Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Order(Document):
    customer: Link["Customer"]
    status: str = "TEST"


class Customer(Document):
    order: BackLink[Order] = Field(
        json_schema_extra={"original_field": "customer"}
    )
    visits: int = 1


class Book(Document):
    authors: list[Link["Author"]]
    status: str = "TEST"


class Author(Document):
    books: list[BackLink[Book]] = Field(
        json_schema_extra={"original_field": "authors"}
    )
    visits: int = 1


class House(Document):
    name: str
    door: Link["Door"]
    owners: list[Link["Person"]]


class Door(Document):
    height: int = 2
    width: int = 1
    house: BackLink[House] = Field(
        json_schema_extra={"original_field": "door"}
    )


class Person(Document):
    name: str
    house: list[BackLink[House]] = Field(
        json_schema_extra={"original_field": "owners"}
    )


@pytest.fixture
async def customer_and_order():
    async with init(Order, Customer):
        customer = Customer()
        await customer.insert()
        order = Order(customer=customer)
        await order.insert()
        yield order, customer


@pytest.fixture
async def author_and_book():
    async with init(Book, Author):
        author = Author()
        await author.insert()
        book = Book(authors=[author])
        await book.insert()
        yield book, author


class TestReplace:
    async def test_do_nothing(self, customer_and_order):
        _order, customer = customer_and_order
        customer.order.status = "new value"
        await customer.replace()
        found = await Customer.get(customer.id, fetch_links=True)
        assert found.order.status == "TEST"

    async def test_do_nothing_list(self, author_and_book):
        _book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        for book in author.books:
            book.status = "new value"
        await author.replace()
        found = await Author.get(author.id, fetch_links=True)
        for book in found.books:
            assert book.status == "TEST"

    async def test_write(self, customer_and_order):
        _order, customer = customer_and_order
        customer = await Customer.get(customer.id, fetch_links=True)
        customer.order.status = "new value"
        await customer.replace(link_rule=WriteRules.WRITE)
        found = await Customer.get(customer.id, fetch_links=True)
        assert found.order.status == "new value"

    async def test_do_nothing_write_list(self, author_and_book):
        _book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        for book in author.books:
            book.status = "new value"
        await author.replace(link_rule=WriteRules.WRITE)
        found = await Author.get(author.id, fetch_links=True)
        for book in found.books:
            assert book.status == "new value"


class TestSave:
    async def test_do_nothing(self, customer_and_order):
        _order, customer = customer_and_order
        customer.order.status = "new value"
        await customer.save()
        found = await Customer.get(customer.id, fetch_links=True)
        assert found.order.status == "TEST"

    async def test_do_nothing_list(self, author_and_book):
        _book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        for book in author.books:
            book.status = "new value"
        await author.save()
        found = await Author.get(author.id, fetch_links=True)
        for book in found.books:
            assert book.status == "TEST"

    async def test_write(self, customer_and_order):
        _order, customer = customer_and_order
        customer = await Customer.get(customer.id, fetch_links=True)
        customer.order.status = "new value"
        await customer.save(link_rule=WriteRules.WRITE)
        found = await Customer.get(customer.id, fetch_links=True)
        assert found.order.status == "new value"

    async def test_write_list(self, author_and_book):
        _book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        for book in author.books:
            book.status = "new value"
        await author.save(link_rule=WriteRules.WRITE)
        found = await Author.get(author.id, fetch_links=True)
        for book in found.books:
            assert book.status == "new value"

    async def test_save_preserves_fetched_back_link(self, customer_and_order):
        """Fetched BackLink must not revert to a reference after save().

        Regression test for https://github.com/BeanieODM/beanie/issues/1006.
        """
        order, customer = customer_and_order
        customer = await Customer.get(customer.id, fetch_links=True)
        assert isinstance(customer.order, Order)

        customer.visits = 42
        await customer.save()

        assert isinstance(customer.order, Order)
        assert customer.order.id == order.id

    async def test_save_preserves_fetched_list_back_link(
        self, author_and_book
    ):
        """Fetched list BackLinks must not revert to references after save().

        Regression test for https://github.com/BeanieODM/beanie/issues/1006.
        """
        _, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        assert len(author.books) == 1
        for book in author.books:
            assert isinstance(book, Book)

        author.visits = 42
        await author.save()

        assert len(author.books) == 1
        for book in author.books:
            assert isinstance(book, Book)


class TestDelete:
    async def test_do_nothing(self, customer_and_order):
        order, customer = customer_and_order
        customer = await Customer.get(customer.id, fetch_links=True)
        await customer.delete()
        assert await Order.get(order.id, fetch_links=True) is not None

    async def test_do_nothing_list(self, author_and_book):
        book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        await author.delete()
        assert await Book.get(book.id, fetch_links=True) is not None

    async def test_delete_links(self, customer_and_order):
        order, customer = customer_and_order
        customer = await Customer.get(customer.id, fetch_links=True)
        await customer.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await Order.get(order.id, fetch_links=True) is None

    async def test_delete_links_list(self, author_and_book):
        book, author = author_and_book
        author = await Author.get(author.id, fetch_links=True)
        await author.delete(link_rule=DeleteRules.DELETE_LINKS)
        assert await Book.get(book.id, fetch_links=True) is None


async def test_classes_that_point_at_each_other_init_in_reversed_order():
    async with init(Door, House, Person):
        pass
