"""What a pattern write keeps working when two silent changes are refused
(characterization: these tests pass before the refusal was added and must keep
passing). A text pattern without `re.ASCII` and a bytes pattern in a
`re.Pattern[bytes]` place are written and read back equal, on insert, on save,
in an update value, in a list, in a dict, in an embedded model and in a union
whose bytes member comes first, and in every update operator and path form
(`$set`, `$setOnInsert`, `$push`, `$addToSet`, `$each`, list positions, dict
keys of digits, a pipeline); a bare `re.Pattern` field keeps a text pattern."""

import re
from collections.abc import AsyncIterator

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.operators import AddToSet, Push, Set, SetOnInsert
from tests.support.database import init

pytestmark = pytest.mark.feature


class Rule(Document):
    regex: re.Pattern[str]


class BareRule(Document):
    regex: re.Pattern


class BytesRule(Document):
    regex: re.Pattern[bytes]


class BytesRuleList(Document):
    regexes: list[re.Pattern[bytes]]


class BytesRuleDict(Document):
    by_name: dict[str, re.Pattern[bytes]]


class BytesPart(BaseModel):
    regex: re.Pattern[bytes]


class BytesRuleHolder(Document):
    part: BytesPart


class EitherRule(Document):
    regex: re.Pattern[bytes] | re.Pattern[str]


class MaybeBytesRule(Document):
    regex: re.Pattern[bytes] | None = None


class BytesPartList(Document):
    parts: list[BytesPart]


class Family(Document):
    name: str

    class Settings:
        is_root = True


class BytesFamilyMember(Family):
    regex: re.Pattern[bytes] | None = None


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(
        Rule,
        BareRule,
        BytesRule,
        BytesRuleList,
        BytesRuleDict,
        BytesRuleHolder,
        EitherRule,
        MaybeBytesRule,
        BytesPartList,
        Family,
        BytesFamilyMember,
    ):
        yield


async def test_a_text_pattern_with_every_flag_but_ascii_is_written_and_read(
    database,
):
    original = re.compile(
        r"^\w+$", re.IGNORECASE | re.MULTILINE | re.DOTALL | re.VERBOSE
    )
    saved = await Rule(regex=original).insert()
    assert (await Rule.get(saved.id)).regex == original


async def test_a_saved_text_pattern_is_written_and_read(database):
    saved = await Rule(regex=re.compile(r"a")).insert()
    changed = re.compile(r"\w+", re.UNICODE | re.IGNORECASE)
    saved.regex = changed
    await saved.save()
    assert (await Rule.get(saved.id)).regex == changed


async def test_a_text_pattern_in_a_bare_field_is_written_and_read(database):
    original = re.compile(r"^b+", re.IGNORECASE)
    saved = await BareRule(regex=original).insert()
    assert (await BareRule.get(saved.id)).regex == original


async def test_a_bytes_pattern_is_written_on_insert_save_and_set(database):
    saved = await BytesRule(regex=re.compile(rb"a")).insert()
    saved.regex = re.compile(rb"^b+", re.IGNORECASE)
    await saved.save()
    assert (await BytesRule.get(saved.id)).regex == re.compile(
        rb"^b+", re.IGNORECASE
    )
    await saved.set({BytesRule.regex: re.compile(rb"c", re.MULTILINE)})
    assert (await BytesRule.get(saved.id)).regex == re.compile(
        rb"c", re.MULTILINE
    )


async def test_bytes_patterns_in_a_list_a_dict_and_a_model_are_written(
    database,
):
    in_list = [re.compile(rb"a"), re.compile(rb"b", re.IGNORECASE)]
    listed = await BytesRuleList(regexes=in_list).insert()
    assert (await BytesRuleList.get(listed.id)).regexes == in_list
    in_dict = {"x": re.compile(rb"x+")}
    keyed = await BytesRuleDict(by_name=in_dict).insert()
    assert (await BytesRuleDict.get(keyed.id)).by_name == in_dict
    part = BytesPart(regex=re.compile(rb"^e", re.MULTILINE))
    held = await BytesRuleHolder(part=part).insert()
    assert (await BytesRuleHolder.get(held.id)).part.regex == part.regex


async def test_a_union_with_a_bytes_member_first_keeps_a_bytes_pattern(
    database,
):
    original = re.compile(rb"^u", re.IGNORECASE)
    saved = await EitherRule(regex=original).insert()
    assert (await EitherRule.get(saved.id)).regex == original


A = re.compile(rb"a")
B = re.compile(rb"^b", re.IGNORECASE)


async def test_a_bytes_pattern_is_pushed_added_and_set_with_each(database):
    saved = await BytesRuleList(regexes=[]).insert()
    where = BytesRuleList.id == saved.id
    await BytesRuleList.find_one(where).update(Push({"regexes": A}))
    await BytesRuleList.find_one(where).update(AddToSet({"regexes": B}))
    await BytesRuleList.find_one(where).update(
        Push({"regexes": {"$each": [A, B]}})
    )
    assert (await BytesRuleList.get(saved.id)).regexes == [A, B, A, B]


