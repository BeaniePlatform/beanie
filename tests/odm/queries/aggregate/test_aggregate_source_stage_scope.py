"""Aggregation scope placement after MongoDB first-only source stages and the
public `scope_stages(model, ...)` helper."""

from typing import Any

import pytest
from pymongo import IndexModel

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import Link
from beanie.queries import AggregationQuery
from tests.support.database import init

pytestmark = pytest.mark.feature


class Place(Document):
    name: str
    city: str
    location: dict[str, Any]

    class Settings:
        use_soft_delete = True
        indexes = [
            IndexModel([("location", "2dsphere")], name="location_2dsphere")
        ]


class Venue(Document):
    name: str
    location: dict[str, Any]

    class Settings:
        is_root = True
        indexes = [
            IndexModel(
                [("location", "2dsphere")], name="venue_location_2dsphere"
            )
        ]


class Cafe(Venue):
    espresso: bool = True


class SoftMuseum(Venue):
    free_entry: bool = False

    class Settings:
        use_soft_delete = True


class PlainPlace(Document):
    name: str
    location: dict[str, Any]


class Visit(Document):
    visitor: str
    venue_name: str


class Owner(Document):
    handle: str


class Landmark(Document):
    name: str
    owner: Link[Owner]
    location: dict[str, Any]

    class Settings:
        use_soft_delete = True
        indexes = [
            IndexModel(
                [("location", "2dsphere")], name="landmark_location_2dsphere"
            )
        ]


def _point(lon: float, lat: float) -> dict[str, Any]:
    return {"type": "Point", "coordinates": [lon, lat]}


async def test_geonear_places_soft_delete_scope_after_source_stage_and_runs_on_mongodb():
    async with init(Place):
        await Place(
            name="Central Park", city="Rome", location=_point(12.5, 41.9)
        ).insert()
        closed = await Place(
            name="Closed Park", city="Rome", location=_point(12.51, 41.9)
        ).insert()
        await closed.delete()

        geo_stage = {
            "$geoNear": {
                "near": _point(12.5, 41.9),
                "distanceField": "dist",
                "spherical": True,
            }
        }
        query = Place.aggregate([geo_stage])
        pipeline = query.get_aggregation_pipeline()
        assert list(pipeline[0]) == ["$geoNear"]
        assert pipeline[1] == {"$match": Place.find_all().get_filter_query()}

        rows = await query.to_list()
        assert [row["name"] for row in rows] == ["Central Park"]
        assert rows[0]["dist"] == pytest.approx(0.0)

        with_deleted_query = Place.aggregate([geo_stage], with_deleted=True)
        assert with_deleted_query.get_aggregation_pipeline() == [geo_stage]
        all_rows = await with_deleted_query.to_list()
        assert [row["name"] for row in all_rows] == [
            "Central Park",
            "Closed Park",
        ]


async def test_geonear_with_user_filter_and_cut_places_match_and_cut_after_source_stage():
    async with init(Place):
        await Place(
            name="Beta Forum", city="Rome", location=_point(12.5, 41.9)
        ).insert()
        await Place(
            name="Alpha Forum", city="Rome", location=_point(12.51, 41.9)
        ).insert()
        await Place(
            name="Duomo", city="Milan", location=_point(12.52, 41.9)
        ).insert()
        deleted = await Place(
            name="Aaa Deleted", city="Rome", location=_point(12.5, 41.9)
        ).insert()
        await deleted.delete()

        geo_stage = {
            "$geoNear": {
                "near": _point(12.5, 41.9),
                "distanceField": "dist",
                "spherical": True,
            }
        }
        project_stage = {"$project": {"name": 1, "dist": 1}}
        query = (
            Place.find(Place.city == "Rome")
            .sort("name")
            .skip(1)
            .limit(1)
            .aggregate([geo_stage, project_stage])
        )
        pipeline = query.get_aggregation_pipeline()
        assert list(pipeline[0]) == ["$geoNear"]
        assert list(pipeline[1]) == ["$match"]
        assert {"$skip": 1} in pipeline
        assert {"$limit": 1} in pipeline
        assert pipeline[-1] == project_stage

        rows = await query.to_list()
        assert [row["name"] for row in rows] == ["Beta Forum"]


async def test_geonear_with_fetch_links_keeps_source_stage_first_and_resolves_links():
    async with init(Owner, Landmark):
        ada = await Owner(handle="ada").insert()
        await Landmark(
            name="Colosseum", owner=ada, location=_point(12.5, 41.9)
        ).insert()
        ruin = await Landmark(
            name="Closed Ruin", owner=ada, location=_point(12.51, 41.9)
        ).insert()
        await ruin.delete()

        geo_stage = {
            "$geoNear": {
                "near": _point(12.5, 41.9),
                "distanceField": "dist",
                "spherical": True,
            }
        }
        query = Landmark.find(fetch_links=True).aggregate([geo_stage])
        pipeline = query.get_aggregation_pipeline()
        assert list(pipeline[0]) == ["$geoNear"]

        rows = await query.to_list()
        assert [row["name"] for row in rows] == ["Colosseum"]
        assert rows[0]["owner"]["handle"] == "ada"


