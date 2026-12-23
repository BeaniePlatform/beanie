"""Two keys with the same text are a ModelError in every place that writes a
key, in the dict form and in the snapshot: a mapping key, an extra with the
name of a field alias. The text never shows a key or a value, and it differs
from the other encode errors. Two fields with one alias are refused earlier,
by init_beanie (test_alias_clash_at_init)."""

import decimal
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import ModelError
from tests.support.database import init

pytestmark = pytest.mark.contract

SECRET_KEY = "key-4e1b"
SECRET_VALUE = "value-9a7d"


class Loose(Document):
    data: dict[Any, Any] = {}


class WithExtra(Document):
    model_config = ConfigDict(extra="allow")

    first: str = Field(SECRET_VALUE, alias=SECRET_KEY)


class Opaque:
    pass


class TwoAliases(BaseModel):
    first: int = Field(1, alias="same")
    second: int = Field(2, alias="same")


class ExtraAgainstAlias(BaseModel):
    model_config = ConfigDict(extra="allow")

    first: int = Field(1, alias="clash")


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(Loose, WithExtra) as database:
        yield database


def documents() -> dict[str, Document]:
    extra = WithExtra()
    extra.__pydantic_extra__ = {SECRET_KEY: SECRET_VALUE}
    return {
        "mapping": Loose(data={1: SECRET_VALUE, "1": SECRET_VALUE}),
        "extra": extra,
    }


FORMS: dict[str, Callable[[Document], Any]] = {
    "dump": lambda document: Encoder.dump(document),
    "snapshot": lambda document: encode_tree(document, True),
}


@pytest.mark.parametrize("form", list(FORMS))
@pytest.mark.parametrize("place", ["mapping", "extra"])
def test_a_key_collision_is_an_invalid_model_without_keys_or_values(
    database, place, form
):
    with pytest.raises(ModelError) as caught:
        FORMS[form](documents()[place])
    text = str(caught.value)
    for hidden in (SECRET_KEY, SECRET_VALUE):
        assert hidden not in text


def test_two_keys_with_the_same_text_in_a_plain_mapping_are_an_error():
    with pytest.raises(ModelError):
        Encoder().encode({1: "a", "1": "b"})


def test_a_colliding_key_text_in_a_plain_mapping_never_shows_keys_or_values():
    value = {"key-9f3a": "value-7c1d", ("key-9f3a",): 2}
    value["('key-9f3a',)"] = 3
    with pytest.raises(ModelError) as caught:
        Encoder().encode(value)
    text = str(caught.value)
    assert "key-9f3a" not in text
    assert "value-7c1d" not in text


def test_two_fields_with_the_same_alias_are_an_error():
    with pytest.raises(ModelError):
        Encoder().encode(TwoAliases())


def test_an_extra_with_the_name_of_a_field_alias_is_an_error():
    model = ExtraAgainstAlias.model_construct(first=1, clash=2)
    model.__pydantic_extra__ = {"clash": 2}
    with pytest.raises(ModelError):
        Encoder().encode(model)


def test_the_text_differs_from_the_other_encode_errors():
    texts = []
    for action in (
        lambda: Encoder().encode({1: 1, "1": 2}),
        lambda: Encoder().encode(Opaque()),
        lambda: Encoder().encode(decimal.Decimal("1" * 40)),
    ):
        with pytest.raises(ModelError) as caught:
            action()
        texts.append(str(caught.value))
    assert len(set(texts)) == 3


@pytest.mark.parametrize("form", list(FORMS))
def test_a_dict_that_does_not_collide_is_fine_in_every_form(database, form):
    document = Loose(data={1: "a", "2": "b", 3.5: "c"})
    result = FORMS[form](document)
    stored = result.to_dict() if hasattr(result, "to_dict") else result
    assert stored["data"] == {"1": "a", "2": "b", "3.5": "c"}
