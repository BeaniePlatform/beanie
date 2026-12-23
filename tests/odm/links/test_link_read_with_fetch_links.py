"""Reading `Document` models with `Link` fields, with and without `fetch_links=True`."""

from typing import Annotated

import pytest
from pydantic import ConfigDict

from beanie import Document
from beanie.fields import Indexed, Link, WriteRules
from beanie.operators import In, Or
from tests.support.database import init

pytestmark = pytest.mark.feature


class Guard(Document):
    badge: int


class Gallery(Document):
    area: int
    ceiling: int
    guard: Link[Guard] | None = None


class Entrance(Document):
    clearance: int = 12
    gallery: Link[Gallery] | None = None
    guards: list[Link[Guard]] | None = None


class Courtyard(Document):
    perimeter: int = 80


class Garden(Document):
    beds: int
    trees: int


class Museum(Document):
    model_config = ConfigDict(extra="allow")

    galleries: list[Link[Gallery]]
    entrance: Link[Entrance]
    courtyard: Link[Courtyard] | None = None
    gardens: list[Link[Garden]] | None = None
    floor: Annotated[int, Indexed()] = 1
    title: Annotated[str, Indexed()]


@pytest.fixture
async def database():
    async with init(
        Guard, Gallery, Entrance, Courtyard, Garden, Museum
    ) as database:
        yield database


@pytest.fixture
async def single_museum(database):
    east_gallery = Gallery(area=120, ceiling=6, guard=Guard(badge=101))
    west_gallery = Gallery(area=95, ceiling=5, guard=Guard(badge=102))
    entrance = Entrance(
        clearance=12,
        gallery=Gallery(area=60, ceiling=4, guard=Guard(badge=103)),
        guards=[Guard(badge=104), Guard(badge=105)],
    )
    museum = Museum(
        galleries=[east_gallery, west_gallery],
        entrance=entrance,
        title="National Archive",
    )
    await museum.insert(link_rule=WriteRules.WRITE)
    return museum


@pytest.fixture
async def museum_catalog(database):
    museums: list[Museum] = []
    for idx in range(10):
        east_gallery = Gallery(
            area=100 + idx,
            ceiling=idx + 1,
            guard=Guard(badge=idx * 10 + 1),
        )
        west_gallery = Gallery(
            area=200 + idx,
            ceiling=idx + 2,
            guard=Guard(badge=idx * 10 + 2),
        )
        if idx % 2 == 0:
            courtyard: Courtyard | None = Courtyard(perimeter=80 + idx)
            gardens: list[Garden] | None = [
                Garden(beds=10 + idx, trees=20 + idx),
                Garden(beds=30 + idx, trees=40 + idx),
            ]
            entrance_gallery: Gallery | None = Gallery(
                area=50 + idx,
                ceiling=20 + idx,
                guard=Guard(badge=idx * 10 + 3),
            )
        else:
            courtyard = None
            gardens = None
            entrance_gallery = None

        entrance = Entrance(
            clearance=idx,
            gallery=entrance_gallery,
            guards=[Guard(badge=idx * 10 + 4), Guard(badge=idx * 10 + 5)],
        )
        museum = Museum(
            galleries=[east_gallery, west_gallery],
            entrance=entrance,
            courtyard=courtyard,
            gardens=gardens,
            floor=idx,
            title=f"Museum {idx}",
        )
        await museum.insert(link_rule=WriteRules.WRITE)
        if idx == 9:
            await museum.galleries[0].delete()
            await museum.galleries[1].guard.delete()
            await museum.entrance.delete()
        museums.append(museum)
    return museums


