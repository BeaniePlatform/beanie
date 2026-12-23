"""The frame pages say what the code does where they speak about a name that
is not checked or that is refused: the text of the page is read, and next to
it runs the call that the text is about."""

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.scenario

PAGES = REPOSITORY / "docs" / "frame"


class Lock(Document):
    key: str


class Window(Document):
    lock: Link[Lock]


class AddressPart(BaseModel):
    city: str = ""


class Home(Document):
    address: AddressPart = AddressPart()


class Product(Document):
    name: str
    full: str = Field(alias="fn")


@pytest.fixture
async def database():
    async with init(Lock, Window, Home, Product) as database:
        yield database


def page(name):
    return (PAGES / f"{name}.md").read_text(encoding="utf-8")


@pytest.mark.usefixtures("database")
def test_a_path_below_a_link_is_checked_in_the_attribute_form_only():
    """docs/frame/join.md "Links", docs/frame/analysis.md "Metrics on nested
    objects and arrays"."""
    with pytest.raises(QueryError, match="did you mean 'key'"):
        Frame(Window).select(Window.lock.kkey)
    Frame(Window).select("lock.kkey")
    Frame(Window).sort("lock.kkey")
    Frame(Window).filter({"lock.kkey": 1})
    Frame(Window).group_by("lock.kkey")
    join = page("join")
    assert '"customer.nmae"` raises' not in join
    assert "attribute form" in join


def test_the_errors_page_shows_no_refused_text_path_below_a_link():
    """docs/frame/errors.md "Names"."""
    assert 'sort("customer.countri")' not in page("errors")


def test_the_analysis_page_says_only_the_attribute_form_is_checked_below_a_link():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    analysis = page("analysis")
    assert "# QueryError: Order.customer.countri:" in analysis
    assert (
        "A path through a `Link` is checked against the linked model."
        not in analysis
    )
    assert "below a link" in analysis


@pytest.mark.usefixtures("database")
def test_a_filter_dictionary_checks_only_the_first_part_of_a_dotted_key():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    with pytest.raises(QueryError, match="did you mean"):
        Frame(Window).filter({"lokc.key": 1})
    Frame(Window).filter({"lock.kkey": 1})
    analysis = page("analysis")
    assert "and then the rest against the model" not in analysis
    assert "the rest of a dotted key is not checked" in analysis


@pytest.mark.usefixtures("database")
def test_a_text_path_into_a_nested_object_is_not_checked_either():
    """docs/frame/analysis.md "Metrics on nested objects and arrays"."""
    Frame(Home).select("address.cty")
    Frame(Home).sort("address.cty")
    with pytest.raises(QueryError, match="did you mean 'city'"):
        Frame(Home).select(Home.address.cty)
    assert "A text path into a nested object is not checked either" in page(
        "analysis"
    )


@pytest.mark.usefixtures("database")
def test_the_pages_say_the_rule_of_a_python_name_stored_under_an_alias():
    """docs/frame/columns.md "rename, drop_nulls and fill_null", docs/frame/errors.md "Names"."""
    with pytest.raises(QueryError, match="is not a column of the result"):
        Product.find().frame().select("full")
    for name in ("columns", "errors"):
        assert "is not a column of the result" in page(name)
    assert "find({" in page("errors")
