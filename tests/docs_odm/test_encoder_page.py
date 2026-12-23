"""docs/odm/defining-a-document.md, "How values are stored": the examples of
the section, with the stored forms that it promises, on a real MongoDB."""

import datetime as dt
import enum
from typing import Any

import pytest
from pydantic import BaseModel, Field

from beanie import Document
from beanie.exceptions import ModelError
from tests.support.database import DSN_VARIABLE, init, server_dsn
from tests.support.process import REPOSITORY

PAGE = REPOSITORY / "docs" / "odm" / "defining-a-document.md"


class Color(enum.Enum):
    RED = "r"
    BLUE = "b"


class Level(enum.IntEnum):
    LOW = 1


class Basket(Document):
    tags: set[str] = set()
    sizes: frozenset[int] = frozenset()

    class Settings:
        name = "doc_enc_basket"


class Palette(Document):
    colors: dict[Color, int] = {}
    levels: dict[Level, str] = {}
    counts: dict[int, str] = {}

    class Settings:
        name = "doc_enc_palette"


class Loose(Document):
    data: dict[Any, Any] = {}

    class Settings:
        name = "doc_enc_loose"


class Mixed(Document):
    items: set[Any] = set()

    class Settings:
        name = "doc_enc_mixed"


class Inner(BaseModel):
    token: str = Field("t", exclude_if=lambda value: True)


class Outer(Document):
    inner: Inner | None = None

    class Settings:
        name = "doc_enc_outer"


class InList(Document):
    inners: list[Inner] = []

    class Settings:
        name = "doc_enc_inlist"


class InDict(Document):
    inners: dict[str, Inner] = {}

    class Settings:
        name = "doc_enc_indict"


class Moment(Document):
    when: dt.datetime

    class Settings:
        name = "doc_enc_moment"


class Secret(Document):
    token: str = Field("t", exclude_if=lambda value: True)

    class Settings:
        name = "doc_enc_secret"


class Hidden(Document):
    token: str = Field("t", exclude=True)
    name: str = "n"

    class Settings:
        name = "doc_enc_hidden"


def _section() -> str:
    text = PAGE.read_text(encoding="utf8")
    assert "\n## How values are stored\n" in text
    return text.split("\n## How values are stored\n", 1)[1].split("\n## ", 1)[
        0
    ]


async def _raw(db, collection):
    return await db[collection].find_one({})


async def test_a_set_is_stored_as_a_sorted_list(fresh):
    db = await fresh(Basket)
    await Basket(tags={"b", "a", "c"}, sizes=frozenset({3, 1, 2})).insert()
    raw = await _raw(db, "doc_enc_basket")
    assert raw["tags"] == ["a", "b", "c"]
    assert raw["sizes"] == [1, 2, 3]
    loaded = await Basket.find_one()
    assert loaded.tags == {"a", "b", "c"}
    assert loaded.sizes == frozenset({1, 2, 3})
    section = _section()
    assert "sorted list" in section
    assert "their order is not fixed" in section
    assert 'tags={"b", "a", "c"}' in section


async def test_a_key_of_a_dict_is_stored_as_text(fresh):
    db = await fresh(Palette)
    await Palette(
        colors={Color.RED: 1, Color.BLUE: 2},
        levels={Level.LOW: "x"},
        counts={1: "a", 20: "b"},
    ).insert()
    raw = await _raw(db, "doc_enc_palette")
    assert raw["colors"] == {"r": 1, "b": 2}
    assert raw["levels"] == {"1": "x"}
    assert raw["counts"] == {"1": "a", "20": "b"}
    loaded = await Palette.find_one()
    assert loaded.colors == {Color.RED: 1, Color.BLUE: 2}
    assert loaded.counts == {1: "a", 20: "b"}
    section = _section()
    assert "enum member is stored as its value" in section
    assert "{Color.RED: 1}" in section


