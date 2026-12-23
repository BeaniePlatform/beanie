"""A write through Beanie clears the cached results of the model, of the views
over it and of the models that link to it (docs odm/cache.md "A write through
Beanie clears the cache")."""

import pytest
from pydantic import Field
from pymongo.errors import BulkWriteError

from beanie import Document, View
from beanie.bulk import BulkWriter
from beanie.fields import BackLink, Link
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.feature


class Thing(Document):
    name: str
    n: int

    class Settings:
        use_cache = True


class ThingView(View):
    name: str
    n: int

    class Settings:
        source = Thing
        pipeline = [{"$match": {"n": {"$gte": 0}}}]
        use_cache = True


@pytest.fixture
async def things():
    async with init(Thing, ThingView, on_view_change="recreate"):
        await Thing.insert_many([Thing(name=f"t{i}", n=i) for i in range(3)])
        yield


async def test_find_one_and_a_sum_read_the_database_after_a_write(things):
    async def one() -> Thing | None:
        return await Thing.find_one(Thing.n == 1)

    assert (await one()).name == "t1"
    assert await Thing.sum(Thing.n) == 3

    await Thing.find_one(Thing.n == 1).update(Set({Thing.name: "x"}))
    await Thing(name="more", n=10).insert()

    assert (await one()).name == "x"
    assert await Thing.sum(Thing.n) == 13


async def failing_bulk(duplicate) -> None:
    async with BulkWriter() as bulk:
        await Thing.insert_one(Thing(name="ok", n=40), bulk_writer=bulk)
        await Thing.insert_one(
            Thing(id=duplicate, name="dup", n=41), bulk_writer=bulk
        )


async def test_a_failed_bulk_commit_still_clears_the_cache(things):
    async def rows() -> list[int]:
        return [t.n for t in await Thing.find().sort("n").to_list()]

    assert await rows() == [0, 1, 2]
    duplicate = (await Thing.find_one(Thing.n == 0)).id

    with pytest.raises(BulkWriteError):
        await failing_bulk(duplicate)

    assert await rows() == [0, 1, 2, 40]


async def test_a_view_reads_the_database_after_its_source_is_written(things):
    async def names() -> list[str]:
        return [v.name for v in await ThingView.find_all().to_list()]

    assert await names() == ["t0", "t1", "t2"]

    await Thing.find_one(Thing.n == 0).update(Set({Thing.name: "z"}))

    assert await names() == ["z", "t1", "t2"]


class Tag(Document):
    name: str


class Article(Document):
    title: str
    tag: Link[Tag] | None = None
    tags: list[Link[Tag]] = []

    class Settings:
        use_cache = True


async def read_article() -> Article:
    found = await Article.find_one(Article.title == "a", fetch_links=True)
    assert found is not None
    return found


async def save_tag(tag: Tag) -> None:
    tag.name = "new"
    await tag.save()


async def update_tag(tag: Tag) -> None:
    await Tag.find_one(Tag.id == tag.id).update({"$set": {"name": "new"}})


async def delete_tag(tag: Tag) -> None:
    await tag.delete()


@pytest.mark.parametrize(
    "write,name",
    [(save_tag, "new"), (update_tag, "new"), (delete_tag, None)],
    ids=["save", "update", "delete"],
)
async def test_a_write_to_the_linked_class_clears_the_linking_class(
    write, name
):
    async with init(Tag, Article):
        tag = await Tag(name="old").insert()
        await Article(title="a", tag=tag).insert()
        assert (await read_article()).tag.name == "old"

        await write(tag)

        again = await read_article()
        assert getattr(again.tag, "name", None) == name


async def test_a_link_inside_a_list_is_a_dependency_too():
    async with init(Tag, Article):
        tag = await Tag(name="old").insert()
        await Article(title="a", tags=[tag]).insert()
        assert (await read_article()).tags[0].name == "old"

        await save_tag(tag)

        assert (await read_article()).tags[0].name == "new"


async def test_a_write_to_an_unrelated_collection_keeps_the_cache():
    async with init(Tag, Article, Thing):
        tag = await Tag(name="old").insert()
        await Article(title="a", tag=tag).insert()
        await read_article()
        await Thing(name="other", n=1).insert()
        await Article.get_pymongo_collection().update_many(
            {}, {"$set": {"title": "b"}}
        )

        cached = await read_article()

        assert cached.title == "a"


async def test_the_linked_class_set_up_after_the_model_counts_too():
    async with init(Article, Tag):
        tag = await Tag(name="old").insert()
        await Article(title="a", tag=tag).insert()
        assert (await read_article()).tag.name == "old"

        await save_tag(tag)

        assert (await read_article()).tag.name == "new"


class Owner(Document):
    name: str


class Tagged(Document):
    label: str
    owner: Link[Owner] | None = None


class Deep(Document):
    title: str
    tagged: Link[Tagged] | None = None

    class Settings:
        use_cache = True


async def test_a_link_of_a_linked_class_is_a_dependency_too():
    async with init(Deep, Tagged, Owner):
        owner = await Owner(name="old").insert()
        tagged = await Tagged(label="t", owner=owner).insert()
        await Deep(title="a", tagged=tagged).insert()

        async def read() -> Deep:
            found = await Deep.find_one(
                Deep.title == "a", fetch_links=True, nesting_depth=2
            )
            assert found is not None
            return found

        assert (await read()).tagged.owner.name == "old"

        owner.name = "new"
        await owner.save()

        assert (await read()).tagged.owner.name == "new"


class Boss(Document):
    name: str
    items: list[BackLink["Worker"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "boss"}
    )

    class Settings:
        use_cache = True


class Worker(Document):
    name: str
    boss: Link[Boss] | None = None


async def test_a_write_to_the_class_with_the_link_clears_the_back_link_read():
    Boss.model_rebuild()
    async with init(Boss, Worker):
        boss = await Boss(name="b").insert()
        worker = await Worker(name="old", boss=boss).insert()

        async def read() -> Boss:
            found = await Boss.find_one(Boss.name == "b", fetch_links=True)
            assert found is not None
            return found

        assert [w.name for w in (await read()).items] == ["old"]

        worker.name = "new"
        await worker.save()

        assert [w.name for w in (await read()).items] == ["new"]
