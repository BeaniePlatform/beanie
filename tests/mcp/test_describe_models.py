"""describe topic 'models': the application as written in the model classes."""

import functools
from collections.abc import AsyncIterator
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field
from pymongo import IndexModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._odm.actions import ActionDirections, ActionRegistry
from beanie.actions import Insert, Save, before_event
from beanie.fields import Indexed, Link, Sensitive, VectorIndex
from beanie.platform.mcp._toolbox import Toolbox
from beanie.platform.mcp._vocabulary import TOPICS
from tests.support.database import init
from tests.support.mcp import LocalAssistant

pytestmark = pytest.mark.feature


CALLS: list[str] = []


class Owner(Document):
    """A person who owns shops."""

    name: str


class Hidden(Document):
    """A model the reader may not see."""

    name: str


class Card(BaseModel):
    number: Sensitive[str]
    label: str = "main"


class Badge(BaseModel):
    level: int = 1


class Shop(Document):
    """A shop of the chain. Keeps its own books."""

    title: Annotated[str, Indexed(unique=True)] = Field(
        description="the public name", min_length=2
    )
    rating: int = Field(default=3, ge=1, le=5)
    secret: Sensitive[str] = Sensitive("hidden-default")
    owner: Link[Owner] | None = None
    rival: Link[Hidden] | None = None
    card: Card = Card(number=Sensitive("4111"))
    badge: Badge = Badge(level=2)
    marks: list[int] = [1, 2]
    meta: dict[str, Any] = {"a": 1}
    odd: dict[str, Any] = {"a": Badge()}

    @before_event(Insert, Save)
    def tidy_title(self) -> None:
        """Trims the title before it is written."""
        CALLS.append(self.title)
        self.title = self.title.strip()

    class Settings:
        indexes = [IndexModel([("rating", -1)], name="by_rating")]


class Plain(Document):
    note: str = ""
    tags: list[str] = Field(default_factory=list)
    code: int = Field(default=0, alias="c")


class Embedded(Document):
    text: str
    vec: list[float] = []

    class Settings:
        search_indexes = [
            VectorIndex(
                name="by_vec", path="vec", dimensions=3, similarity="cosine"
            )
        ]


class Quiet(Document):
    note: str = ""


def _box(db: AsyncDatabase[Any]) -> Toolbox:
    grants = [
        f"{m.beanie_model.collection_name}:view,query"
        for m in (Owner, Shop, Plain, Embedded)
    ]
    return LocalAssistant(
        db, *grants, models=[Owner, Shop, Plain, Hidden, Embedded]
    ).box


@pytest.fixture
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(
        Owner, Shop, Plain, Hidden, Embedded, skip_search_indexes=True
    ) as handle:
        await Owner(name="ann").insert()
        await Plain().insert()
        await Hidden(name="secret rival").insert()
        await Embedded(text="x").insert()
        yield handle.database


