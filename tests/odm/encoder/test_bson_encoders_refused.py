"""A wrong `bson_encoders` is refused by `init_beanie` with a typed error and
a hint, not at the first write: a key that is not a class, a value that is
not callable."""

from datetime import datetime
from typing import Any

import pytest
from pydantic import ValidationError

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

HINT = (
    "Use the class as the key and a function as the value, for example "
    "bson_encoders = {datetime: str}."
)


class TextKey(Document):
    when: datetime | None = None

    class Settings:
        bson_encoders = {"datetime": str}


class NotCallable(Document):
    when: datetime | None = None

    class Settings:
        bson_encoders = {datetime: "notcallable"}


class NoneValue(Document):
    when: datetime | None = None

    class Settings:
        bson_encoders = {datetime: None}


class NotAMapping(Document):
    when: datetime | None = None

    class Settings:
        bson_encoders = [str]


class Priced(Document):
    when: datetime | None = None

    class Settings:
        bson_encoders = {datetime: str}


async def refused(model: Any) -> ModelError:
    with pytest.raises(ModelError) as caught:
        async with init(model):
            pass
    return caught.value


async def test_a_key_that_is_not_a_class_is_refused_at_init():
    error = await refused(TextKey)

    assert (
        str(error)
        == "TextKey: the bson_encoders key 'datetime' is not a class"
    )
    assert error.beanie_hint == HINT
    assert error.beanie_code == "model"


@pytest.mark.parametrize(
    "model, kind", [(NotCallable, "str"), (NoneValue, "NoneType")]
)
async def test_a_value_that_is_not_callable_is_refused_at_init(model, kind):
    error = await refused(model)

    assert str(error) == (
        f"{model.__name__}: the bson_encoders value for datetime is not "
        f"callable (it is a {kind})"
    )
    assert error.beanie_hint == HINT


async def test_a_right_entry_is_still_used():
    async with init(Priced) as database:
        await Priced(when=datetime(2020, 1, 2)).insert()
        row = await database.database["Priced"].find_one()
    assert row["when"] == "2020-01-02 00:00:00"


async def test_something_that_is_not_a_mapping_is_left_to_pydantic():
    with pytest.raises(ValidationError, match="bson_encoders"):
        async with init(NotAMapping):
            pass
