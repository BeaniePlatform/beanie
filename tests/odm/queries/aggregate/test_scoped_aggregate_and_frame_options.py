"""`FindMany.aggregate()`, `FindMany.frame()`, and `FindMany.distinct()` are
typed with `**options: Unpack[ScopedAggregateOptions]` (including all
`@overload` signatures), `frame()` applies `take_scope` (`with_deleted`,
`with_children`) including overriding an earlier `find()` scope, and `frame()`
does not forward the undocumented `links` parameter via driver kwargs."""

import inspect
import typing

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import FindMany, ScopedAggregateOptions
from tests.support.database import init

pytestmark = pytest.mark.feature


class SoftNote(Document):
    label: str

    class Settings:
        use_soft_delete = True


class Animal(Document):
    name: str

    class Settings:
        is_root = True


class Dog(Animal):
    breed: str = "mutt"


class Author(Document):
    name: str


class Article(Document):
    title: str
    author: Link[Author]


@pytest.fixture
async def database():
    async with init(SoftNote, Animal, Dog, Author, Article) as database:
        yield database


async def test_frame_applies_and_overrides_with_deleted_scope(database):
    live = await SoftNote(label="live").insert()
    gone = await SoftNote(label="gone").insert()
    await gone.delete()

    default_rows = await SoftNote.find().frame().to_list()
    assert [row["label"] for row in default_rows] == [live.label]

    with_deleted_rows = (
        await SoftNote.find().frame(with_deleted=True).to_list()
    )
    assert sorted(row["label"] for row in with_deleted_rows) == [
        "gone",
        "live",
    ]

    overridden_rows = (
        await SoftNote.find(with_deleted=True)
        .frame(with_deleted=False)
        .to_list()
    )
    assert [row["label"] for row in overridden_rows] == [live.label]


async def test_frame_applies_and_overrides_with_children_scope(database):
    await Animal(name="base").insert()
    await Dog(name="rex", breed="collie").insert()

    only_root = await Animal.find().frame(with_children=False).to_list()
    assert [row["name"] for row in only_root] == ["base"]

    all_rows = await Animal.find().frame(with_children=True).to_list()
    assert sorted(row["name"] for row in all_rows) == ["base", "rex"]

    overridden = (
        await Animal.find(with_children=True)
        .frame(with_children=False)
        .to_list()
    )
    assert [row["name"] for row in overridden] == ["base"]


async def test_frame_does_not_forward_undocumented_links_kwarg(database):
    author = await Author(name="Ada").insert()
    await Article(title="Notes", author=author).insert()

    # Normal frame keeps links enabled and resolves the linked field.
    resolved = (
        await Article.find()
        .frame()
        .select(Article.title, Article.author.name)
        .to_list()
    )
    assert len(resolved) == 1
    assert resolved[0]["title"] == "Notes"
    assert resolved[0]["author"] == {"name": "Ada"}

    # Passing undocumented links=False must not silently switch frame.links off:
    # it is treated as an unknown option and rejected by the server on execution.
    frame = Article.find().frame(links=False)
    assert frame.links is True
    with pytest.raises(QueryError, match="links") as caught:
        await frame.to_list()

    assert caught.value.beanie_hint


@pytest.mark.parametrize("method_name", ["aggregate", "frame", "distinct"])
def test_query_methods_and_overloads_use_unpacked_scoped_aggregate_options(
    method_name,
):
    method = getattr(FindMany, method_name)
    targets = [method, *typing.get_overloads(method)]
    if method_name in {"aggregate", "frame"}:
        assert len(targets) > 1
    for fn in targets:
        sig = inspect.signature(fn)
        assert "pymongo_kwargs" not in sig.parameters
        assert "options" in sig.parameters
        assert sig.parameters["options"].kind is inspect.Parameter.VAR_KEYWORD
        hints = typing.get_type_hints(fn)
        assert hints["options"] == typing.Unpack[ScopedAggregateOptions]
