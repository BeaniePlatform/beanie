"""An error of the encoder names the model and the field it happened in and
says what to do: a Decimal that Decimal128 cannot hold (also a signaling NaN),
a value of an unknown type, a value nested too deep, two keys of one text.
A bare `Encoder` has no model, so it gives the text and the hint only. The
text never holds a value."""

import decimal
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pydantic import ConfigDict, Field

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from beanie.exceptions import ModelError, NestingTooDeepError
from tests.support.database import init

pytestmark = pytest.mark.contract

SECRET = "S3CRET-VALUE"

DECIMAL_TEXT = (
    "Cannot encode a Decimal as Decimal128: bson does not take the value "
    "(more than 34 digits, an exponent out of range, a signaling NaN, or a "
    "NaN with a payload)"
)
DECIMAL_HINT = (
    "Use a Decimal with at most 34 digits and an exponent from -6176 to "
    "6111, or store the number as text."
)
TYPE_HINT = (
    "Give the model a bson_encoders entry for the type in its Settings, or "
    "store the value as text or a number."
)
DEEP_TEXT = "the value is nested too deep to encode, it may contain itself"
DEEP_HINT = (
    "Break the cycle (a list, dict or model that contains itself) or store "
    "a shallower structure."
)
KEYS_TEXT = "Two keys give the same text, a document cannot hold both"
KEYS_HINT = (
    "Make the keys differ after str(): the keys 1 and '1' give the same text."
)


class Prices(Document):
    price: decimal.Decimal = Field(decimal.Decimal(0), allow_inf_nan=True)


class Loose(Document):
    value: Any = None


class Mapped(Document):
    data: dict[Any, Any] = {}


class Extra(Document):
    model_config = ConfigDict(extra="allow")

    name: str = ""


class Tag:
    pass


def boom(tag: Tag) -> Any:
    raise KeyError("boom")


