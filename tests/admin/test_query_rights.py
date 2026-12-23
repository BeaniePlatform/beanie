"""Feature tests verifying that the query page and field profile obey role collection rights."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.platform.access import AccessRole, Collections, Principal
from tests.support.admin import EMBEDDED_TOKEN, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

SECRET = "SECRET-closed-row"


class ClosedEntry(Document):
    label: str
    amount: int = 0

    class Settings:
        name = "q_closed"


class OpenEntry(Document):
    label: str

    class Settings:
        name = "q_open"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, ClosedEntry, OpenEntry)
    await scratch_db["q_closed"].insert_many(
        [{"label": SECRET, "amount": 5}, {"label": SECRET, "amount": 7}]
    )
    await scratch_db["q_open"].insert_one({"label": "fine"})
    return await make_embedded_client(
        models=[ClosedEntry, OpenEntry],
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="without-closed",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("q_closed"),),
                    rights={Right.READ, Right.QUERY, Right.EXPORT},
                ),
            ),
        ),
    )


def query_text(collection: str, pipeline: list[dict[str, Any]]) -> str:
    return json.dumps({"collection": collection, "pipeline": pipeline})


async def test_the_home_query_page_cannot_read_a_closed_collection(
    client: SessionClient,
) -> None:
    page = await client.get("/query", params={"q": query_text("q_closed", [])})
    assert page.status_code == 400
    assert SECRET not in page.text
    assert "notice-danger" in page.text


async def test_a_lookup_cannot_reach_a_closed_collection(
    client: SessionClient,
) -> None:
    pipeline = [{"$lookup": {"from": "q_closed", "pipeline": [], "as": "x"}}]
    for path in ("/query", "/c/q_open/query"):
        page = await client.get(
            path, params={"q": query_text("q_open", pipeline)}
        )
        assert page.status_code == 400, path
        assert SECRET not in page.text, path
        assert "notice-danger" in page.text, path


async def test_a_union_cannot_reach_a_closed_collection(
    client: SessionClient,
) -> None:
    pipeline = [{"$unionWith": {"coll": "q_closed", "pipeline": []}}]
    page = await client.get(
        "/query", params={"q": query_text("q_open", pipeline)}
    )
    assert page.status_code == 400
    assert SECRET not in page.text
    assert "notice-danger" in page.text


async def test_the_plan_of_a_closed_collection_is_refused_too(
    client: SessionClient,
) -> None:
    page = await client.get(
        "/query", params={"q": query_text("q_closed", []), "mode": "plan"}
    )
    assert page.status_code == 400
    assert SECRET not in page.text
    assert "q_closed" in page.text
    assert "notice-danger" in page.text


async def test_the_profile_of_a_closed_collection_shows_no_values(
    client: SessionClient,
) -> None:
    page = await client.get(
        "/query",
        params={"q": query_text("q_closed", []), "profile": "label"},
    )
    assert page.status_code == 400
    assert SECRET not in page.text
    assert "notice-danger" in page.text
    assert ">Values of label<" not in page.text


async def test_a_query_on_an_open_collection_still_runs(
    client: SessionClient,
) -> None:
    page = await client.get("/query", params={"q": query_text("q_open", [])})
    assert page.status_code == 200
    assert "fine" in page.text


def _two_role_person(extra_rights: frozenset[Right]) -> Principal:
    return Principal(
        name="ann",
        user_id="ann",
        roles=(
            AccessRole(
                name="open_reader",
                mode=Mode.READ_ONLY,
                collections=Collections.SELECTED,
                select=(Name("q_open"),),
                rights=frozenset({Right.READ, Right.QUERY}),
            ),
            AccessRole(
                name="all_other",
                mode=Mode.READ_ONLY,
                collections=Collections.ALL,
                rights=extra_rights,
            ),
        ),
    )


def _assert_admin_closed_refusal(
    page_text: str, extra_rights: frozenset[Right], *, context: str
) -> None:
    lowered = page_text.lower()
    assert SECRET not in page_text, context
    assert "notice-danger" in page_text, context
    assert "q_closed" in page_text, context
    assert "not a name" not in lowered, context
    assert "internal error" not in lowered, context
    if extra_rights:
        assert "view" in lowered or "no collection" in lowered, context
    else:
        assert "no collection" in lowered or "not available" in lowered, (
            context
        )


@pytest.mark.parametrize(
    "extra_rights",
    [frozenset(), frozenset({Right.HISTORY})],
)
@pytest.mark.parametrize(
    "pipeline",
    [
        [{"$unionWith": {"$symbol": "q_closed"}}],
        [{"$unionWith": {"coll": {"$symbol": "q_closed"}}}],
        [
            {
                "$lookup": {
                    "from": {"$symbol": "q_closed"},
                    "pipeline": [],
                    "as": "x",
                }
            }
        ],
    ],
)
async def test_admin_query_page_refuses_ejson_symbol_joins_without_view(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    extra_rights: frozenset[Right],
    pipeline: list[dict[str, Any]],
) -> None:
    await init_on(scratch_db, ClosedEntry, OpenEntry)
    await scratch_db["q_closed"].insert_one({"label": SECRET, "amount": 5})
    await scratch_db["q_open"].insert_one({"label": "fine"})
    panel = await make_embedded_client(
        models=[ClosedEntry, OpenEntry],
        person=_two_role_person(extra_rights),
    )
    for path in ("/query", "/c/q_open/query"):
        page = await panel.get(
            path, params={"q": query_text("q_open", pipeline)}
        )
        assert page.status_code == 400, path
        _assert_admin_closed_refusal(page.text, extra_rights, context=path)
    planned = await panel.get(
        "/query",
        params={"q": query_text("q_open", pipeline), "mode": "plan"},
    )
    assert planned.status_code == 400
    _assert_admin_closed_refusal(planned.text, extra_rights, context="plan")


@pytest.mark.parametrize(
    "extra_rights",
    [frozenset(), frozenset({Right.HISTORY})],
)
async def test_admin_query_save_refuses_ejson_symbol_unionwith(
    scratch_db: AsyncDatabase[Any],
    make_embedded_client: Callable[..., Any],
    extra_rights: frozenset[Right],
) -> None:
    await init_on(scratch_db, ClosedEntry, OpenEntry)
    await scratch_db["q_closed"].insert_one({"label": SECRET, "amount": 5})
    await scratch_db["q_open"].insert_one({"label": "fine"})
    panel = await make_embedded_client(
        models=[ClosedEntry, OpenEntry],
        person=_two_role_person(extra_rights),
    )
    payload = query_text("q_open", [{"$unionWith": {"$symbol": "q_closed"}}])
    for path in ("/query/save", "/c/q_open/query/save"):
        saved = await panel.post(
            path,
            data={"q": payload, "name": "smuggled"},
            headers=EMBEDDED_TOKEN,
        )
        assert saved.status_code == 400, path
        _assert_admin_closed_refusal(saved.text, extra_rights, context=path)
    listed = await panel.get("/c/q_open/query")
    assert listed.status_code == 200
    assert "smuggled" not in listed.text
