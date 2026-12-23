"""A compiled `re.Pattern` is stored as `bson.Regex` and read back as an equal
`re.Pattern` (same pattern, same flags) in every place a model can hold one:
a field, an Optional, a list, a dict, an embedded model, a bytes pattern; an
update value takes a compiled pattern too. Two writes are refused with a
`ModelError` and a hint, where the pattern would change without a sign: a text
pattern with `re.ASCII` (a stored regex has no ASCII flag) and a bytes pattern
in a field typed plain `re.Pattern` (it would read back as text). A stored regex that Python cannot
compile in a list or a dict is a StoredDataError."""

import re
from collections.abc import AsyncIterator
from typing import Any

import bson
import pytest
from pydantic import BaseModel

from beanie import Document
from beanie._odm.utils.encoder import Encoder
from beanie.bulk import BulkWriter
from beanie.exceptions import ModelError, StoredDataError
from beanie.operators import AddToSet, Push, Set, SetOnInsert
from tests.support.database import init

pytestmark = pytest.mark.feature

FLAGS = re.IGNORECASE | re.MULTILINE


class Rule(Document):
    name: str
    regex: re.Pattern[str]


class MaybeRule(Document):
    regex: re.Pattern[str] | None = None


class RuleList(Document):
    regexes: list[re.Pattern[str]]


class RuleDict(Document):
    by_name: dict[str, re.Pattern[str]]


class RulePart(BaseModel):
    regex: re.Pattern[str]


class RuleHolder(Document):
    part: RulePart


class BytesRule(Document):
    regex: re.Pattern[bytes]


class BareRule(Document):
    regex: re.Pattern


class BarePart(BaseModel):
    regex: re.Pattern


class BareRuleList(Document):
    regexes: list[re.Pattern]


class BareRuleDict(Document):
    by_name: dict[str, re.Pattern]


class BareRuleHolder(Document):
    part: BarePart


class BarePartList(Document):
    parts: list[BarePart]


class MaybeBareRule(Document):
    regex: re.Pattern | None = None


class AnyRule(Document):
    regex: Any = None


class Family(Document):
    name: str

    class Settings:
        is_root = True


class BareFamilyMember(Family):
    regex: re.Pattern | None = None


class TextOrBytesRule(Document):
    regex: re.Pattern[str] | re.Pattern[bytes]


@pytest.fixture
async def database() -> AsyncIterator[None]:
    async with init(
        Rule,
        MaybeRule,
        RuleList,
        RuleDict,
        RuleHolder,
        BytesRule,
        BareRule,
        BareRuleList,
        BareRuleDict,
        BareRuleHolder,
        BarePartList,
        MaybeBareRule,
        AnyRule,
        Family,
        BareFamilyMember,
        TextOrBytesRule,
    ):
        yield


async def raw(model: type[Document], document_id: object) -> dict:
    row = await model.beanie_model.pymongo_collection().find_one(
        {"_id": document_id}
    )
    assert row is not None
    return row


async def test_a_pattern_is_stored_as_a_regex_and_read_back_equal(database):
    original = re.compile(r"^a.+z$", FLAGS)
    saved = await Rule(name="x", regex=original).insert()
    assert (await raw(Rule, saved.id))["regex"] == bson.Regex("^a.+z$", 34 | 8)
    found = await Rule.get(saved.id)
    assert found.regex == original
    assert found.regex.pattern == "^a.+z$"
    assert found.regex.flags == original.flags
    assert found.regex.flags == int(FLAGS | re.UNICODE)


async def test_a_pattern_without_flags_keeps_only_the_default_flag(database):
    saved = await Rule(name="x", regex=re.compile(r"a")).insert()
    found = await Rule.get(saved.id)
    assert found.regex == re.compile(r"a")
    assert found.regex.flags == int(re.UNICODE)


async def test_a_pattern_with_dotall_and_verbose_keeps_every_flag(database):
    original = re.compile(r"^1?$|^(11+?)\1+$", re.DOTALL | re.VERBOSE)
    saved = await Rule(name="x", regex=original).insert()
    found = await Rule.get(saved.id)
    assert found.regex == original
    assert found.regex.pattern == r"^1?$|^(11+?)\1+$"
    assert found.regex.flags == original.flags


async def test_find_one_and_find_read_a_pattern_back(database):
    original = re.compile(r"b+", re.IGNORECASE)
    await Rule(name="x", regex=original).insert()
    one = await Rule.find_one(Rule.name == "x")
    assert one.regex == original
    many = await Rule.find(Rule.name == "x").to_list()
    assert [rule.regex for rule in many] == [original]


