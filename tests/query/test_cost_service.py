"""Feature tests for query cost assessment and refusal through DataService and QueryRunner."""

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import PolicyError, PolicySettingsError
from beanie.platform.access._policy import Policy
from beanie.platform.access._query_run import QueryRunner
from beanie.platform.access._service import DataService
from beanie.platform.explore._cost import parse_explain
from tests.support.commands import CommandLog
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Event(Document):
    kind: str = ""
    seq: int = 0

    class Settings:
        name = "events"


class Small(Document):
    code: str = ""
    seq: int = 0

    class Settings:
        name = "small"


class Big(Document):
    code: str = ""
    seq: int = 0

    class Settings:
        name = "big"


MODELS = {"events": Event, "small": Small, "big": Big}


def test_policy_scan_limits():
    policy = Policy(scan_warn_docs=10, max_scan_docs=100)
    assert (policy.scan_warn_docs, policy.max_scan_docs) == (10, 100)

    with pytest.raises(
        PolicySettingsError, match="scan_warn_docs must be at least 1"
    ) as zero_err:
        Policy(scan_warn_docs=0)
    assert zero_err.value.beanie_hint == "Give a whole number of 1 or more."

    with pytest.raises(
        PolicySettingsError,
        match="max_scan_docs cannot be below scan_warn_docs",
    ) as below_err:
        Policy(scan_warn_docs=10, max_scan_docs=5)
    assert (
        below_err.value.beanie_hint
        == "Raise max_scan_docs or lower scan_warn_docs."
    )


@pytest.fixture
async def events_db():
    async with scratch_database("cost_svc") as database:
        await init_on(database, Event)
        await database["events"].insert_many(
            [{"kind": f"k{i % 5}", "seq": i} for i in range(300)]
        )
        await database["events"].create_index("kind")
        yield database


async def test_the_service_explains_pipelines(events_db):
    service = DataService(events_db, Policy(), models=MODELS)
    explained = await service.explain("events", [{"$match": {"kind": "k1"}}])
    assert explained.documents == 300
    assert "kind_1" in explained.indexes
    plan = parse_explain(explained.plan)
    assert plan.scan == "index"
    assert plan.indexes == ("kind_1",)


async def test_explain_follows_the_policy(events_db):
    service = DataService(events_db, Policy(), models=MODELS)
    with pytest.raises(PolicyError, match="JavaScript") as js_err:
        await service.explain(
            "events", [{"$match": {"$where": "this.seq > 1"}}]
        )
    assert (
        js_err.value.beanie_hint
        == "Use query operators or $expr with $gt, $and, $regexMatch and similar instead."
    )

    with pytest.raises(PolicyError, match=r"\$out") as write_err:
        await service.explain("events", [{"$out": "archive"}])
    assert (
        write_err.value.beanie_hint
        == "Store a result with your application code; the "
        "change tool does not write the result of a pipeline."
    )


async def test_queries_report_their_cost(events_db):
    runner = QueryRunner(
        DataService(events_db, Policy(scan_warn_docs=100), models=MODELS)
    )
    scan = await runner.run(
        {"collection": "events", "pipeline": [{"$count": "total"}]}
    )
    assert scan.cost is not None
    assert scan.cost.scan == "collection"
    assert scan.cost.documents == 300
    assert scan.cost.expensive
    assert any("300" in warning for warning in scan.to_dict()["warnings"])

    indexed = await runner.run(
        {"collection": "events", "pipeline": [{"$match": {"kind": "k1"}}]}
    )
    assert indexed.cost is not None
    assert indexed.cost.scan == "index"
    assert indexed.cost.indexes == ("kind_1",)
    assert not indexed.cost.expensive


