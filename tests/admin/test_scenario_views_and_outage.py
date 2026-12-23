"""A panel with a read-only View model and a time-series model, and a panel whose database goes away and comes back."""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable
from typing import Any

import pytest
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document, View
from beanie.platform.admin import AdminConfig
from beanie.platform.admin._app import RECONNECT_AFTER_SECONDS
from beanie.settings import TimeSeriesConfig
from tests.support.admin import KEY, AdminClient, open_admin_client
from tests.support.admin_flow import (
    TOKEN,
    add_document,
)
from tests.support.database import (
    dsn_nodes,
    init_on,
    server_dsn,
)
from tests.support.servers import Relay, relay_to

pytestmark = pytest.mark.scenario

TAKEN = dt.datetime(2025, 6, 1, 12, 0, tzinfo=dt.UTC)


class Gizmo(Document):
    name: str
    price: int = 0

    class Settings:
        name = "vo_gizmos"


class GizmoView(View):
    name: str

    class Settings:
        name = "vo_gizmo_view"
        source = Gizmo
        pipeline = [{"$match": {"price": {"$gte": 10}}}]


class Memo(Document):
    text: str

    class Settings:
        name = "notes"


class Probe(Document):
    taken_at: dt.datetime
    value: float

    class Settings:
        name = "vo_probes"
        timeseries = TimeSeriesConfig(time_field="taken_at")


MODELS: tuple[type[Any], ...] = (Gizmo, GizmoView, Probe)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Any], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    await Gizmo.insert_many(
        [
            Gizmo(name="cheap", price=5),
            Gizmo(name="dear", price=50),
            Gizmo(name="dearer", price=500),
        ]
    )
    await Probe.insert_many(
        [Probe(taken_at=TAKEN, value=1.5), Probe(taken_at=TAKEN, value=2.5)]
    )
    return MODELS


async def test_adm_35_a_view_and_a_time_series_browse_query_and_export_and_the_view_refuses_writes(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    client = await make_client()

    # Browse: the view shows only what its pipeline lets through.
    page = await client.get("/c/vo_gizmo_view")
    assert page.status_code == 200
    assert "dearer" in page.text
    assert ">dear<" in page.text
    assert "cheap" not in page.text
    series = await client.get("/c/vo_probes?view=json")
    assert series.status_code == 200
    assert "1.5" in series.text
    assert "2.5" in series.text

    # Query: a filter runs on the view and on the series.
    queried = await client.get("/c/vo_gizmo_view?f=name|is|dearer")
    assert queried.status_code == 200
    assert "dearer" in queried.text
    assert ">dear<" not in queried.text
    one = await client.get("/c/vo_probes?f=value|is|2.5&view=json")
    assert one.status_code == 200
    assert "2.5" in one.text
    assert "1.5" not in one.text
    assert (await client.get("/c/vo_gizmo_view/query")).status_code == 200
    assert (await client.get("/c/vo_probes/query")).status_code == 200

    # Export: JSON of the view holds exactly the rows its pipeline lets through.
    exported = await client.get("/c/vo_gizmo_view/export?format=json")
    assert exported.status_code == 200
    names = sorted(row["name"] for row in json.loads(exported.text))
    assert names == ["dear", "dearer"]
    series_export = await client.get("/c/vo_probes/export?format=json")
    assert series_export.status_code == 200
    assert sorted(row["value"] for row in json.loads(series_export.text)) == [
        1.5,
        2.5,
    ]

    # Writes against the view are refused with a hint and change nothing.
    row = await scratch_db["vo_gizmos"].find_one({"name": "dear"})
    assert row is not None
    doc_id = row["_id"]
    refusal = (
        "GizmoView is a view, and a view is read only: a write is not "
        "allowed on it"
    )
    added = await add_document(client, "vo_gizmo_view", '{"name": "sneaky"}')
    assert added.status_code == 403
    assert refusal in added.text
    inline = await client.post(
        "/c/vo_gizmo_view/inline",
        json={
            "documents": [
                {
                    "id": str(doc_id),
                    "fields": {"name": {"was": "dear", "value": "x"}},
                }
            ]
        },
        headers=TOKEN,
    )
    assert inline.status_code == 403
    assert refusal in inline.json()["error"]
    deleted = await client.post(
        f"/c/vo_gizmo_view/d/{doc_id}/delete", headers=TOKEN
    )
    assert deleted.status_code == 403
    assert refusal in deleted.text
    assert await scratch_db["vo_gizmos"].count_documents({}) == 3
    unchanged = await scratch_db["vo_gizmos"].find_one({"_id": doc_id})
    assert unchanged is not None
    assert unchanged["name"] == "dear"


async def test_a_panel_started_with_the_database_down_answers_503_then_recovers(
    scratch_db: AsyncDatabase[Any],
) -> None:
    name = scratch_db.name
    async with relay_to(dsn_nodes(server_dsn())[0]) as relay:
        uri = relay.dsn("directConnection=true&serverSelectionTimeoutMS=300")
        config = AdminConfig(key=KEY, connect_timeout_ms=300)
        relay.up()
        through: AsyncMongoClient[Any]
        async with AsyncMongoClient(uri) as through:
            await init_on(through[name], Memo, skip_indexes=True)
            relay.down()
            async with open_admin_client(
                through[name], config=config, models=[Memo]
            ) as client:
                await outage_and_recovery(client, relay, scratch_db)


class Clock:
    """The time of the panel, moved by the test."""

    def __init__(self) -> None:
        self.seconds = time.monotonic()

    def __call__(self) -> float:
        return self.seconds


async def outage_and_recovery(
    client: AdminClient,
    relay: Relay,
    scratch_db: AsyncDatabase[Any],
) -> None:
    now = Clock()
    client.app.state.admin.clock = now
    # the database is down: pages and the probe say so
    home_down = await client.get("/")
    assert home_down.status_code == 200
    assert "cannot be reached" in home_down.text
    down = await client.get("/c/notes")
    assert down.status_code == 503
    assert "The database cannot be reached" in down.text
    assert (await client.get("/ready")).status_code == 503

    # the database is back, but the panel does not try again at once
    relay.up()
    await scratch_db["notes"].insert_one({"text": "back again"})
    home_cached = await client.get("/")
    assert "cannot be reached" in home_cached.text
    cached = await client.get("/c/notes")
    assert cached.status_code == 503
    assert "The database cannot be reached" in cached.text

    # after the time the failure is remembered the panel connects alone
    now.seconds += RECONNECT_AFTER_SECONDS + 0.1
    ready = await client.get("/ready")
    assert (ready.status_code, ready.json()) == (200, {"status": "ok"})
    home = await client.get("/")
    assert home.status_code == 200
    assert "cannot be reached" not in home.text
    notes = await client.get("/c/notes")
    assert notes.status_code == 200
    assert "back again" in notes.text