async def test_an_optional_pattern_reads_back_a_pattern_and_a_none(database):
    original = re.compile(r"^o", re.MULTILINE)
    with_pattern = await MaybeRule(regex=original).insert()
    without = await MaybeRule().insert()
    assert (await MaybeRule.get(with_pattern.id)).regex == original
    assert (await MaybeRule.get(with_pattern.id)).regex.flags == original.flags
    assert (await MaybeRule.get(without.id)).regex is None


async def test_a_list_of_patterns_reads_back_in_order(database):
    originals = [re.compile(r"a"), re.compile(r"b", re.IGNORECASE)]
    saved = await RuleList(regexes=originals).insert()
    found = await RuleList.get(saved.id)
    assert found.regexes == originals
    assert [item.flags for item in found.regexes] == [
        item.flags for item in originals
    ]


async def test_a_dict_of_patterns_reads_back_by_key(database):
    originals = {"x": re.compile(r"x+"), "y": re.compile(r"y", FLAGS)}
    saved = await RuleDict(by_name=originals).insert()
    found = await RuleDict.get(saved.id)
    assert found.by_name == originals
    assert found.by_name["y"].flags == originals["y"].flags


async def test_a_pattern_in_an_embedded_model_reads_back(database):
    original = re.compile(r"^e", FLAGS)
    saved = await RuleHolder(part=RulePart(regex=original)).insert()
    found = await RuleHolder.get(saved.id)
    assert found.part.regex == original


async def test_a_saved_change_of_a_pattern_reads_back(database):
    saved = await Rule(name="x", regex=re.compile(r"a")).insert()
    saved.regex = re.compile(r"c", re.IGNORECASE)
    await saved.save()
    found = await Rule.get(saved.id)
    assert found.regex == re.compile(r"c", re.IGNORECASE)


async def test_a_pattern_in_an_update_value_is_stored_and_read_back(database):
    saved = await Rule(name="x", regex=re.compile(r"a")).insert()
    updated = re.compile(r"^u", re.IGNORECASE | re.MULTILINE)
    await saved.set({Rule.regex: updated})
    assert (await raw(Rule, saved.id))["regex"] == bson.Regex("^u", 42)
    found = await Rule.get(saved.id)
    assert found.regex == updated
    assert found.regex.flags == updated.flags


async def test_a_bytes_pattern_reads_back_as_a_bytes_pattern(database):
    original = re.compile(rb"^b+", re.IGNORECASE)
    saved = await BytesRule(regex=original).insert()
    assert (await raw(BytesRule, saved.id))["regex"] == bson.Regex("^b+", 2)
    found = await BytesRule.get(saved.id)
    assert found.regex == original
    assert found.regex.pattern == rb"^b+"
    assert found.regex.flags == original.flags


async def test_a_stored_regex_with_the_unicode_flag_is_a_bytes_pattern_without_it(
    database,
):
    collection = BytesRule.beanie_model.pymongo_collection()
    inserted = await collection.insert_one(
        {"regex": bson.Regex("^b", re.IGNORECASE | re.UNICODE)}
    )
    found = await BytesRule.get(inserted.inserted_id)
    assert found.regex.pattern == b"^b"
    assert found.regex.flags == int(re.IGNORECASE)


async def test_a_bytes_pattern_with_non_ascii_text_reads_back_as_the_same_bytes(
    database,
):
    original = re.compile("é+".encode())
    saved = await BytesRule(regex=original).insert()
    found = await BytesRule.get(saved.id)
    assert found.regex.pattern == b"\xc3\xa9+"
    assert found.regex == original


ASCII_TEXT = (
    "Cannot write a pattern with re.ASCII: a stored regex has no ASCII flag, "
    "so the flag would be lost and the pattern would read back unequal (a "
    "text pattern with UNICODE, where `\\w` matches more letters)."
)
ASCII_HINT = (
    "Pass a pattern without re.ASCII and write the class you mean, for "
    "example `[a-zA-Z0-9_]` instead of `\\w`."
)
BYTES_HINT = "Type the field re.Pattern[bytes], for example `pattern: re.Pattern[bytes]`."
ASCII = re.compile(r"\w+", re.ASCII)
BYTES = re.compile(rb"^b+", re.IGNORECASE)


def bytes_text(model: str) -> str:
    return (
        f"{model}: a bytes pattern is written in a field typed re.Pattern, "
        "and it would read back as a text pattern."
    )


def assert_ascii_refused(
    caught: pytest.ExceptionInfo[ModelError], place: str | None = None
) -> None:
    assert type(caught.value) is ModelError
    expected = f"{place}: {ASCII_TEXT}" if place else ASCII_TEXT
    assert str(caught.value) == expected
    assert caught.value.beanie_hint == ASCII_HINT


