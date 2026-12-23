"""`AggregationQuery.explain(verbosity=...)`: symmetric with `FindMany.explain`,
explaining the full aggregation pipeline (including find_query, sort, skip,
limit, projection, driver options, session, and remembered database)."""

from typing import Any

import pytest
from pydantic import BaseModel
from pymongo import monitoring

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Sale(Document):
    region: str
    amount: int


class RegionTotalProjection(BaseModel):
    total: int


class ExplainListener(monitoring.CommandListener):
    def __init__(self) -> None:
        self.database: str | None = None
        self.explained: list[dict] = []
        self.session_ids: list[bytes] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name == "explain":
            self.explained.append(dict(event.command))
            if "lsid" in event.command:
                self.session_ids.append(bytes(event.command["lsid"]["id"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_aggregate_explain_verbosities_and_invalid_verbosity():
    listener = ExplainListener()
    async with scratch_database("agg_verb", listeners=(listener,)) as raw_db:
        await init_on(raw_db, Sale)
        await Sale.insert_many(
            [
                Sale(region="eu", amount=10),
                Sale(region="eu", amount=25),
                Sale(region="us", amount=5),
            ]
        )
        listener.database = raw_db.name
        listener.explained.clear()

        query = Sale.aggregate(
            [
                {"$match": {"region": "eu"}},
                {"$group": {"_id": "$region", "total": {"$sum": "$amount"}}},
            ]
        )

        planner = await query.explain()
        assert planner["ok"] == 1.0
        assert "stages" in planner or "queryPlanner" in planner
        assert listener.explained[-1]["verbosity"] == "queryPlanner"

        stats = await query.explain(verbosity="executionStats")
        assert stats["ok"] == 1.0
        assert listener.explained[-1]["verbosity"] == "executionStats"
        has_execution_stats = "executionStats" in stats or any(
            "executionStats" in stage.get("$cursor", {})
            for stage in stats.get("stages", [])
        )
        assert has_execution_stats

        all_plans = await query.explain(verbosity="allPlansExecution")
        assert all_plans["ok"] == 1.0
        assert listener.explained[-1]["verbosity"] == "allPlansExecution"

        bad_verbosity: Any = "notAVerbosity"
        with pytest.raises(QueryError) as bad:
            await query.explain(verbosity=bad_verbosity)
        assert "notAVerbosity" in str(bad.value)
        assert "queryPlanner" in bad.value.beanie_hint
        assert "executionStats" in bad.value.beanie_hint


async def test_aggregate_explain_includes_find_query_cut_projection_options_and_session():
    listener = ExplainListener()
    async with scratch_database("agg_exp", listeners=(listener,)) as raw_db:
        await init_on(raw_db, Sale)
        await Sale.insert_many(
            [Sale(region="eu", amount=10), Sale(region="eu", amount=20)]
        )
        listener.database = raw_db.name
        listener.explained.clear()
        listener.session_ids.clear()

        async with raw_db.client.start_session() as session:
            expected_session_id = bytes(session.session_id["id"])
            query = (
                Sale.find(Sale.region == "eu")
                .aggregate(
                    [
                        {
                            "$group": {
                                "_id": "$region",
                                "total": {"$sum": "$amount"},
                            }
                        }
                    ],
                    projection_model=RegionTotalProjection,
                    allow_disk_use=True,
                    comment="agg-explain-probe",
                    max_time_ms=5000,
                    batch_size=10,
                )
                .sort("-total")
                .skip(1)
                .limit(5)
                .set_session(session)
            )

            plan = await query.explain(verbosity="queryPlanner")
            assert plan["ok"] == 1.0
            assert len(listener.explained) == 1
            cmd = listener.explained[0]
            assert cmd["verbosity"] == "queryPlanner"
            explained_agg = cmd["explain"]
            assert (
                explained_agg["aggregate"] == Sale.beanie_model.collection_name
            )
            assert (
                explained_agg["pipeline"] == query.get_aggregation_pipeline()
            )
            assert {"$skip": 1} in explained_agg["pipeline"]
            assert {"$limit": 5} in explained_agg["pipeline"]
            assert explained_agg["allowDiskUse"] is True
            assert explained_agg["comment"] == "agg-explain-probe"
            assert explained_agg["maxTimeMS"] == 5000
            assert explained_agg["cursor"] == {"batchSize": 10}
            assert listener.session_ids == [expected_session_id]


async def test_aggregate_explain_wraps_unknown_pymongo_kwargs_in_query_error():
    async with init(Sale):
        query = Sale.aggregate(
            [{"$match": {"region": "eu"}}],
            unknown_driver_option=123,
        )
        with pytest.raises(QueryError) as caught:
            await query.explain()
        assert "unknown_driver_option" in str(caught.value)
        assert "explain()" in str(caught.value)
        assert "unknown_driver_option" in caught.value.beanie_hint
        assert "remove it" in caught.value.beanie_hint
        assert caught.value.__cause__ is not None


async def test_aggregate_explain_uses_remembered_database():
    async with scratch_database("agg_db_main") as main_db:
        client = main_db.client
        eu_db = client[unique_database_name("agg_db_eu")]
        try:
            await init_on(main_db, Sale, databases={"eu": eu_db})
            with Sale.beanie_model.database("eu"):
                await Sale(region="eu", amount=42).insert()
                query = Sale.aggregate([{"$match": {"region": "eu"}}])

            # Awaited outside the block: must explain against eu_db
            plan = await query.explain(verbosity="executionStats")
            assert plan["ok"] == 1.0
            namespace = plan.get("queryPlanner", {}).get(
                "namespace"
            ) or plan.get("stages", [{}])[0].get("$cursor", {}).get(
                "queryPlanner", {}
            ).get("namespace")
            assert namespace is not None
            assert namespace.startswith(f"{eu_db.name}.")
        finally:
            await client.drop_database(eu_db.name)
