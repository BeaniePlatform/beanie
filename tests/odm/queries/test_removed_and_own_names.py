"""Names that were options of Beanie 2 and are gone are refused with a hint
when the call is made (docs/odm/query-options.md, "Driver arguments have free
names"): `lazy_parse` by every call that reads (`find`, `find_many`,
`find_all`, `find_one`, `get` and the steps of a query chain), `on_conflict`
by every write of a query, with the text of the document calls."""

import pytest

from beanie import Document
from beanie.exceptions import QueryError, UsageError
from beanie.fields import PydanticObjectId
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Gadget(Document):
    name: str = ""
    stock: int = 0


@pytest.fixture
async def database():
    async with init(Gadget) as database:
        yield database


LAZY_CALLS = {
    "find": lambda: Gadget.find(lazy_parse=True),
    "find_many": lambda: Gadget.find_many(lazy_parse=True),
    "find_all": lambda: Gadget.find_all(lazy_parse=True),
    "find_one": lambda: Gadget.find_one(lazy_parse=True),
    "find_step": lambda: Gadget.find().find(lazy_parse=True),
    "find_one_step": lambda: Gadget.find_one().find_one(lazy_parse=True),
}


@pytest.mark.parametrize("call", list(LAZY_CALLS))
def test_lazy_parse_is_refused_at_the_call(database, call):
    with pytest.raises(QueryError) as caught:
        LAZY_CALLS[call]()

    assert "lazy_parse was removed in Beanie 3" in str(caught.value)
    assert "projection_model=Summary" in caught.value.beanie_hint


async def test_get_refuses_lazy_parse_with_the_same_text(database):
    with pytest.raises(QueryError) as caught:
        await Gadget.get(PydanticObjectId(), lazy_parse=True)

    assert "lazy_parse was removed in Beanie 3" in str(caught.value)
    assert "projection_model=Summary" in caught.value.beanie_hint


WRITE_CALLS = {
    "update": lambda: Gadget.find().update(
        Set({Gadget.stock: 1}), on_conflict="x"
    ),
    "update_many": lambda: Gadget.find().update_many(
        Set({Gadget.stock: 1}), on_conflict="x"
    ),
    "update_one": lambda: Gadget.find_one().update_one(
        Set({Gadget.stock: 1}), on_conflict="x"
    ),
    "find_one_update": lambda: Gadget.find_one().update(
        Set({Gadget.stock: 1}), on_conflict="x"
    ),
    "delete": lambda: Gadget.find().delete(on_conflict="x"),
    "find_one_delete": lambda: Gadget.find_one().delete(on_conflict="x"),
}


@pytest.mark.parametrize("call", list(WRITE_CALLS))
def test_on_conflict_on_a_write_of_a_query_is_refused_at_the_call(
    database, call
):
    with pytest.raises(UsageError) as caught:
        WRITE_CALLS[call]()

    assert "on_conflict is not an option of" in str(caught.value)
    assert caught.value.beanie_hint == "Remove on_conflict from the call."


async def test_the_document_call_gives_the_same_hint(database):
    gadget = await Gadget(name="lamp").insert()

    with pytest.raises(UsageError) as caught:
        await gadget.update(Set({Gadget.stock: 1}), on_conflict="x")

    assert caught.value.beanie_hint == "Remove on_conflict from the call."