async def test_the_list_names_each_model_with_its_doc_and_hooks(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call("describe", {"topic": "models"})
    assert page["ok"] is True
    rows = {row["model"]: row for row in page["models"]}
    assert set(rows) == {"Owner", "Shop", "Plain", "Embedded"}
    assert rows["Shop"]["doc"] == ("A shop of the chain. Keeps its own books.")
    assert rows["Shop"]["hooks"] == ["tidy_title"]
    assert rows["Plain"]["doc"] is None
    assert rows["Plain"]["hooks"] == []


async def test_one_model_shows_fields_constraints_and_links(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    fields = {f["name"]: f for f in page["fields"]}
    assert fields["title"]["description"] == "the public name"
    assert fields["title"]["required"] is True
    assert any("min_length=2" in c for c in fields["title"]["constraints"])
    assert fields["rating"]["default"] == 3
    assert any("ge=1" in c for c in fields["rating"]["constraints"])
    assert any("le=5" in c for c in fields["rating"]["constraints"])
    assert page["links"]["owner"] == {
        "to": "Owner",
        "kind": "OPTIONAL_DIRECT",
    }


async def test_a_sensitive_field_shows_no_default(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    secret = next(f for f in page["fields"] if f["name"] == "secret")
    assert secret["sensitive"] is True
    assert "default" not in secret
    assert "hidden-default" not in str(page)


async def test_one_model_shows_declared_indexes(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    by_keys = {tuple(map(tuple, i["keys"])): i for i in page["indexes"]}
    assert by_keys[("title", 1),]["unique"] is True
    assert by_keys[("rating", -1),]["name"] == "by_rating"


async def test_hooks_are_listed_with_direction_events_and_doc_and_not_run(
    database: AsyncDatabase[Any],
) -> None:
    box = _box(database)
    page = await box.call("describe", {"topic": "models", "model": "Shop"})
    [hook] = page["hooks"]
    assert hook["name"] == "tidy_title"
    assert hook["direction"] == "BEFORE"
    assert set(hook["events"]) == {"INSERT", "SAVE"}
    assert hook["doc"] == "Trims the title before it is written."
    assert CALLS == []


async def test_an_unknown_model_is_refused_with_a_hint(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shp"}
    )
    assert page["ok"] is False
    assert "Shop" in page["error"]
    assert "Models: " in page["hint"]


async def test_a_closed_collection_is_not_listed(
    database: AsyncDatabase[Any],
) -> None:
    name = Shop.beanie_model.collection_name
    box = LocalAssistant(
        database, f"{name}:view,query", models=[Owner, Shop, Plain, Hidden]
    ).box
    page = await box.call("describe", {"topic": "models"})
    assert [row["model"] for row in page["models"]] == ["Shop"]
    refused = await box.call("describe", {"topic": "models", "model": "Owner"})
    assert refused["ok"] is False


async def test_the_topic_is_listed_in_the_tool_schema(
    database: AsyncDatabase[Any],
) -> None:
    box = _box(database)
    page = await box.call("describe", {"topic": "database"})
    assert page["ok"] is True
    describe = next(t for t in box.tools() if t.name == "describe")
    assert "models" in describe.schema["properties"]["topic"]["enum"]
    assert "model" in describe.schema["properties"]


async def test_a_hook_that_cannot_be_read_is_reported_unavailable() -> None:
    async with init(Quiet) as handle:
        await Quiet().insert()
        ActionRegistry.add_action(
            Quiet,
            [Insert],
            ActionDirections.AFTER,
            functools.partial(print, "x"),
        )
        name = Quiet.beanie_model.collection_name
        box = LocalAssistant(
            handle.database, f"{name}:view", models=[Quiet]
        ).box
        page = await box.call(
            "describe", {"topic": "models", "model": "Quiet"}
        )
        [hook] = page["hooks"]
        assert hook["available"] is False
        assert "name" not in hook
        assert hook["direction"] == "AFTER"
        listed = await box.call("describe", {"topic": "models"})
        assert listed["models"][0]["hooks"] == []


async def test_defaults_factories_and_stored_names_are_shown(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Plain"}
    )
    fields = {f["name"]: f for f in page["fields"]}
    assert fields["tags"]["default_factory"] == "list"
    assert fields["code"]["stored_as"] == "c"
    assert "stored_as" not in fields["note"]
    assert fields["note"]["default"] == ""
    assert "description" not in fields["note"]


async def test_a_link_to_a_model_the_reader_may_not_use_is_not_named(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    assert page["links"]["rival"] == {"to": None, "readable": False}
    assert page["links"]["owner"]["to"] == "Owner"
    rival = next(f for f in page["fields"] if f["name"] == "rival")
    assert rival["type"] == "Link"
    assert "Hidden" not in str(page)


async def test_search_indexes_are_listed_with_their_definition(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Embedded"}
    )
    [index] = page["search_indexes"]
    assert index["name"] == "by_vec"
    assert index["kind"] == "VectorIndex"
    assert index["definition"] == {
        "fields": [
            {
                "type": "vector",
                "path": "vec",
                "numDimensions": 3,
                "similarity": "cosine",
            }
        ]
    }


async def test_a_nested_sensitive_field_shows_no_default(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    card = next(f for f in page["fields"] if f["name"] == "card")
    assert card["sensitive"] is True
    assert "default" not in card
    assert "4111" not in str(page)


async def test_a_default_that_is_not_plain_data_shows_its_type_only(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    fields = {f["name"]: f for f in page["fields"]}
    assert fields["badge"]["default"] == "<Badge>"
    assert fields["marks"]["default"] == [1, 2]


async def test_the_type_of_a_field_is_written_plainly(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    fields = {f["name"]: f for f in page["fields"]}
    assert fields["title"]["type"] == "str"
    assert fields["rating"]["type"] == "int"
    assert fields["marks"]["type"] == "list[int]"
    assert fields["owner"]["type"] == "Link[Owner] | None"
    plain = await _box(database).call(
        "describe", {"topic": "models", "model": "Plain"}
    )
    assert {f["name"]: f["type"] for f in plain["fields"]}[
        "tags"
    ] == "list[str]"


def test_every_topic_is_named_in_the_describe_description(
    database: AsyncDatabase[Any],
) -> None:
    describe = next(t for t in _box(database).tools() if t.name == "describe")
    for topic in TOPICS:
        assert f"'{topic.name}'" in describe.description


async def test_a_default_object_is_shown_only_when_all_of_it_is_plain(
    database: AsyncDatabase[Any],
) -> None:
    page = await _box(database).call(
        "describe", {"topic": "models", "model": "Shop"}
    )
    fields = {f["name"]: f for f in page["fields"]}
    assert fields["meta"]["default"] == {"a": 1}
    assert fields["odd"]["default"] == "<dict>"


async def test_the_hint_says_none_when_no_model_may_be_used(
    database: AsyncDatabase[Any],
) -> None:
    name = Plain.beanie_model.collection_name
    box = LocalAssistant(database, f"{name}:view", models=[Hidden]).box
    page = await box.call("describe", {"topic": "models", "model": "Hidden"})
    assert page["ok"] is False
    assert page["hint"] == "Models: none"