async def test_expensive_scans_can_be_refused(events_db):
    runner = QueryRunner(
        DataService(
            events_db,
            Policy(scan_warn_docs=100, max_scan_docs=200),
            models=MODELS,
        )
    )
    with pytest.raises(PolicyError, match="reads all 300") as refused:
        await runner.run(
            {"collection": "events", "pipeline": [{"$count": "total"}]}
        )
    assert "kind_1" in refused.value.beanie_hint

    result = await runner.run(
        {"collection": "events", "pipeline": [{"$match": {"kind": "k1"}}]}
    )
    assert len(result.page.documents) == 20


async def test_the_check_can_be_switched_off(events_db):
    runner = QueryRunner(
        DataService(
            events_db,
            Policy(scan_warn_docs=100, max_scan_docs=200),
            models=MODELS,
        ),
        check_cost=False,
    )
    result = await runner.run(
        {"collection": "events", "pipeline": [{"$count": "total"}]}
    )
    assert result.cost is None
    assert "cost" not in result.to_dict()


async def test_a_write_stage_is_refused_before_it_is_planned():
    log = CommandLog()
    async with scratch_database(
        "cost_write_refuse", listeners=[log]
    ) as database:
        await init_on(database, Event)
        await database["events"].insert_one({"kind": "k0", "seq": 0})
        runner = QueryRunner(
            DataService(database, Policy(mode=Mode.FULL), models=MODELS)
        )
        log.clear()
        with pytest.raises(
            PolicyError, match=r"\$out and \$merge write to the database"
        ) as refused:
            await runner.run(
                {"collection": "events", "pipeline": [{"$out": "copy"}]}
            )
        assert (
            refused.value.beanie_hint
            == "Store a result with your application code; the "
            "change tool does not write the result of a pipeline."
        )
        assert "explain" not in log.names
        assert not any(
            "$out" in stage
            for cmd in log.commands
            for stage in cmd.get("pipeline", ())
            if isinstance(stage, dict)
        )
        assert "copy" not in await database.list_collection_names()


_BIG_HINT = (
    "Filter on an indexed field first (_id_, code_1), or sample the data."
)
_BIG_FULL_SCAN = (
    r"the query reads all 200 documents of 'big', "
    r"more than the 50 this policy allows for a full scan"
)


@pytest.fixture
async def paired_collections_db():
    async with scratch_database("cost_paired") as database:
        await init_on(database, Small, Big)
        await database["small"].insert_many(
            [{"code": "c0", "seq": 0}, {"code": "c1", "seq": 1}]
        )
        await database["big"].insert_many(
            [{"code": f"c{i % 5}", "seq": i} for i in range(200)]
        )
        await database["big"].create_index("code")
        yield database


async def test_empty_pipeline_respects_max_scan_docs(paired_collections_db):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    allowed = await runner.run({"collection": "small", "pipeline": []})
    assert len(allowed.page.documents) == 2
    assert allowed.cost is not None
    assert allowed.cost.scan == "collection"
    assert allowed.cost.documents == 2
    assert not allowed.cost.expensive
    assert allowed.cost.warnings == ()

    with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
        await runner.run({"collection": "big", "pipeline": []})
    assert refused.value.beanie_hint == _BIG_HINT


async def test_lookup_to_large_unindexed_collection_is_refused(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
        await runner.run(
            {
                "collection": "small",
                "pipeline": [
                    {
                        "$lookup": {
                            "from": "big",
                            "localField": "code",
                            "foreignField": "seq",
                            "as": "matches",
                        }
                    }
                ],
            }
        )
    assert refused.value.beanie_hint == _BIG_HINT

    indexed = await runner.run(
        {
            "collection": "small",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "big",
                        "localField": "code",
                        "foreignField": "code",
                        "as": "matches",
                    }
                }
            ],
        }
    )
    assert len(indexed.page.documents) == 2
    assert indexed.cost is not None
    assert indexed.cost.scan == "collection"
    assert indexed.cost.documents == 2
    assert not indexed.cost.expensive
    assert indexed.cost.warnings == ()


