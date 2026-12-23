"""A field list that is not a field name, a field, or a list or tuple of them is
refused with a QueryError and a hint (docs/frame/errors.md "Names")."""

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class Typed(Document):
    name: str = ""
    price: int = 0
    when: int = 0


@pytest.fixture
async def database():
    async with init(Typed) as database:
        yield database


# values of a wrong type, as a caller who does not type-check would pass them
FIVE: Any = 5


A_DICT: Any = {"price": 1}


NOTHING: Any = None


CALLS = {
    "unpivot_int": lambda: Frame(Typed).unpivot(FIVE),
    "unpivot_dict": lambda: Frame(Typed).unpivot(A_DICT),
    "unpivot_index_none": lambda: Frame(Typed).unpivot("price", index=NOTHING),
    "time_bucket_by_none": lambda: Frame(Typed).time_bucket(
        "when", unit="day", by=NOTHING
    ),
    "densify_partition_int": lambda: Frame(Typed).densify(
        "when", step=1, partition_by=FIVE
    ),
}


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())
def test_a_wrong_type_is_an_invalid_query_with_a_hint(database, call):
    with pytest.raises(QueryError, match="field name"):
        call()
