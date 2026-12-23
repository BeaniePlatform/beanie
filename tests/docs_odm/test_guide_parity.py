"""BEANI-252 parity check, part D (second half) and the reference sections:
what the migration guide says about the warning text, the root exceptions, the
fix tool, two views with one name, a frozen model in refresh() and a bytearray
field is what the code does."""

import importlib
import warnings

import pytest
from bson import ObjectId
from pydantic import ConfigDict, Field, ValidationError

from beanie import Document, View
from beanie.documents import MergeStrategy
from beanie.exceptions import (
    ApplyChangesError,
    InitError,
    MergeConflictError,
    UpdateError,
)
from beanie.fields import Link
from tests.support.database import init
from tests.support.process import REPOSITORY

GUIDE = (REPOSITORY / "docs" / "project" / "migrating-from-2x.md").read_text(
    encoding="utf-8"
)


def _entry(title: str) -> str:
    start = GUIDE.index(f"### {title}")
    end = GUIDE.index("\n### ", start + 1)
    return GUIDE[start:end]


def test_the_quoted_warning_text_is_the_real_text():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        old_link = importlib.import_module("beanie").Link

    assert old_link is Link
    text = str(caught[0].message)
    assert text in GUIDE
    assert "use beanie.fields.Link instead" not in GUIDE


def test_the_root_exports_one_exception_and_the_page_says_so():
    assert MergeConflictError.__module__.startswith("beanie")
    assert "the 12 names of the root" not in GUIDE
    assert "`MergeConflictError` (the only error the 2.2.0 root" in GUIDE


def test_the_page_names_no_fix_tool_that_does_not_exist():
    assert "fix tool" not in GUIDE
    assert "There is no command that rewrites imports" in GUIDE


def test_a_bytearray_field_needs_arbitrary_types_allowed():
    with pytest.raises(Exception, match="arbitrary_types_allowed"):

        class NoConfig(Document):
            data: bytearray

    assert "arbitrary_types_allowed" in _entry(
        "bytearray and datetime.time are stored"
    )


class ClashOrder(Document):
    n: int = 0

    class Settings:
        name = "d2_clash_orders"


class ViewA(View):
    n: int

    class Settings:
        name = "d2_clash_view"
        source = ClashOrder
        pipeline = [{"$match": {"n": {"$gt": 0}}}]


class ViewSame(View):
    n: int

    class Settings:
        name = "d2_clash_view"
        source = ClashOrder
        pipeline = [{"$match": {"n": {"$gt": 0}}}]


class ViewOther(View):
    n: int

    class Settings:
        name = "d2_clash_view"
        source = ClashOrder
        pipeline = [{"$match": {"n": {"$gt": 9}}}]


async def test_two_views_with_one_name_clash_only_with_another_pipeline():
    entry = _entry("View name clash at init")
    assert "same name, source and pipeline are accepted" in entry
    assert "different source or pipeline" in entry
    async with init(ClashOrder, ViewA, ViewSame):
        with pytest.raises(InitError):
            async with init(ClashOrder, ViewA, ViewOther):
                pass


class FieldFrozen(Document):
    n: int = 0
    tag: str = Field(default="a", frozen=True)

    class Settings:
        name = "d2_field_frozen"
        use_state_management = True


class ModelFrozen(Document):
    model_config = ConfigDict(frozen=True)
    n: int = 0

    class Settings:
        name = "d2_model_frozen"
        use_state_management = True


async def test_refresh_local_wraps_a_frozen_field_not_a_frozen_model():
    entry = _entry("sync(merge_strategy=local) raises ApplyChangesError")
    assert "frozen as a whole still raises the pydantic" in entry
    assert "Field is frozen" in entry
    async with init(FieldFrozen, ModelFrozen):
        field = await FieldFrozen(n=1).insert()
        await FieldFrozen.get_pymongo_collection().update_one(
            {"_id": field.id}, {"$set": {"n": 7}}
        )
        field.n = 2
        object.__setattr__(field, "tag", "changed")
        with pytest.raises(ApplyChangesError) as wrapped:
            await field.refresh(merge_strategy=MergeStrategy.LOCAL)
        assert isinstance(wrapped.value.__cause__, ValidationError)
        # a model frozen as a whole is not wrapped: the merge cannot set its id
        await ModelFrozen.get_pymongo_collection().insert_one(
            {"_id": (key := ObjectId()), "n": 1}
        )
        model = await ModelFrozen.get(key)
        await ModelFrozen.get_pymongo_collection().update_one(
            {"_id": key}, {"$set": {"n": 9}}
        )
        with pytest.raises(ValidationError) as raw:
            await model.refresh(merge_strategy=MergeStrategy.LOCAL)
        assert not isinstance(raw.value, ApplyChangesError)
        with pytest.raises(UpdateError) as wrong:
            await field.refresh(merge_strategy="nonsense")
        assert isinstance(wrong.value, ValueError)
