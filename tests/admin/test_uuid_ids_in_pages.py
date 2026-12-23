"""A UUID `_id` read through a client without a `uuidRepresentation` is shown as its text and works in every link."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import Field
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.platform.admin import ActionContext, ModelAdmin
from beanie.platform.admin._security import csrf_token
from tests.support.admin import EMBEDDED_TOKEN, KEY
from tests.support.admin_flow import edit_inline
from tests.support.database import init_on

pytestmark = pytest.mark.feature

TOKEN = {"X-CSRF-Token": csrf_token(KEY)}


class Ticket(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str

    class Settings:
        name = "uuid_tickets"
        use_state_management = True


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, Ticket, skip_indexes=True)
    return (Ticket,)


async def test_the_list_shows_the_uuid_text_and_its_links_open(
    make_client: Callable[..., Any],
) -> None:
    ticket = Ticket(title="first")
    await ticket.insert()
    client = await make_client()
    for view in ("", "?view=table"):
        page = await client.get(f"/c/uuid_tickets{view}")
        assert page.status_code == 200, page.text[:300]
        assert "16 bytes" not in page.text
        assert str(ticket.id) in page.text
        assert "b%27" not in page.text
    opened = await client.get(f"/c/uuid_tickets/d/{ticket.id}")
    assert opened.status_code == 200, opened.text[:300]
    assert str(ticket.id) in opened.text
    assert "b%27" not in opened.text


async def test_every_link_of_a_uuid_row_opens(
    make_client: Callable[..., Any],
) -> None:
    ticket = Ticket(title="first")
    await ticket.insert()
    client = await make_client()
    page = await client.get("/c/uuid_tickets")
    links = {
        link
        for link in re.findall(r'href="(/c/uuid_tickets/[^"]*)"', page.text)
        if "/d/" in link or "copy=" in link
    }
    assert f"/c/uuid_tickets/d/{ticket.id}" in links
    assert f"/c/uuid_tickets/d/{ticket.id}/delete" in links
    assert f"/c/uuid_tickets/new?copy={ticket.id}" in links
    for link in sorted(links):
        opened = await client.get(link.replace("&amp;", "&"))
        assert opened.status_code == 200, (link, opened.text[:300])


async def test_a_copy_and_an_inline_edit_of_a_uuid_document_open(
    make_client: Callable[..., Any],
) -> None:
    ticket = Ticket(title="first")
    await ticket.insert()
    client = await make_client()
    copy = await client.get(f"/c/uuid_tickets/new?copy={ticket.id}")
    assert copy.status_code == 200
    assert "&#34;title&#34;: &#34;first&#34;" in copy.text
    assert "&#34;_id&#34;" not in copy.text
    result = await edit_inline(
        client, "uuid_tickets", ticket.id, {"title": "second"}
    )
    assert result["status"] == "saved", result


async def test_a_uuid_document_is_deleted_by_its_text(
    make_client: Callable[..., Any], scratch_db: AsyncDatabase[Any]
) -> None:
    ticket = Ticket(title="gone")
    await ticket.insert()
    client = await make_client()
    page = await client.post(
        f"/c/uuid_tickets/d/{ticket.id}/delete", data={}, headers=TOKEN
    )
    assert page.status_code in (200, 303), page.text[:300]
    assert await scratch_db["uuid_tickets"].count_documents({}) == 0


async def test_a_bulk_action_gets_the_uuid_ids_it_was_asked_for(
    make_embedded_client: Callable[..., Any],
) -> None:
    ticket = Ticket(title="picked")
    await ticket.insert()
    found: list[int] = []

    async def note(context: ActionContext) -> None:
        found.append(
            await context.model.find({"_id": {"$in": context.ids}}).count()
        )

    class TicketAdmin(ModelAdmin):
        actions = [note]

    client = await make_embedded_client(
        models=[Ticket], registry={Ticket: TicketAdmin}
    )
    page = await client.post(
        "/c/uuid_tickets/action",
        data={"action": "note", "id": [str(ticket.id)]},
        headers=EMBEDDED_TOKEN,
    )
    assert page.status_code == 200, page.text[:300]
    assert f'name="id" value="{ticket.id}"' in page.text
    done = await client.post(
        "/c/uuid_tickets/action/run",
        data={"action": "note", "id": [str(ticket.id)]},
        headers=EMBEDDED_TOKEN,
    )
    assert done.status_code == 200, done.text[:300]
    assert found == [1]