def assert_bytes_refused(
    caught: pytest.ExceptionInfo[ModelError], model: str
) -> None:
    assert type(caught.value) is ModelError
    assert str(caught.value) == bytes_text(model)
    assert caught.value.beanie_hint == BYTES_HINT


async def test_re_ascii_is_refused_on_insert_and_nothing_is_written(database):
    with pytest.raises(ModelError) as caught:
        await Rule(name="x", regex=ASCII).insert()
    assert_ascii_refused(caught, "Rule.regex")
    assert await Rule.count() == 0


async def test_re_ascii_is_refused_on_save_and_the_row_stays(database):
    saved = await Rule(name="x", regex=re.compile(r"a")).insert()
    saved.regex = ASCII
    with pytest.raises(ModelError) as caught:
        await saved.save()
    assert_ascii_refused(caught, "Rule.regex")
    assert (await Rule.get(saved.id)).regex == re.compile(r"a")


async def test_re_ascii_is_refused_in_an_update_value(database):
    saved = await Rule(name="x", regex=re.compile(r"a")).insert()
    with pytest.raises(ModelError) as caught:
        await saved.set({Rule.regex: ASCII})
    assert_ascii_refused(caught, "Rule")
    assert (await Rule.get(saved.id)).regex == re.compile(r"a")


async def test_re_ascii_is_refused_in_a_list_a_dict_and_a_model(database):
    for document, place in (
        (RuleList(regexes=[re.compile(r"a"), ASCII]), "RuleList.regexes"),
        (RuleDict(by_name={"x": ASCII}), "RuleDict.by_name"),
        (RuleHolder(part=RulePart(regex=ASCII)), "RuleHolder.part"),
    ):
        with pytest.raises(ModelError) as caught:
            await document.insert()
        assert_ascii_refused(caught, place)


async def test_re_ascii_is_refused_in_a_query_value(database):
    with pytest.raises(ModelError) as caught:
        await Rule.find(Rule.regex == ASCII).to_list()
    assert_ascii_refused(caught, "Rule")


async def test_re_ascii_is_refused_in_a_bulk_writer_insert(database):
    with pytest.raises(ModelError) as caught:
        async with BulkWriter() as writer:
            await Rule.insert_one(
                Rule(name="x", regex=ASCII), bulk_writer=writer
            )
    assert_ascii_refused(caught, "Rule.regex")
    assert await Rule.count() == 0


def test_re_ascii_is_refused_by_the_encoder_itself():
    with pytest.raises(ModelError) as caught:
        Encoder().encode({"regex": ASCII})
    assert_ascii_refused(caught)


async def test_a_bytes_pattern_in_a_bare_field_is_refused_on_insert(database):
    with pytest.raises(ModelError) as caught:
        await BareRule(regex=BYTES).insert()
    assert_bytes_refused(caught, "BareRule")
    assert await BareRule.count() == 0


async def test_a_bytes_pattern_in_a_bare_field_is_refused_on_save(database):
    saved = await BareRule(regex=re.compile(r"a")).insert()
    saved.regex = BYTES
    with pytest.raises(ModelError) as caught:
        await saved.save()
    assert_bytes_refused(caught, "BareRule")
    assert (await BareRule.get(saved.id)).regex == re.compile(r"a")


async def test_a_bytes_pattern_in_a_bare_field_is_refused_in_an_update(
    database,
):
    saved = await BareRule(regex=re.compile(r"a")).insert()
    with pytest.raises(ModelError) as caught:
        await saved.set({BareRule.regex: BYTES})
    assert_bytes_refused(caught, "BareRule")
    assert (await BareRule.get(saved.id)).regex == re.compile(r"a")


async def test_a_bytes_pattern_in_a_bare_list_a_dict_and_a_model_is_refused(
    database,
):
    for document, model in (
        (BareRuleList(regexes=[BYTES]), "BareRuleList"),
        (BareRuleDict(by_name={"x": BYTES}), "BareRuleDict"),
        (BareRuleHolder(part=BarePart(regex=BYTES)), "BareRuleHolder"),
        (TextOrBytesRule(regex=BYTES), "TextOrBytesRule"),
    ):
        with pytest.raises(ModelError) as caught:
            await document.insert()
        assert_bytes_refused(caught, model)


async def test_a_bytes_pattern_in_a_bare_field_is_refused_in_a_bulk_writer(
    database,
):
    with pytest.raises(ModelError) as caught:
        async with BulkWriter() as writer:
            await BareRule.insert_one(
                BareRule(regex=BYTES), bulk_writer=writer
            )
    assert_bytes_refused(caught, "BareRule")
    assert await BareRule.count() == 0


