"""How deep a Frame opens links and how it checks a path below one (docs/frame/join.md
"Links", docs/frame/analysis.md "Metrics on nested objects and arrays"): the
FIRST level of links is opened, a link inside the linked document stays a
reference, a row whose link is empty keeps the field null. The attribute form
below a link (`Window.lock.cde`) is checked against the linked model; a TEXT
path below a link or into a nested object is not checked."""

import pytest
from bson import DBRef
from pydantic import BaseModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Leaf(Document):
    code: int = 0


class Middle(Document):
    name: str = ""
    leaf: Link[Leaf] | None = None


class Top(Document):
    name: str = ""
    middle: Link[Middle] | None = None


class Lock(Document):
    code: int


class Window(Document):
    width: int
    lock: Link[Lock] | None = None


class AddressPart(BaseModel):
    city: str = ""


class Home(Document):
    address: AddressPart = AddressPart()


@pytest.fixture
async def database():
    async with init(Leaf, Middle, Top, Lock, Window, Home) as database:
        yield database


async def test_the_first_level_is_opened_and_the_second_stays_a_reference(
    database,
):
    leaf = await Leaf(code=5).insert()
    middle = await Middle(name="m", leaf=leaf).insert()
    await Top(name="t", middle=middle).insert()

    (row,) = await Frame(Top).to_list()

    assert row["middle"]["name"] == "m"
    # the link inside the opened document is still the stored reference
    assert isinstance(row["middle"]["leaf"], DBRef)
    assert row["middle"]["leaf"].id == leaf.id


async def test_an_empty_link_keeps_the_field_null(database):
    await Top(name="alone").insert()

    (row,) = await Frame(Top).to_list()

    assert row["name"] == "alone"
    assert row["middle"] is None


def test_the_attribute_form_below_a_link_is_checked(database):
    with pytest.raises(QueryError, match="did you mean 'code'"):
        Frame(Window).select(Window.lock.cde)


def test_a_text_path_below_a_link_is_not_checked(database):
    selected = Frame(Window).select("lock.cde")
    assert selected.get_aggregation_pipeline()[-1] == {
        "$project": {"lock.cde": 1}
    }
    sorted_ = Frame(Window).sort("lock.cde")
    assert sorted_.get_aggregation_pipeline()[-1] == {"$sort": {"lock.cde": 1}}
    filtered = Frame(Window).filter({"lock.cde": 1})
    assert filtered.get_aggregation_pipeline()[-1] == {
        "$match": {"lock.cde": 1}
    }
    grouped = Frame(Window).group_by("lock.cde").agg()
    assert grouped.get_aggregation_pipeline()[-2] == {
        "$group": {"_id": {"cde": "$lock.cde"}}
    }


def test_a_filter_dictionary_checks_only_the_first_part_of_a_dotted_key(
    database,
):
    with pytest.raises(QueryError, match="did you mean"):
        Frame(Window).filter({"lokc.code": 1})
    Frame(Window).filter({"lock.cde": 1})


def test_a_text_path_into_a_nested_object_is_not_checked_either(database):
    Frame(Home).select("address.cty")
    Frame(Home).sort("address.cty")
    with pytest.raises(QueryError, match="did you mean 'city'"):
        Frame(Home).select(Home.address.cty)
