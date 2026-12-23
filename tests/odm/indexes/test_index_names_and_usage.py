"""`Model.index_names()` and `Model.index_usage()`: index metadata through the
ODM without injecting scope `$match`, respecting `with db:`, sessions, and
forwarded driver options."""

import pytest
from pymongo import IndexModel, monitoring

from beanie import Document
from beanie.exceptions import QueryError
from tests.support.database import (
    init,
    init_on,
    scratch_database,
    unique_database_name,
)

pytestmark = pytest.mark.feature


class Order(Document):
    customer: str
    status: str

    class Settings:
        use_soft_delete = True
        indexes = [
            IndexModel([("customer", 1)], name="customer_idx"),
            IndexModel([("status", 1)], name="status_idx"),
        ]


class Vehicle(Document):
    plate: str

    class Settings:
        is_root = True
        indexes = [IndexModel([("plate", 1)], name="plate_idx")]


class Truck(Vehicle):
    axles: int = 2


class IndexCommandListener(monitoring.CommandListener):
    def __init__(self) -> None:
        self.database: str | None = None
        self.list_indexes_cmds: list[dict] = []
        self.aggregate_cmds: list[dict] = []
        self.session_ids: list[bytes] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.database:
            return
        if event.command_name == "listIndexes":
            self.list_indexes_cmds.append(dict(event.command))
            if "lsid" in event.command:
                self.session_ids.append(bytes(event.command["lsid"]["id"]))
        elif event.command_name == "aggregate":
            self.aggregate_cmds.append(dict(event.command))
            if "lsid" in event.command:
                self.session_ids.append(bytes(event.command["lsid"]["id"]))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


async def test_index_names_returns_declared_and_id_indexes():
    async with init(Order, Vehicle, Truck):
        names = await Order.index_names()
        assert isinstance(names, list)
        assert len(names) == 3
        assert set(names) == {"_id_", "customer_idx", "status_idx"}

        truck_names = await Truck.index_names()
        assert isinstance(truck_names, list)
        assert len(truck_names) == 2
        assert set(truck_names) == {"_id_", "plate_idx"}


async def test_index_names_forwards_session_driver_options_and_wraps_unknown_option():
    listener = IndexCommandListener()
    async with scratch_database("idx_names", listeners=(listener,)) as raw_db:
        await init_on(raw_db, Order)
        listener.database = raw_db.name
        listener.list_indexes_cmds.clear()
        listener.session_ids.clear()

        async with raw_db.client.start_session() as session:
            expected_session_id = bytes(session.session_id["id"])
            names = await Order.index_names(
                session=session, comment="idx-names-probe"
            )
            assert len(names) == 3
            assert set(names) == {"_id_", "customer_idx", "status_idx"}
            assert len(listener.list_indexes_cmds) == 1
            assert (
                listener.list_indexes_cmds[0]["comment"] == "idx-names-probe"
            )
            assert listener.session_ids == [expected_session_id]

        with pytest.raises(QueryError) as caught:
            await Order.index_names(unknown_driver_option=123)
        assert "unknown_driver_option" in str(caught.value)
        assert "index_names()" in str(caught.value)
        assert "unknown_driver_option" in caught.value.beanie_hint
        assert "remove it" in caught.value.beanie_hint
        assert caught.value.__cause__ is not None


async def test_index_names_respects_active_database_context():
    async with scratch_database("idx_names_main") as main_db:
        client = main_db.client
        archive_db = client[unique_database_name("idx_names_archive")]
        try:
            await init_on(main_db, Order, databases={"archive": archive_db})
            coll_name = Order.beanie_model.collection_name
            assert coll_name is not None
            await archive_db[coll_name].create_index(
                [("customer", 1), ("status", 1)], name="archive_only_idx"
            )

            default_names = await Order.index_names()
            assert "archive_only_idx" not in default_names
            assert "customer_idx" in default_names

            with Order.beanie_model.database("archive"):
                archive_names = await Order.index_names()
            assert "archive_only_idx" in archive_names
        finally:
            await client.drop_database(archive_db.name)


async def test_index_usage_runs_index_stats_without_scope_match_on_soft_delete_and_polymorphic_models():
    async with init(Order, Vehicle, Truck):
        await Order(customer="alice", status="open").insert()
        found = await Order.find(Order.customer == "alice").to_list()
        assert len(found) == 1

        stats = await Order.index_usage()
        assert isinstance(stats, list)
        by_name = {entry["name"]: entry for entry in stats}
        assert set(by_name) == {"_id_", "customer_idx", "status_idx"}
        assert by_name["customer_idx"]["accesses"]["ops"] >= 1
        assert "since" in by_name["customer_idx"]["accesses"]
        assert "key" in by_name["customer_idx"]

        await Truck(plate="TRK-1", axles=4).insert()
        truck_stats = await Truck.index_usage()
        assert {"_id_", "plate_idx"} <= {
            entry["name"] for entry in truck_stats
        }


async def test_index_usage_forwards_session_max_time_ms_and_wraps_unknown_option():
    listener = IndexCommandListener()
    async with scratch_database("idx_usage", listeners=(listener,)) as raw_db:
        await init_on(raw_db, Order)
        listener.database = raw_db.name
        listener.aggregate_cmds.clear()
        listener.session_ids.clear()

        async with raw_db.client.start_session() as session:
            expected_session_id = bytes(session.session_id["id"])
            stats = await Order.index_usage(
                session=session,
                max_time_ms=4000,
                comment="idx-usage-probe",
            )
            assert {"_id_", "customer_idx", "status_idx"} == {
                entry["name"] for entry in stats
            }
            assert len(listener.aggregate_cmds) == 1
            cmd = listener.aggregate_cmds[0]
            assert cmd["pipeline"] == [{"$indexStats": {}}]
            assert cmd["maxTimeMS"] == 4000
            assert cmd["comment"] == "idx-usage-probe"
            assert listener.session_ids == [expected_session_id]

        with pytest.raises(QueryError) as caught:
            await Order.index_usage(unknown_driver_option=123)
        assert "unknown_driver_option" in str(caught.value)
        assert "index_usage()" in str(caught.value)
        assert "unknown_driver_option" in caught.value.beanie_hint
        assert "remove it" in caught.value.beanie_hint
        assert caught.value.__cause__ is not None


async def test_index_usage_respects_active_database_context():
    async with scratch_database("idx_usage_main") as main_db:
        client = main_db.client
        archive_db = client[unique_database_name("idx_usage_archive")]
        try:
            await init_on(main_db, Order, databases={"archive": archive_db})
            coll_name = Order.beanie_model.collection_name
            assert coll_name is not None
            await archive_db[coll_name].create_index(
                [("customer", 1), ("status", 1)], name="archive_only_idx"
            )

            default_stats = await Order.index_usage()
            assert "archive_only_idx" not in {
                entry["name"] for entry in default_stats
            }

            with Order.beanie_model.database("archive"):
                archive_stats = await Order.index_usage()
            assert "archive_only_idx" in {
                entry["name"] for entry in archive_stats
            }
        finally:
            await client.drop_database(archive_db.name)