ASCII_BYTES = re.compile(rb"a+", re.ASCII)
SOME = re.compile(r"a")


async def test_re_ascii_on_a_bytes_pattern_is_refused_too(database):
    with pytest.raises(ModelError) as caught:
        await BytesRule(regex=ASCII_BYTES).insert()
    assert_ascii_refused(caught, "BytesRule.regex")
    assert await BytesRule.count() == 0


async def test_re_ascii_is_refused_in_an_any_field(database):
    with pytest.raises(ModelError) as caught:
        await AnyRule(regex=ASCII).insert()
    assert_ascii_refused(caught, "AnyRule.regex")


async def test_re_ascii_is_refused_in_a_pipeline_update(database):
    saved = await Rule(name="x", regex=SOME).insert()
    for stage in ("$set", "$addFields"):
        with pytest.raises(ModelError) as caught:
            await Rule.find_one(Rule.id == saved.id).update(
                [{stage: {"regex": ASCII}}]
            )
        assert_ascii_refused(caught, "Rule")


async def test_a_bytes_pattern_is_refused_by_push_add_to_set_and_each(
    database,
):
    saved = await BareRuleList(regexes=[]).insert()
    where = BareRuleList.id == saved.id
    for operator, value in (
        (Push, BYTES),
        (AddToSet, BYTES),
        (Push, {"$each": [SOME, BYTES]}),
    ):
        with pytest.raises(ModelError) as caught:
            await BareRuleList.find_one(where).update(
                operator({"regexes": value})
            )
        assert_bytes_refused(caught, "BareRuleList")
    assert (await BareRuleList.get(saved.id)).regexes == []


async def test_a_bytes_pattern_is_refused_by_set_on_insert(database):
    with pytest.raises(ModelError) as caught:
        await BareRule.find_one(BareRule.regex == SOME).update(
            SetOnInsert({"regex": BYTES}), upsert=True
        )
    assert_bytes_refused(caught, "BareRule")
    assert await BareRule.count() == 0


@pytest.mark.parametrize(
    "path", ["regexes.0", "regexes.$[]", "regexes.$[e]", "regexes.$"]
)
async def test_a_bytes_pattern_is_refused_at_a_position_of_a_list(
    database, path
):
    saved = await BareRuleList(regexes=[SOME]).insert()
    query = BareRuleList.find_one(
        {"_id": saved.id, "regexes": {"$type": "regex"}}
    )
    # the filter of an array is given only where the path names it
    options = (
        {"array_filters": [{"e": {"$type": "regex"}}]} if "[e]" in path else {}
    )
    with pytest.raises(ModelError) as caught:
        await query.update(Set({path: BYTES}), **options)
    assert_bytes_refused(caught, "BareRuleList")


async def test_a_bytes_pattern_is_refused_in_a_list_of_models(database):
    saved = await BarePartList(parts=[BarePart(regex=SOME)]).insert()
    with pytest.raises(ModelError) as caught:
        await BarePartList.find_one(BarePartList.id == saved.id).update(
            Set({"parts.$[].regex": BYTES})
        )
    assert_bytes_refused(caught, "BarePartList")


@pytest.mark.parametrize("path", ["by_name.0", "by_name.x"])
async def test_a_bytes_pattern_is_refused_under_a_dict_key_of_digits_or_not(
    database, path
):
    keyed = await BareRuleDict(by_name={"0": SOME}).insert()
    with pytest.raises(ModelError) as caught:
        await BareRuleDict.find_one(BareRuleDict.id == keyed.id).update(
            Set({path: BYTES})
        )
    assert_bytes_refused(caught, "BareRuleDict")


async def test_a_bytes_pattern_is_refused_in_an_optional_field_and_a_union(
    database,
):
    maybe = await MaybeBareRule().insert()
    with pytest.raises(ModelError) as caught:
        await maybe.set({MaybeBareRule.regex: BYTES})
    assert_bytes_refused(caught, "MaybeBareRule")
    either = await TextOrBytesRule(regex=SOME).insert()
    with pytest.raises(ModelError) as caught:
        await either.set({TextOrBytesRule.regex: BYTES})
    assert_bytes_refused(caught, "TextOrBytesRule")


async def test_a_bytes_pattern_is_refused_in_a_pipeline_update(database):
    saved = await BareRule(regex=SOME).insert()
    for stage in ("$set", "$addFields"):
        with pytest.raises(ModelError) as caught:
            await BareRule.find_one(BareRule.id == saved.id).update(
                [{stage: {"regex": BYTES}}]
            )
        assert_bytes_refused(caught, "BareRule")
    assert (await BareRule.get(saved.id)).regex == SOME