async def test_geonear_on_polymorphic_root_and_child_filters_class_id_after_source_stage():
    async with init(Venue, Cafe, SoftMuseum):
        await Venue(name="Hall", location=_point(12.5, 41.9)).insert()
        await Cafe(name="Bean", location=_point(12.51, 41.9)).insert()
        await SoftMuseum(name="Louvre", location=_point(12.52, 41.9)).insert()
        closed = await SoftMuseum(
            name="Closed Gallery", location=_point(12.53, 41.9)
        ).insert()
        await closed.delete()

        geo_stage = {
            "$geoNear": {
                "near": _point(12.5, 41.9),
                "distanceField": "dist",
                "spherical": True,
            }
        }
        root_only_query = Venue.aggregate([geo_stage])
        root_pipeline = root_only_query.get_aggregation_pipeline()
        assert list(root_pipeline[0]) == ["$geoNear"]
        assert root_pipeline[1] == {
            "$match": Venue.find_all().get_filter_query()
        }
        assert [row["name"] for row in await root_only_query.to_list()] == [
            "Hall"
        ]

        cafe_query = Cafe.aggregate([geo_stage])
        cafe_pipeline = cafe_query.get_aggregation_pipeline()
        assert list(cafe_pipeline[0]) == ["$geoNear"]
        assert cafe_pipeline[1] == {
            "$match": Cafe.find_all().get_filter_query()
        }
        assert [row["name"] for row in await cafe_query.to_list()] == ["Bean"]

        family_query = Venue.aggregate([geo_stage], with_children=True)
        assert list(family_query.get_aggregation_pipeline()[0]) == ["$geoNear"]
        assert [row["name"] for row in await family_query.to_list()] == [
            "Hall",
            "Bean",
            "Louvre",
        ]


async def test_search_and_vector_search_leading_stages_place_scope_after_source_stage():
    async with init(Place):
        expected_match = {"$match": Place.find_all().get_filter_query()}
        search_stage = {"$search": {"text": {"query": "park", "path": "name"}}}
        limit_stage = {"$limit": 5}
        search_pipeline = Place.aggregate(
            [search_stage, limit_stage]
        ).get_aggregation_pipeline()
        assert search_pipeline == [
            search_stage,
            expected_match,
            limit_stage,
        ]

        vector_stage = {
            "$vectorSearch": {
                "index": "vec_idx",
                "path": "embedding",
                "queryVector": [0.1, 0.2],
                "numCandidates": 10,
                "limit": 5,
            }
        }
        vector_pipeline = Place.aggregate(
            [vector_stage]
        ).get_aggregation_pipeline()
        assert vector_pipeline == [
            vector_stage,
            expected_match,
        ]


async def test_metadata_only_and_documents_leading_stages_omit_model_scope_and_run_on_mongodb():
    async with init(Place, Venue, Cafe):
        await Place(
            name="Central Park", city="Rome", location=_point(12.5, 41.9)
        ).insert()
        await Cafe(name="Bean", location=_point(12.51, 41.9)).insert()

        index_query = Place.aggregate([{"$indexStats": {}}])
        assert index_query.get_aggregation_pipeline() == [{"$indexStats": {}}]
        index_rows = await index_query.to_list()
        assert {"_id_", "location_2dsphere"} <= {
            row["name"] for row in index_rows
        }

        coll_query = Cafe.aggregate([{"$collStats": {"count": {}}}])
        assert coll_query.get_aggregation_pipeline() == [
            {"$collStats": {"count": {}}}
        ]
        coll_rows = await coll_query.to_list()
        assert len(coll_rows) == 1
        assert coll_rows[0]["count"] == 1

        assert Place.aggregate(
            [{"$listSearchIndexes": {}}]
        ).get_aggregation_pipeline() == [{"$listSearchIndexes": {}}]
        assert Place.aggregate(
            [{"$searchMeta": {"text": {"query": "park", "path": "name"}}}]
        ).get_aggregation_pipeline() == [
            {"$searchMeta": {"text": {"query": "park", "path": "name"}}}
        ]
        docs_stage = {"$documents": [{"label": "literal"}]}
        docs_query = Place.aggregate([docs_stage])
        assert docs_query.get_aggregation_pipeline() == [docs_stage]