async def test_find_many_without_and_with_fetch_links_and_dangling_targets(
    museum_catalog,
):
    unfetched = (
        await Museum.find(Museum.floor > 2).sort(Museum.floor).to_list()
    )
    assert len(unfetched) == 7
    for doc in unfetched:
        assert isinstance(doc.entrance, Link)
        assert len(doc.galleries) == 2
        assert all(isinstance(g, Link) for g in doc.galleries)
        if doc.floor % 2 == 0:
            assert isinstance(doc.courtyard, Link)
            assert isinstance(doc.gardens, list)
            assert len(doc.gardens) == 2
            assert all(isinstance(g, Link) for g in doc.gardens)
        else:
            assert doc.courtyard is None
            assert doc.gardens is None

    fetched = (
        await Museum.find(Museum.floor > 2, fetch_links=True)
        .sort(Museum.floor)
        .to_list()
    )
    assert len(fetched) == 7
    for doc in fetched:
        if doc.floor < 9:
            assert isinstance(doc.entrance, Entrance)
            assert isinstance(doc.entrance.guards, list)
            assert len(doc.entrance.guards) == 2
            assert all(isinstance(g, Guard) for g in doc.entrance.guards)
            assert len(doc.galleries) == 2
            assert all(
                isinstance(g, Gallery) and isinstance(g.guard, Guard)
                for g in doc.galleries
            )
            if doc.floor % 2 == 0:
                assert isinstance(doc.courtyard, Courtyard)
                assert isinstance(doc.gardens, list)
                assert len(doc.gardens) == 2
                assert all(isinstance(g, Garden) for g in doc.gardens)
                assert isinstance(doc.entrance.gallery, Gallery)
                assert isinstance(doc.entrance.gallery.guard, Guard)
            else:
                assert doc.courtyard is None
                assert doc.gardens == []
                assert doc.entrance.gallery is None
        else:
            assert isinstance(doc.galleries[0], Link)
            assert isinstance(doc.galleries[1], Gallery)
            assert isinstance(doc.galleries[1].guard, Link)
            assert isinstance(doc.entrance, Link)
            await doc.fetch_link(Museum.entrance)
            assert isinstance(doc.entrance, Link)

    high_clearance = await Museum.find(
        Museum.entrance.clearance > 5, fetch_links=True
    ).to_list()
    assert len(high_clearance) == 3

    ceiling_five = await Museum.find(
        Museum.galleries.ceiling == 5, fetch_links=True
    ).to_list()
    assert len(ceiling_five) == 2

    limited = await Museum.find_many(
        Museum.floor > 5, limit=3, fetch_links=True
    ).to_list()
    assert len(limited) == 3


async def test_count_on_linked_field_criteria(museum_catalog):
    assert (
        await Museum.find(
            Museum.entrance.clearance > 5, fetch_links=True
        ).count()
        == 3
    )
    assert (
        await Museum.find_one(
            Museum.entrance.clearance > 5, fetch_links=True
        ).count()
        == 3
    )


async def test_find_one_and_get_with_fetch_links(single_museum):
    unfetched = await Museum.find_one(Museum.title == "National Archive")
    assert unfetched is not None
    assert isinstance(unfetched.entrance, Link)
    assert all(isinstance(g, Link) for g in unfetched.galleries)

    fetched_one = await Museum.find_one(
        Museum.title == "National Archive", fetch_links=True
    )
    assert fetched_one is not None
    assert isinstance(fetched_one.entrance, Entrance)
    assert all(isinstance(g, Gallery) for g in fetched_one.galleries)

    fetched_get = await Museum.get(single_museum.id, fetch_links=True)
    assert fetched_get is not None
    assert isinstance(fetched_get.entrance, Entrance)
    assert all(isinstance(g, Gallery) for g in fetched_get.galleries)


async def test_fetch_all_links_and_fetch_link(single_museum):
    doc = await Museum.find_one(Museum.title == "National Archive")
    assert doc is not None
    await doc.fetch_all_links()

    assert isinstance(doc.entrance, Entrance)
    assert isinstance(doc.entrance.gallery, Gallery)
    assert isinstance(doc.entrance.gallery.guard, Guard)
    assert isinstance(doc.entrance.guards, list)
    assert len(doc.entrance.guards) == 2
    assert all(isinstance(g, Guard) for g in doc.entrance.guards)
    assert len(doc.galleries) == 2
    assert all(
        isinstance(g, Gallery) and isinstance(g.guard, Guard)
        for g in doc.galleries
    )

    partial = await Museum.find_one(Museum.title == "National Archive")
    assert partial is not None
    await partial.fetch_link(Museum.entrance)

    assert isinstance(partial.entrance, Entrance)
    assert isinstance(partial.entrance.gallery, Gallery)
    assert isinstance(partial.entrance.gallery.guard, Guard)
    assert isinstance(partial.entrance.guards, list)
    assert len(partial.entrance.guards) == 2
    assert all(isinstance(g, Guard) for g in partial.entrance.guards)
    assert all(isinstance(g, Link) for g in partial.galleries)

    await partial.fetch_link(Museum.galleries)
    assert all(
        isinstance(g, Gallery) and isinstance(g.guard, Guard)
        for g in partial.galleries
    )