async def test_pipeline_lookup_to_large_unindexed_collection_is_refused(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
        await runner.run(
            {
                "collection": "small",
                "pipeline": [
                    {
                        "$lookup": {
                            "from": "big",
                            "pipeline": [{"$match": {"seq": 1}}],
                            "as": "matches",
                        }
                    }
                ],
            }
        )
    assert refused.value.beanie_hint == _BIG_HINT

    indexed = await runner.run(
        {
            "collection": "small",
            "pipeline": [
                {
                    "$lookup": {
                        "from": "big",
                        "pipeline": [{"$match": {"code": "c1"}}],
                        "as": "matches",
                    }
                }
            ],
        }
    )
    assert len(indexed.page.documents) == 2
    assert indexed.cost is not None
    assert not indexed.cost.expensive
    assert indexed.cost.warnings == ()

    with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as let_refused:
        await runner.run(
            {
                "collection": "small",
                "pipeline": [
                    {
                        "$lookup": {
                            "from": "big",
                            "let": {"c": "$code"},
                            "pipeline": [
                                {"$match": {"$expr": {"$eq": ["$seq", "$$c"]}}}
                            ],
                            "as": "matches",
                        }
                    }
                ],
            }
        )
    assert let_refused.value.beanie_hint == _BIG_HINT


async def test_union_with_large_unindexed_collection_is_refused(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    for union_stage in (
        {"$unionWith": {"coll": "big"}},
        {"$unionWith": "big"},
    ):
        with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
            await runner.run(
                {
                    "collection": "small",
                    "pipeline": [union_stage],
                }
            )
        assert refused.value.beanie_hint == _BIG_HINT

    indexed = await runner.run(
        {
            "collection": "small",
            "pipeline": [
                {
                    "$unionWith": {
                        "coll": "big",
                        "pipeline": [{"$match": {"code": "c1"}}],
                    }
                }
            ],
        }
    )
    assert len(indexed.page.documents) > 2
    assert indexed.cost is not None
    assert not indexed.cost.expensive
    assert indexed.cost.warnings == ()


async def test_indexed_main_query_with_small_foreign_scan_is_allowed(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    unioned = await runner.run(
        {
            "collection": "big",
            "pipeline": [
                {"$match": {"code": "c1"}},
                {"$unionWith": {"coll": "small"}},
            ],
        }
    )
    assert len(unioned.page.documents) > 0
    assert unioned.cost is not None
    assert unioned.cost.scan == "index"
    assert "code_1" in unioned.cost.indexes
    assert not unioned.cost.expensive
    assert unioned.cost.warnings == ()

    joined = await runner.run(
        {
            "collection": "big",
            "pipeline": [
                {"$match": {"code": "c1"}},
                {
                    "$lookup": {
                        "from": "small",
                        "localField": "code",
                        "foreignField": "code",
                        "as": "matches",
                    }
                },
            ],
        }
    )
    assert len(joined.page.documents) > 0
    assert joined.cost is not None
    assert joined.cost.scan == "index"
    assert "code_1" in joined.cost.indexes
    assert not joined.cost.expensive
    assert joined.cost.warnings == ()

    for main_scan_pipeline in (
        [{"$match": {"seq": 1}}, {"$unionWith": {"coll": "small"}}],
        [
            {"$match": {"seq": 1}},
            {
                "$lookup": {
                    "from": "small",
                    "localField": "code",
                    "foreignField": "code",
                    "as": "matches",
                }
            },
        ],
    ):
        with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
            await runner.run(
                {"collection": "big", "pipeline": main_scan_pipeline}
            )
        assert refused.value.beanie_hint == _BIG_HINT


async def test_limit_before_blocking_stage_bounds_collection_scan(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    for cheap_pipeline in (
        [{"$limit": 5}],
        [{"$project": {"seq": 1}}, {"$limit": 5}],
        [{"$limit": 5}, {"$sort": {"seq": 1}}],
        [{"$limit": 5}, {"$group": {"_id": "$seq"}}],
    ):
        result = await runner.run(
            {"collection": "big", "pipeline": cheap_pipeline}
        )
        assert len(result.page.documents) == 5
        assert result.cost is not None
        assert result.cost.documents == 5
        assert not result.cost.expensive
        assert result.cost.warnings == ()

    for warned_pipeline, expected_rows, expected_scanned in (
        ([{"$skip": 10}, {"$limit": 5}], 5, 15),
        ([{"$limit": 50}], 20, 50),
        ([{"$skip": 40}, {"$limit": 10}], 10, 50),
    ):
        result = await runner.run(
            {"collection": "big", "pipeline": warned_pipeline}
        )
        assert len(result.page.documents) == expected_rows
        assert result.cost is not None
        assert result.cost.documents == expected_scanned
        assert result.cost.expensive
        assert result.cost.warnings

    for over_limit_pipeline in (
        [{"$limit": 51}],
        [{"$skip": 41}, {"$limit": 10}],
    ):
        with pytest.raises(
            PolicyError,
            match=(
                r"the query reads .*documents of 'big', "
                r"more than the 50 this policy allows for a full scan"
            ),
        ) as refused:
            await runner.run(
                {"collection": "big", "pipeline": over_limit_pipeline}
            )
        assert refused.value.beanie_hint == _BIG_HINT

    for blocked_pipeline in (
        [{"$sort": {"seq": 1}}, {"$limit": 5}],
        [{"$group": {"_id": "$seq"}}, {"$limit": 5}],
        [{"$match": {"seq": 999}}, {"$limit": 5}],
    ):
        with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
            await runner.run(
                {"collection": "big", "pipeline": blocked_pipeline}
            )
        assert refused.value.beanie_hint == _BIG_HINT


async def test_lookup_inside_facet_respects_max_scan_docs(
    paired_collections_db,
):
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    for unindexed_lookup in (
        {
            "$lookup": {
                "from": "big",
                "pipeline": [{"$match": {"seq": 1}}],
                "as": "matches",
            }
        },
        {
            "$lookup": {
                "from": "big",
                "localField": "code",
                "foreignField": "seq",
                "as": "matches",
            }
        },
    ):
        with pytest.raises(PolicyError, match=_BIG_FULL_SCAN) as refused:
            await runner.run(
                {
                    "collection": "small",
                    "pipeline": [{"$facet": {"branch": [unindexed_lookup]}}],
                }
            )
        assert refused.value.beanie_hint == _BIG_HINT

    for indexed_lookup in (
        {
            "$lookup": {
                "from": "big",
                "pipeline": [{"$match": {"code": "c1"}}],
                "as": "matches",
            }
        },
        {
            "$lookup": {
                "from": "big",
                "localField": "code",
                "foreignField": "code",
                "as": "matches",
            }
        },
    ):
        result = await runner.run(
            {
                "collection": "small",
                "pipeline": [{"$facet": {"branch": [indexed_lookup]}}],
            }
        )
        assert len(result.page.documents) == 1
        assert result.cost is not None
        assert not result.cost.expensive
        assert result.cost.warnings == ()


def _graph_lookup(field: str) -> dict[str, object]:
    return {
        "collection": "small",
        "pipeline": [
            {"$limit": 1},
            {
                "$graphLookup": {
                    "from": "big",
                    "startWith": "$seq",
                    "connectFromField": "seq",
                    "connectToField": field,
                    "as": "found",
                    "maxDepth": 0,
                }
            },
        ],
    }


async def test_graph_lookup_to_large_unindexed_field_is_refused(
    paired_collections_db,
):
    """SEC-AUDIT S3-027: $graphLookup is planned like $lookup and
    $unionWith, so max_scan_docs holds for it."""
    runner = QueryRunner(
        DataService(
            paired_collections_db,
            Policy(scan_warn_docs=10, max_scan_docs=50),
            models=MODELS,
        )
    )
    with pytest.raises(PolicyError, match=_BIG_FULL_SCAN):
        await runner.run(_graph_lookup("seq"))

    indexed = await runner.run(_graph_lookup("code"))
    assert len(indexed.page.documents) == 1
