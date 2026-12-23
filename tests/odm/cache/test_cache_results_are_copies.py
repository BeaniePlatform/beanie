"""What a caller does with a result must not change what the cache holds
(docs odm/cache.md "What you get is yours"): every case changes the result it
got, on a miss and on a hit, and then asks again. A hit equals a miss, also
for the BSON options of the client."""

import copy
import datetime as dt
from typing import Any

import pytest
from pydantic import BaseModel

from beanie import Document
from beanie.fields import Link
from tests.support.database import init, init_with_client_options

pytestmark = pytest.mark.feature


class Basket(Document):
    name: str
    tags: list[str] = []
    extra: Any = None
    nested: dict[str, Any] = {}

    class Settings:
        use_cache = True


PIPELINE = [{"$project": {"name": 1, "tags": 1, "extra": 1}}]


@pytest.fixture
async def baskets():
    async with init(Basket):
        await Basket(
            name="a",
            tags=["x", "y"],
            extra={"deep": [1, 2]},
            nested={"k": {"inner": [1]}},
        ).insert()
        yield


async def warm(read, hit: bool) -> None:
    """Fill the cache; for a hit the caller reads again afterwards."""
    if hit:
        await read()


def change_raw(result: list[dict[str, Any]]) -> None:
    """Change a raw result in as many ways as a caller might."""
    for item in result:
        item["name"] = "changed"
        item["tags"].append("added")
        item["extra"]["deep"].append(99)
        item["added_key"] = 1
        item.pop("_id", None)
    result.append({"name": "extra row"})


@pytest.mark.parametrize("hit", [False, True], ids=["miss", "hit"])
async def test_a_raw_aggregation_result_that_was_changed_is_not_stored_so(
    baskets, hit
):
    def read():
        return Basket.aggregate(PIPELINE).to_list()

    await warm(read, hit)
    got = await read()
    original = copy.deepcopy(got)
    change_raw(got)

    assert await read() == original


async def test_two_hits_do_not_share_objects(baskets):
    await Basket.aggregate(PIPELINE).to_list()
    one = await Basket.aggregate(PIPELINE).to_list()
    two = await Basket.aggregate(PIPELINE).to_list()

    assert one is not two
    assert one[0] is not two[0]
    assert one[0]["tags"] is not two[0]["tags"]


@pytest.mark.parametrize("hit", [False, True], ids=["miss", "hit"])
async def test_documents_that_were_changed_are_not_stored_so(baskets, hit):
    def read():
        return Basket.find_all().to_list()

    await warm(read, hit)
    got = await read()
    expected = [d.model_copy(deep=True) for d in got]
    got[0].name = "changed"
    got[0].tags.append("added")
    got[0].extra["deep"].append(99)
    got[0].nested["k"]["inner"].append(2)

    assert await read() == expected


@pytest.mark.parametrize("hit", [False, True], ids=["miss", "hit"])
async def test_a_find_one_that_was_changed_is_not_stored_so(baskets, hit):
    def read():
        return Basket.find_one(Basket.name == "a")

    await warm(read, hit)
    got = await read()
    assert got is not None
    expected = got.model_copy(deep=True)
    got.name = "changed"
    got.tags.append("added")
    got.extra["deep"].append(99)

    again = await read()
    assert again == expected
    assert again is not got


async def test_projection_results_are_copies(baskets):
    class Summary(BaseModel):
        name: str
        tags: list[str] = []
        extra: Any = None

    first = await Basket.find_all().project(Summary).to_list()
    first[0].tags.append("added")
    first[0].extra["deep"].append(99)

    again = await Basket.find_all().project(Summary).to_list()

    assert again[0].tags == ["x", "y"]
    assert again[0].extra == {"deep": [1, 2]}


class Owner(Document):
    name: str


class Pet(Document):
    name: str
    owner: Link[Owner] | None = None

    class Settings:
        use_cache = True


async def test_find_one_with_links_results_are_copies():
    async with init(Owner, Pet):
        owner = await Owner(name="Ann").insert()
        await Pet(name="Rex", owner=owner).insert()

        first = await Pet.find_one(Pet.name == "Rex", fetch_links=True)
        assert isinstance(first.owner, Owner)
        first.owner.name = "changed"
        first.name = "changed"
        second = await Pet.find_one(Pet.name == "Rex", fetch_links=True)
        assert second.name == "Rex"
        assert second.owner.name == "Ann"
        third = await Pet.find_one(Pet.name == "Rex", fetch_links=True)
        assert third is not second
        third.owner.name = "again"
        fourth = await Pet.find_one(Pet.name == "Rex", fetch_links=True)

    assert fourth.owner.name == "Ann"


class Stamp(Document):
    at: dt.datetime

    class Settings:
        use_cache = True


async def test_raw_results_of_a_tz_aware_client_stay_aware_on_a_hit():
    pipeline = [{"$project": {"at": 1}}]
    async with init_with_client_options(
        Stamp, client_options={"tz_aware": "true"}
    ):
        await Stamp(at=dt.datetime(2025, 1, 2, tzinfo=dt.UTC)).save()
        miss = await Stamp.aggregate(pipeline).to_list()
        hit = await Stamp.aggregate(pipeline).to_list()

    assert miss == hit
    assert hit[0]["at"].tzinfo is not None
