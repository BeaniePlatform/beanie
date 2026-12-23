"""A back link holds the documents that point at the document: loaded by
`get(..., fetch_links=True)`, by `fetch_link()` and by `fetch_all_links()`,
for a single back link and for a list of them, also nested."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.fields import BackLink, Link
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


class Page(Document):
    binder: Link["Binder"]
    text: str

    class Settings:
        max_nesting_depths_per_field = {"binder": 0}


class Binder(Document):
    page: BackLink[Page] = Field(
        json_schema_extra={"original_field": "binder"}
    )
    number: int

    class Settings:
        max_nesting_depths_per_field = {"page": 5}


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


async def test_a_single_back_link_is_loaded_with_fetch_links(
    customer_and_order,
):
    order, customer = customer_and_order
    customer = await Customer.get(customer.id, fetch_links=True)
    assert customer.order.id == order.id
    assert customer.order.customer.id == customer.id


async def test_a_list_of_back_links_is_loaded_with_fetch_links(
    author_and_book,
):
    book, author = author_and_book
    author = await Author.get(author.id, fetch_links=True)
    assert author.books[0].id == book.id
    assert author.books[0].authors[0].id == author.id


async def test_back_links_load_as_deep_as_the_depth_of_the_field():
    async with init(Page, Binder):
        binder = Binder(number=1)
        await binder.insert()
        page = Page(binder=binder, text="TEST")
        await page.insert()

        found = await Page.get(page.id, fetch_links=True)
        assert isinstance(found.binder, Link)
        found.binder = await found.binder.fetch()
        assert found.binder.number == 1

        binder = await Binder.get(binder.id, fetch_links=True)
        assert binder.page.binder.page.binder.page.id == page.id
        assert isinstance(binder.page.binder.page.binder.page.binder, Link)


async def test_fetch_link_fills_a_single_back_link(customer_and_order):
    """Regression test for https://github.com/BeanieODM/beanie/issues/885."""
    order, customer = customer_and_order
    assert isinstance(customer.order, BackLink)

    await customer.fetch_link("order")
    assert isinstance(customer.order, Order)
    assert customer.order.id == order.id


async def test_fetch_link_fills_a_list_of_back_links(author_and_book):
    """Regression test for https://github.com/BeanieODM/beanie/issues/885."""
    book, author = author_and_book
    await author.fetch_link("books")
    assert len(author.books) == 1
    assert isinstance(author.books[0], Book)
    assert author.books[0].id == book.id


async def test_fetch_all_links_fills_the_back_links(customer_and_order):
    """Regression test for https://github.com/BeanieODM/beanie/issues/885."""
    order, customer = customer_and_order
    assert isinstance(customer.order, BackLink)

    await customer.fetch_all_links()
    assert isinstance(customer.order, Order)
    assert customer.order.id == order.id