async def test_a_bytes_pattern_is_refused_by_every_other_write_call(database):
    with pytest.raises(ModelError) as caught:
        await BareRule.insert_many(
            [BareRule(regex=SOME), BareRule(regex=BYTES)]
        )
    assert_bytes_refused(caught, "BareRule")
    saved = await BareRule(regex=SOME).insert()
    saved.regex = BYTES
    with pytest.raises(ModelError) as caught:
        await saved.replace()
    assert_bytes_refused(caught, "BareRule")
    with pytest.raises(ModelError) as caught:
        await BareRule.find_one(BareRule.id == saved.id).replace_one(
            BareRule(regex=BYTES)
        )
    assert_bytes_refused(caught, "BareRule")
    with pytest.raises(ModelError) as caught:
        await BareRule.replace_many([saved])
    assert_bytes_refused(caught, "BareRule")
    assert (await BareRule.get(saved.id)).regex == SOME


STAGES = [
    ("$replaceWith", lambda value: {"_id": "$_id", "regex": value}),
    (
        "$replaceRoot",
        lambda value: {"newRoot": {"_id": "$_id", "regex": value}},
    ),
    ("$project", lambda value: {"regex": value}),
]


@pytest.mark.parametrize("operator", ["$min", "$max"])
async def test_a_bytes_pattern_is_refused_by_min_and_max(database, operator):
    saved = await BareRule(regex=SOME).insert()
    with pytest.raises(ModelError) as caught:
        await BareRule.find_one(BareRule.id == saved.id).update(
            {operator: {"regex": BYTES}}
        )
    assert_bytes_refused(caught, "BareRule")


@pytest.mark.parametrize("operator", ["$min", "$max"])
async def test_re_ascii_is_refused_by_min_and_max(database, operator):
    saved = await Rule(name="x", regex=SOME).insert()
    with pytest.raises(ModelError) as caught:
        await Rule.find_one(Rule.id == saved.id).update(
            {operator: {"regex": ASCII}}
        )
    assert_ascii_refused(caught, "Rule")


@pytest.mark.parametrize("name,body", STAGES, ids=[s[0] for s in STAGES])
async def test_a_bytes_pattern_is_refused_by_a_rebuilding_stage(
    database, name, body
):
    saved = await BareRule(regex=SOME).insert()
    with pytest.raises(ModelError) as caught:
        await BareRule.find_one(BareRule.id == saved.id).update(
            [{name: body(BYTES)}]
        )
    assert_bytes_refused(caught, "BareRule")
    assert (await BareRule.get(saved.id)).regex == SOME


@pytest.mark.parametrize("name,body", STAGES, ids=[s[0] for s in STAGES])
async def test_re_ascii_is_refused_by_a_rebuilding_stage(database, name, body):
    saved = await Rule(name="x", regex=SOME).insert()
    with pytest.raises(ModelError) as caught:
        await Rule.find_one(Rule.id == saved.id).update([{name: body(ASCII)}])
    assert_ascii_refused(caught, "Rule")


async def test_a_bytes_pattern_is_refused_for_a_member_through_the_root(
    database,
):
    saved = await BareFamilyMember(name="x").insert()
    with pytest.raises(ModelError) as caught:
        await Family.find_one(Family.name == "x", with_children=True).update(
            Set({"regex": BYTES})
        )
    assert_bytes_refused(caught, "BareFamilyMember")
    assert (await BareFamilyMember.get(saved.id)).regex is None


async def test_a_stored_regex_python_cannot_compile_in_a_list_is_refused(
    database,
):
    collection = RuleList.beanie_model.pymongo_collection()
    inserted = await collection.insert_one(
        {"regexes": [bson.Regex("a"), bson.Regex("(?<=a+)b")]}
    )
    with pytest.raises(StoredDataError) as caught:
        await RuleList.get(inserted.inserted_id)
    assert str(caught.value).endswith(
        "does not fit the model: regexes.1 (pattern_type)."
    )


async def test_a_stored_regex_python_cannot_compile_in_a_dict_is_refused(
    database,
):
    collection = RuleDict.beanie_model.pymongo_collection()
    inserted = await collection.insert_one(
        {"by_name": {"x": bson.Regex("a"), "y": bson.Regex("(?<=a+)b")}}
    )
    with pytest.raises(StoredDataError) as caught:
        await RuleDict.get(inserted.inserted_id)
    assert str(caught.value).endswith(
        "does not fit the model: by_name.y (pattern_type)."
    )
