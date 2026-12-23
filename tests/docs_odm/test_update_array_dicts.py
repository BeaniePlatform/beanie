"""BEANI-804 (row 436 B): a dict with `$` keys in Push, AddToSet and Pull is
the MongoDB update grammar, as in 2.x; a dict without them is a plain value.
The section "Arrays: a dict with $ keys" of docs/odm/update.md says so and
shows these examples, and the page must have that section."""

import pytest

from beanie import Document
from beanie.operators import AddToSet, Pull, Push
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "update.md"


class ArrayDoc(Document):
    tags: list[str] = []
    scores: list[int] = []
    notes: list[dict] = []

    class Settings:
        name = "doc_array_dicts_804"


@pytest.fixture
async def doc(fresh):
    await fresh(ArrayDoc)
    return await ArrayDoc(
        tags=["a"], scores=[1, 5, 9], notes=[{"text": "x"}]
    ).insert()


async def reload(doc):
    return await ArrayDoc.get(doc.id)


def test_the_page_has_the_section():
    text = PAGE.read_text(encoding="utf8")
    assert "## Arrays: a dict with $ keys" in text
    for word in ("$each", "$position", "$gt"):
        assert word in text


async def test_push_each_adds_every_element(doc):
    await doc.update(Push({ArrayDoc.tags: {"$each": ["b", "c"]}}))
    assert (await reload(doc)).tags == ["a", "b", "c"]


async def test_push_each_with_position_and_slice(doc):
    await doc.update(
        Push(
            {ArrayDoc.tags: {"$each": ["x", "y"], "$position": 0, "$slice": 2}}
        )
    )
    assert (await reload(doc)).tags == ["x", "y"]


async def test_add_to_set_each_adds_only_the_missing(doc):
    await doc.update(AddToSet({ArrayDoc.tags: {"$each": ["a", "b"]}}))
    assert (await reload(doc)).tags == ["a", "b"]


async def test_pull_with_a_condition_removes_the_matching_elements(doc):
    await doc.update(Pull({ArrayDoc.scores: {"$gt": 4}}))
    assert (await reload(doc)).scores == [1]


async def test_pull_with_a_plain_value_removes_the_equal_elements(doc):
    await doc.update(Pull({ArrayDoc.tags: "a"}))
    assert (await reload(doc)).tags == []


async def test_a_dict_without_dollar_keys_is_one_plain_value(doc):
    await doc.update(Push({ArrayDoc.notes: {"text": "y"}}))
    assert (await reload(doc)).notes == [{"text": "x"}, {"text": "y"}]
