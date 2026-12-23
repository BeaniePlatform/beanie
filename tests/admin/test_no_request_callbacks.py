"""Feature tests confirming ModelAdmin request callbacks are not invoked and role rights govern access."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from bson import DBRef
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.exceptions import ModelAdminError
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.access._journal import journal_collection
from beanie.platform.admin import ModelAdmin
from tests.support.admin import EMBEDDED_TOKEN, OWNER, SessionClient
from tests.support.database import init_on

pytestmark = pytest.mark.feature

SECRET = "SECRET-name-of-the-closed-row"


class ClosedItem(Document):
    label: str

    class Settings:
        name = "closed"


class OpenItem(Document):
    label: str

    class Settings:
        name = "open_ones"


class PointItem(Document):
    ref: Any = None

    class Settings:
        name = "points"


class LegacyCallbackAdmin(ModelAdmin):
    """ModelAdmin carrying legacy callback names, which are not options."""

    def get_queryset(self, request: Any) -> dict[str, str]:
        return {"label": "never"}

    def has_view_permission(self, request: Any) -> bool:
        return False

    def has_add_permission(self, request: Any) -> bool:
        return False

    def has_change_permission(self, request: Any) -> bool:
        return False

    def has_delete_permission(self, request: Any) -> bool:
        return False


async def test_the_old_request_callbacks_of_a_model_stop_the_start(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, OpenItem)
    with pytest.raises(ModelAdminError, match="get_queryset") as refused:
        await make_embedded_client(
            models=[OpenItem], registry={OpenItem: LegacyCallbackAdmin}
        )
    assert refused.value.beanie_hint


async def test_a_change_in_the_panel_is_journaled_under_the_person(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, OpenItem)
    await scratch_db["open_ones"].insert_one({"label": "first"})
    client = await make_embedded_client(models=[OpenItem])
    saved = await client.post(
        "/c/open_ones/new/save",
        data={"mode": "json", "document": '{"label": "added"}'},
        headers=EMBEDDED_TOKEN,
    )
    assert saved.status_code == 303
    entry = await scratch_db[journal_collection("_beanie_admin")].find_one(
        {"security": False}
    )
    assert entry is not None
    assert entry["user"] == OWNER
    assert entry["via"] == "panel"


@pytest.fixture
async def client(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> SessionClient:
    await init_on(scratch_db, ClosedItem, OpenItem)
    await scratch_db["closed"].insert_one({"label": SECRET})
    await scratch_db["open_ones"].insert_one({"label": "fine"})
    return await make_embedded_client(
        models=[ClosedItem, OpenItem],
        person=Principal(
            name="ann",
            user_id="ann",
            roles=(
                AccessRole(
                    name="without-closed",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("closed"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
        ),
    )


async def test_the_role_decides_what_the_person_may_open(
    client: SessionClient,
) -> None:
    shown = await client.get("/")
    assert 'href="/c/open_ones"' in shown.text
    assert 'href="/c/closed"' not in shown.text
    refused = await client.get("/c/closed")
    assert refused.status_code == 404
    assert SECRET not in refused.text
    assert (await client.get("/c/open_ones")).status_code == 200


async def point_at_a_closed_document(db: AsyncDatabase[Any]) -> None:
    target = (await db["closed"].insert_one({"name": SECRET})).inserted_id
    await db["points"].insert_one({"ref": DBRef("closed", target)})


async def test_the_table_names_what_a_reference_points_to(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, ClosedItem, PointItem, skip_indexes=True)
    await point_at_a_closed_document(scratch_db)
    client = await make_embedded_client(models=[ClosedItem, PointItem])
    page = await client.get("/c/points?view=table")
    assert page.status_code == 200
    assert SECRET in page.text


async def test_a_table_does_not_name_a_document_of_a_closed_collection(
    scratch_db: AsyncDatabase[Any], make_embedded_client: Callable[..., Any]
) -> None:
    await init_on(scratch_db, ClosedItem, PointItem, skip_indexes=True)
    await point_at_a_closed_document(scratch_db)
    client = await make_embedded_client(
        models=[ClosedItem, PointItem],
        person=Principal(
            name=OWNER,
            user_id=OWNER,
            roles=(
                AccessRole(
                    name="without-closed",
                    mode=Mode.READ_ONLY,
                    collections=Collections.ALL,
                    exclude=(Name("closed"),),
                    rights={Right.READ, Right.QUERY},
                ),
            ),
        ),
    )
    page = await client.get("/c/points?view=table")
    assert page.status_code == 200
    assert SECRET not in page.text
