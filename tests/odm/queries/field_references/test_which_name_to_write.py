"""Which name to write (docs/odm/find.md): the keys of a dict filter go to
MongoDB as written (only the text `id` is refused), the field expression uses the stored name for you, and
`distinct` refuses the Python name of an aliased field."""

import pytest
from pydantic import Field

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Priced(Document):
    price: int = Field(default=0, alias="pr")
    name: str = ""


class Plain(Document):
    price: int = 0


class Aliased(Document):
    ident: int = Field(default=0, alias="id")


class Swapped(Document):
    a: int = Field(default=0, alias="b")
    b: int = Field(default=0, alias="a")


@pytest.fixture
async def database():
    async with init(Priced, Plain, Aliased, Swapped) as database:
        await Priced.insert_one(Priced(pr=5, name="a"))
        yield database


async def test_a_python_name_with_an_alias_is_sent_as_written(database):
    assert await Priced.find({"price": 5}).to_list() == []
    assert await Priced.find({"pr": 5}).count() == 1


async def test_the_text_id_is_refused(database):
    with pytest.raises(QueryError, match="stored as '_id'"):
        await Priced.find({"id": 1}).to_list()


async def test_find_one_does_not_refuse_either(database):
    assert await Priced.find_one({"price": 5}) is None


async def test_a_name_that_no_field_has_is_sent_as_written(database):
    assert await Priced.find({"zzz": 5}).to_list() == []
    assert await Priced.find_one({"zzz": 5}) is None


async def test_a_dotted_key_and_the_operators_are_sent_as_written(database):
    assert await Priced.find({"price.x": 5}).to_list() == []
    for operator in ("$and", "$or", "$nor"):
        await Priced.find({operator: [{"name": "a"}, {"price": 5}]}).to_list()


async def test_the_stored_name_and_expressions_still_work(database):
    assert await Priced.find({"pr": 5}).count() == 1
    assert await Priced.find(Priced.price == 5).count() == 1
    assert await Priced.find({"_id": {"$exists": True}}).count() == 1
    assert await Priced.find({"name": "a"}, {"$comment": "x"}).count() == 1


async def test_a_model_without_aliases_keeps_every_text(database):
    assert await Plain.find({"price": 5}).count() == 0
    assert await Plain.find({"nothing": 5}).count() == 0


async def test_distinct_keeps_its_refusal_of_a_python_name(database):
    with pytest.raises(QueryError) as caught:
        await Priced.find().distinct("price")
    assert "'pr'" in str(caught.value)
    with pytest.raises(QueryError):
        await Priced.find().distinct("id")
    with pytest.raises(QueryError):
        await Aliased.find().distinct("ident")
    assert await Priced.find().distinct("pr") == [5]


async def test_two_fields_that_swap_their_aliases_refuse_nothing(database):
    assert await Swapped.find({"a": 1}, {"b": 2}).to_list() == []
    assert await Swapped.find().distinct("a") == []
