"""What a stored regex does where it is NOT read as a `re.Pattern`, and what
stays as it was (characterization: these tests pass before the `re.Pattern`
read was added and must keep passing). A query takes a compiled pattern and
matches by its flags; a stored regex that Python cannot compile is a
StoredDataError; a union with `bson.Regex`, an `Any` field and a field with a
validator of its own that runs first keep the stored `bson.Regex`."""

import re
from collections.abc import AsyncIterator
from typing import Annotated, Any

import bson
import pytest
from pydantic import BeforeValidator, ConfigDict, ValidationError

from beanie import Document
from beanie.exceptions import StoredDataError
from tests.support.database import init

pytestmark = pytest.mark.feature

# what the validator of the user was given, filled by the validator below
seen: list[type] = []


def compile_stored(value: Any) -> Any:
    seen.append(type(value))
    return value.try_compile() if isinstance(value, bson.Regex) else value


class Rule(Document):
    name: str
    regex: re.Pattern[str]


class RuleOrRegex(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    regex: re.Pattern[str] | bson.Regex


class OwnValidator(Document):
    regex: Annotated[re.Pattern[str], BeforeValidator(compile_stored)]


class Anything(Document):
    regex: Any


class Label(Document):
    text: str


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(Rule, RuleOrRegex, OwnValidator, Anything, Label):
        yield


async def test_a_query_with_a_compiled_pattern_matches_by_its_flags(database):
    for text in ("hello", "HELLO", "help"):
        await Label(text=text).insert()

    async def found(pattern: re.Pattern[str]) -> list[str]:
        rows = await Label.find(Label.text == pattern).to_list()
        return sorted(row.text for row in rows)

    assert await found(re.compile(r"^he")) == ["hello", "help"]
    assert await found(re.compile(r"^he", re.IGNORECASE)) == [
        "HELLO",
        "hello",
        "help",
    ]
    assert await found(re.compile(r"^HE")) == ["HELLO"]


async def test_a_stored_regex_that_python_cannot_compile_is_a_stored_data_error(
    database,
):
    collection = Rule.beanie_model.pymongo_collection()
    inserted = await collection.insert_one(
        {"name": "x", "regex": bson.Regex("(?<=a+)b")}
    )
    with pytest.raises(StoredDataError) as caught:
        await Rule.get(inserted.inserted_id)
    error = caught.value
    assert type(error) is StoredDataError
    assert str(error).startswith(
        "a stored row of Rule (collection 'Rule', _id "
        f"{inserted.inserted_id!r}) does not fit the model: regex "
        "(pattern_type)."
    )
    assert error.beanie_hint == (
        "Fix the row in the database, or migrate the data to the model. "
        "The values are left out of this text on purpose."
    )
    assert error.field == "regex"
    assert error.document_id == inserted.inserted_id
    assert isinstance(error.__cause__, ValidationError)
    assert [problem["type"] for problem in error.__cause__.errors()] == [
        "pattern_type"
    ]


async def test_a_union_with_bson_regex_keeps_the_stored_regex(database):
    saved = await RuleOrRegex(regex=bson.Regex("^u", 2)).insert()
    found = await RuleOrRegex.get(saved.id)
    assert type(found.regex) is bson.Regex
    assert found.regex.pattern == "^u"
    assert found.regex.flags == 2


async def test_a_validator_of_the_user_gets_the_stored_regex_as_it_is(
    database,
):
    seen.clear()
    saved = await OwnValidator(regex=re.compile(r"^v", re.IGNORECASE)).insert()
    seen.clear()
    found = await OwnValidator.get(saved.id)
    assert seen == [bson.Regex]
    assert found.regex == re.compile(r"^v", re.IGNORECASE)


async def test_an_any_field_keeps_the_stored_regex(database):
    saved = await Anything(regex=re.compile(r"^a", re.IGNORECASE)).insert()
    found = await Anything.get(saved.id)
    assert type(found.regex) is bson.Regex
    assert found.regex.pattern == "^a"
    assert found.regex.flags == int(re.IGNORECASE | re.UNICODE)