async def test_a_bytes_pattern_is_set_on_insert_of_an_upsert(database):
    await BytesRule.find_one(BytesRule.regex == A).update(
        SetOnInsert({"regex": B}), upsert=True
    )
    found = await BytesRule.find_one()
    assert found.regex == B


async def test_a_bytes_pattern_is_set_at_a_position_of_a_list(database):
    saved = await BytesRuleList(regexes=[A, A]).insert()
    where = BytesRuleList.id == saved.id
    await BytesRuleList.find_one(where).update(Set({"regexes.0": B}))
    await BytesRuleList.find_one(where).update(
        Set({"regexes.$[e]": A}), array_filters=[{"e": {"$type": "regex"}}]
    )
    await BytesRuleList.find_one(where).update(Set({"regexes.$[]": B}))
    assert (await BytesRuleList.get(saved.id)).regexes == [B, B]
    await BytesRuleList.find_one(
        {"_id": saved.id, "regexes": {"$type": "regex"}}
    ).update(Set({"regexes.$": A}))
    assert (await BytesRuleList.get(saved.id)).regexes == [A, B]


async def test_a_bytes_pattern_is_set_in_a_list_of_models_and_a_dict(database):
    saved = await BytesPartList(parts=[BytesPart(regex=A)]).insert()
    await BytesPartList.find_one(BytesPartList.id == saved.id).update(
        Set({"parts.$[].regex": B})
    )
    assert (await BytesPartList.get(saved.id)).parts[0].regex == B
    keyed = await BytesRuleDict(by_name={"0": A}).insert()
    await BytesRuleDict.find_one(BytesRuleDict.id == keyed.id).update(
        Set({"by_name.0": B})
    )
    assert (await BytesRuleDict.get(keyed.id)).by_name == {"0": B}


async def test_a_bytes_pattern_is_set_in_an_optional_field_and_a_union(
    database,
):
    maybe = await MaybeBytesRule().insert()
    await maybe.set({MaybeBytesRule.regex: B})
    assert (await MaybeBytesRule.get(maybe.id)).regex == B
    either = await EitherRule(regex=A).insert()
    await either.set({EitherRule.regex: B})
    assert (await EitherRule.get(either.id)).regex == B


async def test_a_bytes_pattern_is_set_by_a_pipeline_update(database):
    saved = await BytesRule(regex=A).insert()
    await BytesRule.find_one(BytesRule.id == saved.id).update(
        [{"$set": {"regex": B}}]
    )
    assert (await BytesRule.get(saved.id)).regex == B
    await BytesRule.find_one(BytesRule.id == saved.id).update(
        [{"$addFields": {"regex": A}}]
    )
    assert (await BytesRule.get(saved.id)).regex == A


async def test_a_bytes_pattern_is_written_by_every_other_write_call(database):
    many = await BytesRule.insert_many(
        [BytesRule(regex=A), BytesRule(regex=B)]
    )
    assert many is not None
    saved = await BytesRule(regex=A).insert()
    saved.regex = B
    await saved.replace()
    assert (await BytesRule.get(saved.id)).regex == B
    await BytesRule.find_one(BytesRule.id == saved.id).replace_one(
        BytesRule(regex=A)
    )
    assert (await BytesRule.get(saved.id)).regex == A
    documents = await BytesRule.find_all().to_list()
    for document in documents:
        document.regex = B
    await BytesRule.replace_many(documents)
    assert {d.regex for d in await BytesRule.find_all().to_list()} == {B}


@pytest.mark.parametrize("operator", ["$min", "$max"])
async def test_a_bytes_pattern_is_set_by_min_and_max(database, operator):
    collection = MaybeBytesRule.beanie_model.pymongo_collection()
    inserted = await collection.insert_one({})
    await MaybeBytesRule.find_one(
        MaybeBytesRule.id == inserted.inserted_id
    ).update({operator: {"regex": B}})
    assert (await MaybeBytesRule.get(inserted.inserted_id)).regex == B


@pytest.mark.parametrize(
    "stage",
    [
        {"$replaceWith": {"_id": "$_id", "regex": B}},
        {"$replaceRoot": {"newRoot": {"_id": "$_id", "regex": B}}},
        {"$project": {"regex": B}},
    ],
    ids=["replaceWith", "replaceRoot", "project"],
)
async def test_a_bytes_pattern_is_written_by_a_rebuilding_stage(
    database, stage
):
    saved = await BytesRule(regex=A).insert()
    await BytesRule.find_one(BytesRule.id == saved.id).update([stage])
    assert (await BytesRule.get(saved.id)).regex == B


async def test_a_bytes_pattern_is_set_on_a_family_member_through_the_root(
    database,
):
    saved = await BytesFamilyMember(name="x").insert()
    await Family.find_one(Family.name == "x", with_children=True).update(
        Set({"regex": B})
    )
    assert (await BytesFamilyMember.get(saved.id)).regex == B
