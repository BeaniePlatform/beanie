"""keep_nulls false drops the fields that are None, at every depth and in the
extras, but never a None inside a dict or a list. The same in the two
outputs of one document: the dump and the snapshot."""

from collections.abc import AsyncIterator
from typing import Any

import bson
import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel

from beanie import Document
from beanie._odm.state import encode_tree
from beanie._odm.utils.encoder import Encoder
from tests.support.database import init

pytestmark = pytest.mark.feature

ROW_ID = bson.ObjectId("5eb7cf5a86d9755df3a6c593")


class Note(Document):
    note: str | None = None
    values: dict[str, Any] = {}
    tags: list[Any] = []


class NoNullsNote(Document):
    note: str | None = None
    values: dict[str, Any] = {}
    tags: list[Any] = []

    class Settings:
        keep_nulls = False


class Notes(BaseModel):
    note: str | None = None
    values: dict[str, Any] = {}
    tags: list[Any] = []
    inner: "Notes | None" = None


class Detail(BaseModel):
    first: str | None = None
    second: str = "kept"


class Outline(BaseModel):
    detail: Detail = Field(default_factory=Detail)
    top: str | None = None


class Looser(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = "n"
    maybe: int | None = None


class Nest(BaseModel):
    value: int | None = None
    looser: Looser = Looser(extra_none=None)


class Wrap(Document):
    body: "Notes | Outline | Nest | Looser | None" = None


def body_of(model: BaseModel, keep_nulls: bool) -> Any:
    """What a Document that holds `model` writes for it."""
    return Encoder.dump(Wrap(body=model), keep_nulls=keep_nulls)["body"]


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    async with init(Note, NoNullsNote, Wrap) as database:
        yield database


def two_outputs(document: Document, keep_nulls: bool = True) -> list[Any]:
    """The dump and the snapshot of one document, as dicts."""
    return [
        Encoder.dump(document, keep_nulls=keep_nulls),
        encode_tree(document, keep_nulls).to_dict(),
    ]


@pytest.mark.parametrize("document_class", [NoNullsNote, Note])
def test_keep_nulls_false_keeps_none_inside_dict_and_list(
    database, document_class
):
    document = document_class(
        id=ROW_ID, note=None, values={"k": None}, tags=[None, "a"]
    )
    expected = {"_id": ROW_ID, "values": {"k": None}, "tags": [None, "a"]}
    for result in two_outputs(document, keep_nulls=False):
        assert result == expected
        assert list(result) == list(expected)
    for result in two_outputs(document, keep_nulls=True):
        assert result["note"] is None


def test_keep_nulls_false_drops_fields_but_not_none_inside_dict_or_list(
    database,
):
    notes = Notes(
        note=None, values={"k": None}, tags=[None, "a"], inner=Notes()
    )
    result = body_of(notes, False)
    assert result == {
        "values": {"k": None},
        "tags": [None, "a"],
        "inner": {"values": {}, "tags": []},
    }
    kept = body_of(notes, True)
    assert kept["note"] is None
    assert kept["inner"]["inner"] is None


def test_keep_nulls_false_still_drops_none_at_every_level(database):
    assert body_of(Outline(), False) == {"detail": {"second": "kept"}}


def test_keep_nulls_true_keeps_none_fields_and_extras(database):
    actual = body_of(Looser(extra_none=None), True)
    assert actual["maybe"] is None
    assert "extra_none" in actual
    assert actual["extra_none"] is None


def test_keep_nulls_false_drops_none_fields_and_extras_at_every_depth(
    database,
):
    actual = body_of(Nest(), False)
    assert list(actual) == ["looser"]
    assert "maybe" not in actual["looser"]
    assert "extra_none" not in actual["looser"]
    assert actual["looser"]["name"] == "n"


class Content(BaseModel):
    kept: int = 1
    nothing: int | None = None


class RootHolder(Document):
    body: RootModel[Content]


async def test_keep_nulls_false_reaches_a_root_model_field():
    async with init(RootHolder):
        document = RootHolder(body=RootModel[Content](Content()))
        assert Encoder.dump(document, keep_nulls=False)["body"] == {"kept": 1}
        assert Encoder.dump(document, keep_nulls=True)["body"] == {
            "kept": 1,
            "nothing": None,
        }
        assert encode_tree(document, False).to_dict()["body"] == {"kept": 1}