async def test_direct_aggregation_query_with_find_query_handles_source_and_metadata_stages():
    async with init(Place):
        geo_stage = {
            "$geoNear": {
                "near": _point(12.5, 41.9),
                "distanceField": "dist",
                "spherical": True,
            }
        }
        limit_stage = {"$limit": 3}
        query = AggregationQuery(
            Place,
            [geo_stage, limit_stage],
            find_query={"_deleted_at": None},
        )
        assert query.get_aggregation_pipeline() == [
            geo_stage,
            {"$match": {"_deleted_at": None}},
            limit_stage,
        ]

        index_query = AggregationQuery(
            Place,
            [{"$indexStats": {}}],
            find_query={"_deleted_at": None},
        )
        assert index_query.get_aggregation_pipeline() == [{"$indexStats": {}}]

        coll_query = AggregationQuery(
            Place,
            [{"$collStats": {"count": {}}}],
            find_query={"_deleted_at": None},
        )
        assert coll_query.get_aggregation_pipeline() == [
            {"$collStats": {"count": {}}}
        ]

        regular_query = AggregationQuery(
            Place,
            [limit_stage],
            find_query={"_deleted_at": None},
        )
        assert regular_query.get_aggregation_pipeline() == [
            {"$match": {"_deleted_at": None}},
            limit_stage,
        ]

        assert Place.aggregate([]).get_aggregation_pipeline() == [
            {"$match": Place.find_all().get_filter_query()}
        ]

        with pytest.raises(QueryError) as misplaced:
            Place.find({"$text": {"$search": "park"}}).aggregate([geo_stage])
        assert "$text" in str(misplaced.value)
        assert misplaced.value.beanie_hint


async def test_scope_stages_helper_covers_with_children_mixed_family_and_lookup():
    from beanie.queries import scope_stages

    async with init(PlainPlace, Place, Venue, Cafe, SoftMuseum, Visit):
        assert scope_stages(PlainPlace) == []
        assert scope_stages(Place) == [{"$match": {"_deleted_at": None}}]
        assert scope_stages(Place, with_deleted=True) == []
        assert scope_stages(Cafe) == [
            {"$match": {"_class_id": Cafe.beanie_family.class_id}}
        ]
        assert scope_stages(SoftMuseum) == [
            {
                "$match": {
                    "$and": [
                        {"_class_id": SoftMuseum.beanie_family.class_id},
                        {"_deleted_at": None},
                    ]
                }
            }
        ]
        assert scope_stages(SoftMuseum, with_deleted=True) == [
            {"$match": {"_class_id": SoftMuseum.beanie_family.class_id}}
        ]

        root_only = [
            {
                "$match": {
                    "_class_id": {"$in": [Venue.beanie_family.class_id, None]}
                }
            }
        ]
        assert scope_stages(Venue) == root_only
        assert scope_stages(Venue, with_children=False) == root_only

        mixed_family = scope_stages(Venue, with_children=True)
        assert len(mixed_family) == 1
        assert "$or" in mixed_family[0]["$match"]
        branches = mixed_family[0]["$match"]["$or"]
        assert {
            "_class_id": {"$in": [Venue.beanie_family.class_id, None]}
        } in branches
        assert {"_class_id": Cafe.beanie_family.class_id} in branches
        assert {
            "_class_id": SoftMuseum.beanie_family.class_id,
            "_deleted_at": None,
        } in branches

        all_family = scope_stages(Venue, with_children=True, with_deleted=True)
        assert len(all_family) == 1
        class_in = all_family[0]["$match"]["_class_id"]["$in"]
        assert set(class_in) == {
            Venue.beanie_family.class_id,
            Cafe.beanie_family.class_id,
            SoftMuseum.beanie_family.class_id,
            None,
        }

        await Venue(name="Hall", location=_point(2.1, 48.8)).insert()
        await Cafe(name="Bean", location=_point(2.2, 48.8)).insert()
        await SoftMuseum(name="Louvre", location=_point(2.3, 48.8)).insert()
        closed = await SoftMuseum(
            name="Closed Gallery", location=_point(2.4, 48.8)
        ).insert()
        await closed.delete()
        await Visit(visitor="Ada", venue_name="Louvre").insert()
        await Visit(visitor="Grace", venue_name="Closed Gallery").insert()
        await Visit(visitor="Lin", venue_name="Bean").insert()
        await Visit(visitor="Noel", venue_name="Hall").insert()

        joined_museum = await Visit.aggregate(
            [
                {
                    "$lookup": {
                        "from": Venue.beanie_model.collection_name,
                        "localField": "venue_name",
                        "foreignField": "name",
                        "pipeline": scope_stages(SoftMuseum),
                        "as": "matched",
                    }
                },
                {"$sort": {"visitor": 1}},
            ]
        ).to_list()
        by_visitor = {
            row["visitor"]: [item["name"] for item in row["matched"]]
            for row in joined_museum
        }
        assert by_visitor == {
            "Ada": ["Louvre"],
            "Grace": [],
            "Lin": [],
            "Noel": [],
        }

        joined_family = await Visit.aggregate(
            [
                {
                    "$lookup": {
                        "from": Venue.beanie_model.collection_name,
                        "localField": "venue_name",
                        "foreignField": "name",
                        "pipeline": scope_stages(Venue, with_children=True),
                        "as": "matched",
                    }
                },
                {"$sort": {"visitor": 1}},
            ]
        ).to_list()
        family_by_visitor = {
            row["visitor"]: [item["name"] for item in row["matched"]]
            for row in joined_family
        }
        assert family_by_visitor == {
            "Ada": ["Louvre"],
            "Grace": [],
            "Lin": ["Bean"],
            "Noel": ["Hall"],
        }
