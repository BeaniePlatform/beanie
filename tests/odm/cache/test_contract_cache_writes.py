"""Every write through Beanie clears all cached results of its model (docs
odm/cache.md "A write through Beanie clears the cache"): after the write both
a query the write touched and one it did not read the database and show the
value the write changed."""

from collections.abc import Awaitable, Callable

import pytest

from beanie import Document
from beanie.bulk import BulkWriter
from beanie.operators import Set
from tests.support.database import init

pytestmark = pytest.mark.contract


class Thing(Document):
    name: str
    n: int

    class Settings:
        use_cache = True


Rows = list[tuple[str, int]]
INITIAL: Rows = [("t0", 0), ("t1", 1), ("t2", 2)]


async def first() -> Thing:
    found = await Thing.find_one(Thing.n == 0, ignore_cache=True)
    assert found is not None
    return found


async def insert() -> None:
    await Thing(name="new", n=10).insert()


async def save_new() -> None:
    await Thing(name="new", n=10).save()


async def save_existing() -> None:
    doc = await first()
    doc.name = "changed"
    await doc.save()


async def replace() -> None:
    doc = await first()
    doc.name = "replaced"
    await doc.replace()


async def delete() -> None:
    await (await first()).delete()


async def set_field() -> None:
    await (await first()).set({Thing.name: "set"})


async def inc() -> None:
    await (await first()).inc({Thing.n: 5})


async def update_with_operator() -> None:
    await (await first()).update(Set({Thing.name: "updated"}))


async def find_one_update() -> None:
    await Thing.find_one(Thing.n == 1).update(Set({Thing.name: "one"}))


async def find_update() -> None:
    await Thing.find(Thing.n >= 1).update(Set({Thing.name: "many"}))


async def find_delete() -> None:
    await Thing.find(Thing.n >= 1).delete()


async def find_one_delete() -> None:
    await Thing.find_one(Thing.n == 1).delete()


async def delete_all() -> None:
    await Thing.delete_all()


async def insert_many() -> None:
    await Thing.insert_many([Thing(name="a", n=20), Thing(name="b", n=21)])


async def insert_one() -> None:
    await Thing.insert_one(Thing(name="one", n=22))


async def upsert() -> None:
    await Thing.find_one(Thing.n == 77).upsert(
        Set({Thing.name: "up"}), on_insert=Thing(name="up", n=77)
    )


async def bulk_writer() -> None:
    async with BulkWriter() as bulk:
        await Thing.insert_one(Thing(name="bulk", n=30), bulk_writer=bulk)


async def replace_many() -> None:
    docs = await Thing.find(Thing.n >= 0, ignore_cache=True).to_list()
    for doc in docs:
        doc.name = "rm"
    await Thing.replace_many(docs)


async def update_all() -> None:
    await Thing.update_all(Set({Thing.name: "all"}))


WRITES: list[tuple[Callable[[], Awaitable[None]], Rows]] = [
    (insert, [*INITIAL, ("new", 10)]),
    (save_new, [*INITIAL, ("new", 10)]),
    (save_existing, [("changed", 0), ("t1", 1), ("t2", 2)]),
    (replace, [("replaced", 0), ("t1", 1), ("t2", 2)]),
    (delete, [("t1", 1), ("t2", 2)]),
    (set_field, [("set", 0), ("t1", 1), ("t2", 2)]),
    (inc, [("t1", 1), ("t2", 2), ("t0", 5)]),
    (update_with_operator, [("updated", 0), ("t1", 1), ("t2", 2)]),
    (find_one_update, [("t0", 0), ("one", 1), ("t2", 2)]),
    (find_update, [("t0", 0), ("many", 1), ("many", 2)]),
    (find_delete, [("t0", 0)]),
    (find_one_delete, [("t0", 0), ("t2", 2)]),
    (delete_all, []),
    (insert_many, [*INITIAL, ("a", 20), ("b", 21)]),
    (insert_one, [*INITIAL, ("one", 22)]),
    (upsert, [*INITIAL, ("up", 77)]),
    (bulk_writer, [*INITIAL, ("bulk", 30)]),
    (replace_many, [("rm", 0), ("rm", 1), ("rm", 2)]),
    (update_all, [("all", 0), ("all", 1), ("all", 2)]),
]


async def cached_rows() -> Rows:
    found = await Thing.find(Thing.n >= 0).sort("n").to_list()
    return [(t.name, t.n) for t in found]


@pytest.mark.parametrize(
    "write,expected", WRITES, ids=[w.__name__ for w, _ in WRITES]
)
async def test_a_write_makes_the_cached_results_read_the_database(
    write, expected
):
    async with init(Thing):
        await Thing.insert_many(
            [Thing(name=n, n=i) for i, n in enumerate(["t0", "t1", "t2"])]
        )
        assert await cached_rows() == INITIAL
        before_one = await Thing.find_one(Thing.name == "t2")
        assert before_one is not None

        await write()

        assert await cached_rows() == expected
        one = await Thing.find_one(Thing.name == "t2")
        fresh = await Thing.find_one(Thing.name == "t2", ignore_cache=True)
        assert one == fresh
