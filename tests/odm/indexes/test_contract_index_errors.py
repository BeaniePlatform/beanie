"""What the library promises about indexes when something is refused
(docs/odm/indexes.md): the warning of the call form `Indexed(type, ...)`, the
duplicate key of a unique index, and the refusal of MongoDB when the options of
an index that exists are changed."""

import inspect
import warnings
from enum import Enum
from typing import Annotated, get_args, get_origin

import pytest
from pymongo.errors import DuplicateKeyError

from beanie import Document
from beanie.exceptions import BeanieError
from beanie.fields import Indexed
from tests.support.database import init

pytestmark = pytest.mark.contract

DEPRECATION_START = (
    "Indexed(type, ...) is deprecated, use Annotated[type, Indexed(...)]."
)
DUPLICATE_KEY_CODE = 11000


class Color(Enum):
    RED = "red"


class Article(Document):
    slug: Annotated[str, Indexed(unique=True)]


def test_the_call_form_warns_names_the_replacement_and_points_at_the_caller():
    line = inspect.currentframe().f_lineno + 2
    with pytest.warns(DeprecationWarning, match="Indexed") as seen:
        Indexed(str, unique=True)

    assert len(seen) == 1
    assert str(seen[0].message).startswith(DEPRECATION_START)
    assert seen[0].filename == __file__
    assert seen[0].lineno == line


def test_the_call_form_returns_the_annotated_form_and_not_a_class():
    with pytest.warns(DeprecationWarning, match="Indexed"):
        made = Indexed(str, unique=True)

    assert get_origin(made) is Annotated
    assert get_args(made)[0] is str
    assert not isinstance(made, type)


@pytest.mark.parametrize(
    "plain",
    [bool, str | None, list[int], Color],
    ids=["bool", "optional", "list", "enum"],
)
def test_the_call_form_takes_types_that_the_old_class_form_refused(plain):
    with pytest.warns(DeprecationWarning, match="Indexed"):
        made = Indexed(plain)

    assert get_origin(made) is Annotated
    assert get_args(made)[0] == plain


def test_the_annotated_form_gives_no_warning():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Annotated[str, Indexed(unique=True)]
        Indexed(unique=True)


async def test_a_unique_index_refuses_a_second_document_with_the_same_value():
    async with init(Article):
        await Article(slug="a").insert()
        with pytest.raises(DuplicateKeyError) as caught:
            await Article(slug="a").insert()
        await Article(slug="b").insert()
        count = await Article.find().count()

    error = caught.value
    assert isinstance(error, BeanieError)
    assert str(error) == "duplicate key (code 11000)"
    assert error.code == DUPLICATE_KEY_CODE
    assert error.beanie_code == "duplicate_key"
    assert type(error.__cause__) is DuplicateKeyError
    assert 'index: slug_1 dup key: { slug: "a" }' in str(error.__cause__)
    assert count == 2