async def test_two_keys_with_the_same_text_are_refused(fresh):
    await fresh(Loose)
    with pytest.raises(ModelError, match="Two keys give the same text"):
        await Loose(data={1: "a", "1": "b"}).insert()
    section = _section()
    assert "ModelError" in section
    assert 'data={1: "a", "1": "b"}' in section


async def test_a_datetime_is_stored_in_utc(fresh):
    db = await fresh(Moment)
    plus_two = dt.timezone(dt.timedelta(hours=2))
    await Moment(when=dt.datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)).insert()
    raw = await _raw(db, "doc_enc_moment")
    assert raw["when"] == dt.datetime(2026, 1, 2, 10, 0)
    await Moment(when=dt.datetime(2026, 1, 2, 12, 0)).insert()
    stored = [
        row["when"] async for row in db["doc_enc_moment"].find().sort("when")
    ]
    assert stored == [
        dt.datetime(2026, 1, 2, 10, 0),
        dt.datetime(2026, 1, 2, 12, 0),
    ]
    section = _section()
    assert "UTC" in section
    assert "tz_aware=True" in section


async def test_a_datetime_comes_back_with_a_zone_on_a_tz_aware_client(
    monkeypatch,
):
    dsn = server_dsn()
    joiner = "&" if "?" in dsn else ("?" if dsn.endswith("/") else "/?")
    monkeypatch.setenv(
        DSN_VARIABLE,
        dsn + joiner + "tz_aware=true&uuidRepresentation=standard",
    )
    async with init(Moment):
        plus_two = dt.timezone(dt.timedelta(hours=2))
        moment = await Moment(
            when=dt.datetime(2026, 1, 2, 12, 0, tzinfo=plus_two)
        ).insert()
        loaded = await Moment.get(moment.id)
        assert loaded.when == dt.datetime(2026, 1, 2, 10, 0, tzinfo=dt.UTC)
        assert loaded.when.utcoffset() == dt.timedelta(0)


async def test_a_field_with_exclude_if_is_refused_when_the_class_is_set_up(
    fresh,
):
    with pytest.raises(ModelError, match="exclude_if"):
        await fresh(Secret)
    section = _section()
    assert "exclude_if" in section
    assert "exclude=True" in section


async def test_exclude_true_keeps_a_field_out_of_the_stored_document(fresh):
    db = await fresh(Hidden)
    await Hidden().insert()
    raw = await _raw(db, "doc_enc_hidden")
    assert "token" not in raw
    assert raw["name"] == "n"


async def test_a_set_of_mixed_types_is_stored_in_the_order_of_the_types(fresh):
    db = await fresh(Mixed)
    await Mixed(items={"b", 3, None, 1.5, "a"}).insert()
    raw = await _raw(db, "doc_enc_mixed")
    assert raw["items"] == [None, 1.5, 3, "a", "b"]
    assert "fixed order of their types" in _section()


@pytest.mark.parametrize("model", [Outer, InList, InDict])
async def test_exclude_if_is_refused_inside_a_nested_model_a_list_or_a_dict(
    fresh, model
):
    with pytest.raises(ModelError, match="exclude_if"):
        await fresh(model)
    assert "inside a nested model, a list or a dict" in _section()


async def test_a_naive_datetime_reads_back_naive_on_a_default_client(fresh):
    await fresh(Moment)
    await Moment(when=dt.datetime(2026, 1, 2, 12, 0)).insert()
    loaded = await Moment.find_one()
    assert loaded.when == dt.datetime(2026, 1, 2, 12, 0)
    assert loaded.when.tzinfo is None


async def test_objects_that_cannot_be_compared_do_not_make_the_sort_raise(
    fresh,
):
    from bson import DBRef

    class Refs(Document):
        refs: set[Any] = set()

        class Settings:
            name = "doc_enc_refs"

    db = await fresh(Refs)
    refs = {DBRef("a", 1), DBRef("a", 2), DBRef("b", 1)}
    await Refs(refs=refs).insert()
    raw = await _raw(db, "doc_enc_refs")
    assert len(raw["refs"]) == 3
    assert set(raw["refs"]) == refs
    assert "their order is not fixed" in _section()
