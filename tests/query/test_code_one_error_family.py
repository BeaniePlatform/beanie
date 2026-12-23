"""One `except QueryError` catches a bad query in any interface: the query
spec, the code reader, the filter and the path of the ODM raise errors of one
family, and a malformed query is a wrong query, not a refusal of the access
layer."""

import pytest

from beanie import Document
from beanie.exceptions import (
    AccessError,
    BeanieError,
    CodeError,
    FilterError,
    MalformedQueryError,
    PathError,
    QueryError,
)
from beanie.platform.explore._code import read_code
from beanie.platform.explore._spec import parse_query
from tests.support.database import init

pytestmark = pytest.mark.contract


class Gadget(Document):
    name: str


@pytest.mark.parametrize(
    "error", [QueryError, CodeError, FilterError, PathError]
)
def test_every_bad_query_error_is_an_invalid_query(error):
    assert issubclass(error, QueryError)
    assert issubclass(error, BeanieError)


def test_a_malformed_query_is_a_query_error_and_not_a_refusal():
    # the access layer did not refuse, the query is wrong
    assert issubclass(MalformedQueryError, QueryError)
    assert not issubclass(MalformedQueryError, AccessError)
    assert issubclass(CodeError, MalformedQueryError)


def test_a_malformed_query_is_caught_as_invalid_query():
    with pytest.raises(QueryError):
        parse_query({"collection": "orders", "pipeline": "not a list"})


def test_code_the_reader_refuses_is_caught_as_invalid_query():
    with pytest.raises(QueryError):
        read_code("open('notes')")


async def test_the_odm_and_the_query_spec_raise_the_same_family():
    async with init(Gadget):
        with pytest.raises(QueryError):
            Gadget.find().sort(5)
        with pytest.raises(QueryError):
            parse_query({"collection": "Gadget", "pipeline": [5]})