async def test_filter_by_linked_document_id(single_museum):
    entrance_id = single_museum.entrance.id

    unfetched_many = await Museum.find(
        Museum.entrance.id == entrance_id
    ).to_list()
    assert [doc.id for doc in unfetched_many] == [single_museum.id]

    fetched_many = await Museum.find(
        Museum.entrance.id == entrance_id, fetch_links=True
    ).to_list()
    assert [doc.id for doc in fetched_many] == [single_museum.id]
    assert isinstance(fetched_many[0].entrance, Entrance)

    unfetched_one = await Museum.find_one(Museum.entrance.id == entrance_id)
    assert unfetched_one is not None
    assert unfetched_one.id == single_museum.id

    fetched_one = await Museum.find_one(
        Museum.entrance.id == entrance_id, fetch_links=True
    )
    assert fetched_one is not None
    assert fetched_one.id == single_museum.id
    assert isinstance(fetched_one.entrance, Entrance)


async def test_nested_or_and_in_on_linked_document_id(museum_catalog):
    sample = (
        await Museum.find(Museum.floor <= 2, fetch_links=True)
        .sort(Museum.floor)
        .to_list()
    )
    assert len(sample) == 3
    first_id = sample[0].entrance.id
    second_id = sample[1].entrance.id
    third_id = sample[2].entrance.id
    expected_ids = {doc.id for doc in sample}

    criterion = Or(
        Museum.entrance.id == first_id,
        In(Museum.entrance.id, [second_id, third_id]),
    )

    unfetched = await Museum.find(criterion).to_list()
    assert len(unfetched) == 3
    assert {doc.id for doc in unfetched} == expected_ids

    fetched = await Museum.find(criterion, fetch_links=True).to_list()
    assert len(fetched) == 3
    assert {doc.id for doc in fetched} == expected_ids
    assert all(isinstance(doc.entrance, Entrance) for doc in fetched)


async def test_declared_model_fields_remain_intact_after_fetch_links(
    single_museum,
):
    expected_fields = {
        "id",
        "beanie_revision_id",
        "galleries",
        "entrance",
        "courtyard",
        "gardens",
        "title",
        "floor",
    }

    many = await Museum.find(
        Museum.title == "National Archive", fetch_links=True
    ).to_list()
    assert len(many) == 1
    assert set(type(many[0]).model_fields.keys()) == expected_fields

    one = await Museum.find_one(
        Museum.title == "National Archive", fetch_links=True
    )
    assert one is not None
    assert set(type(one).model_fields.keys()) == expected_fields


async def test_find_aggregate_without_and_with_fetch_links(single_museum):
    entrance_id = single_museum.entrance.id
    group_stage = {"$group": {"_id": "$floor", "total": {"$sum": 1}}}

    agg_unfetched = Museum.find(Museum.entrance.id == entrance_id).aggregate(
        [group_stage]
    )
    assert agg_unfetched.get_aggregation_pipeline() == [
        {"$match": {"entrance.$id": entrance_id}},
        group_stage,
    ]
    assert await agg_unfetched.to_list() == [
        {"_id": single_museum.floor, "total": 1}
    ]

    agg_fetched = Museum.find(
        Museum.entrance.id == entrance_id, fetch_links=True
    ).aggregate([group_stage])
    assert agg_fetched.get_aggregation_pipeline()[-2:] == [
        {"$match": {"entrance._id": entrance_id}},
        group_stage,
    ]
    assert await agg_fetched.to_list() == [
        {"_id": single_museum.floor, "total": 1}
    ]