class Hidden(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    hidden: Any = Field(None, exclude=True)
    price: decimal.Decimal = Field(decimal.Decimal(0), allow_inf_nan=True)


class HiddenTag(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    hidden: Tag | None = Field(None, exclude=True)
    price: decimal.Decimal = Field(decimal.Decimal(0), allow_inf_nan=True)

    class Settings:
        bson_encoders = {Tag: boom}


class OpenTag(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    shown: Tag | None = None

    class Settings:
        bson_encoders = {Tag: boom}


class Thing:
    def __repr__(self) -> str:
        return SECRET


def cycle() -> list[Any]:
    loop: list[Any] = []
    loop.append(loop)
    return loop


# name, make the document, field, text after "Model.field: ", the hint
CASES: list[tuple[str, Callable[[], Document], str, str, str]] = [
    (
        "decimal",
        lambda: Prices(price=decimal.Decimal("1" * 40)),
        "price",
        DECIMAL_TEXT,
        DECIMAL_HINT,
    ),
    (
        "signaling",
        lambda: Prices(price=decimal.Decimal("sNaN")),
        "price",
        DECIMAL_TEXT,
        DECIMAL_HINT,
    ),
    (
        "unknown",
        lambda: Loose(value=[Thing()]),
        "value",
        "Cannot encode a value of type ",
        TYPE_HINT,
    ),
    (
        "deep",
        lambda: Loose(value=cycle()),
        "value",
        DEEP_TEXT,
        DEEP_HINT,
    ),
    (
        "keys",
        lambda: Mapped(data={1: SECRET, "1": SECRET}),
        "data",
        KEYS_TEXT,
        KEYS_HINT,
    ),
]
IDS = [case[0] for case in CASES]


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(
        Prices, Loose, Mapped, Extra, Hidden, HiddenTag, OpenTag
    ) as database:
        yield database


@pytest.mark.parametrize("case", CASES, ids=IDS)
async def test_an_insert_names_the_model_and_the_field_and_gives_a_hint(
    database, case
):
    _, make, field, text, hint = case
    document = make()

    with pytest.raises(ModelError) as caught:
        await document.insert()

    error = caught.value
    model = type(document).__name__
    assert str(error).startswith(f"{model}.{field}: {text}")
    assert error.field == field
    assert error.beanie_hint == hint
    assert error.beanie_code == type(error).beanie_code
    assert SECRET not in str(error)


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_a_dump_gives_the_same_place_and_hint(database, case):
    _, make, field, text, hint = case
    document = make()

    with pytest.raises(ModelError) as caught:
        Encoder.dump(document)

    assert str(caught.value).startswith(
        f"{type(document).__name__}.{field}: {text}"
    )
    assert caught.value.field == field
    assert caught.value.beanie_hint == hint


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_a_snapshot_gives_the_same_place_and_hint(database, case):
    _, make, field, text, hint = case
    document = make()

    with pytest.raises(ModelError) as caught:
        encode_tree(document, True)

    assert str(caught.value).startswith(
        f"{type(document).__name__}.{field}: {text}"
    )
    assert caught.value.field == field
    assert caught.value.beanie_hint == hint


async def test_a_value_that_is_no_field_is_named_by_the_model_only(database):
    with pytest.raises(ModelError) as caught:
        await Extra(name="a", note=Thing()).insert()

    assert str(caught.value).startswith(
        "Extra: Cannot encode a value of type "
    )
    assert caught.value.field is None
    assert caught.value.beanie_hint == TYPE_HINT


async def test_the_nesting_error_stays_a_nesting_error(database):
    with pytest.raises(NestingTooDeepError) as caught:
        await Loose(value=cycle()).insert()

    assert isinstance(caught.value, RecursionError)
    assert caught.value.beanie_hint == DEEP_HINT


async def test_a_nested_value_is_named_by_the_field_that_holds_it(database):
    with pytest.raises(ModelError) as caught:
        await Loose(value={"a": [{"b": Thing()}]}).insert()

    assert caught.value.field == "value"


async def test_the_other_fields_of_the_document_are_not_blamed(database):
    class Pair(Document):
        first: Any = None
        second: Any = None

    async with init(Pair):
        with pytest.raises(ModelError) as caught:
            await Pair(first=1, second=Thing()).insert()

    assert str(caught.value).startswith("Pair.second: ")
    assert caught.value.field == "second"


async def test_a_query_value_names_the_model(database):
    too_long = decimal.Decimal("1" * 40)

    with pytest.raises(ModelError) as caught:
        await Prices.find({"price": too_long}).count()

    assert str(caught.value) == f"Prices: {DECIMAL_TEXT}"
    assert caught.value.beanie_hint == DECIMAL_HINT


async def test_an_update_value_names_the_model(database):
    too_long = decimal.Decimal("1" * 40)

    with pytest.raises(ModelError) as caught:
        await Prices.find_all().update({"$set": {"price": too_long}})

    assert str(caught.value) == f"Prices: {DECIMAL_TEXT}"
    assert caught.value.beanie_hint == DECIMAL_HINT


@pytest.mark.parametrize(
    "value, text, hint",
    [
        (decimal.Decimal("1" * 40), DECIMAL_TEXT, DECIMAL_HINT),
        (decimal.Decimal("sNaN"), DECIMAL_TEXT, DECIMAL_HINT),
        ({1: "a", "1": "b"}, KEYS_TEXT, KEYS_HINT),
        (cycle(), DEEP_TEXT, DEEP_HINT),
    ],
    ids=["decimal", "signaling", "keys", "deep"],
)
def test_a_bare_encoder_gives_the_text_and_the_hint_without_a_place(
    value, text, hint
):
    with pytest.raises(ModelError) as caught:
        Encoder().encode(value)

    assert str(caught.value) == text
    assert caught.value.beanie_hint == hint
    assert caught.value.field is None


def test_a_bare_encoder_gives_a_hint_for_an_unknown_type():
    with pytest.raises(ModelError) as caught:
        Encoder().encode(Thing())

    assert caught.value.beanie_hint == TYPE_HINT


def test_a_signaling_nan_is_refused_in_every_container():
    value = decimal.Decimal("sNaN")
    for subject in (value, [value], {"k": value}):
        with pytest.raises(ModelError) as caught:
            Encoder().encode(subject)
        assert isinstance(caught.value.__cause__, ValueError)


def test_a_quiet_nan_is_still_written_as_a_nan():
    assert str(Encoder().encode(decimal.Decimal("NaN"))) == "NaN"


async def test_a_field_that_is_not_written_is_never_blamed(database):
    with pytest.raises(ModelError) as caught:
        await Hidden(hidden=Thing(), price=decimal.Decimal("sNaN")).insert()

    assert str(caught.value).startswith("Hidden.price: ")
    assert caught.value.field == "price"


async def test_a_field_left_out_by_exclude_is_never_blamed(database):
    class Pair(Document):
        first: Any = None
        second: decimal.Decimal = Field(decimal.Decimal(0), allow_inf_nan=True)

    async with init(Pair):
        document = Pair(
            first=decimal.Decimal("sNaN"), second=decimal.Decimal("sNaN")
        )
        with pytest.raises(ModelError) as caught:
            Encoder.dump(document, exclude={"first"})

    assert caught.value.field == "second"


async def test_a_custom_encoder_of_a_field_that_is_not_written_never_runs(
    database,
):
    with pytest.raises(ModelError) as caught:
        await HiddenTag(hidden=Tag(), price=decimal.Decimal("sNaN")).insert()

    assert str(caught.value).startswith("HiddenTag.price: ")
    assert caught.value.field == "price"


async def test_an_error_of_a_custom_encoder_is_raised_as_it_is(database):
    with pytest.raises(KeyError, match="boom"):
        await OpenTag(shown=Tag()).insert()
