"""Feature tests for assistant access rights on embedded panel roles."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import ADMINISTRATOR
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.admin import AdminConfig
from tests.support.admin import EMBEDDED_SECRET, AdminClient

pytest.importorskip("pydantic_ai")

pytestmark = pytest.mark.feature

CONFIG = AdminConfig(
    run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET, assistant=True
)
READ_ONLY_ROLE = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)
ASSIST_ROLE = AccessRole(
    name="reader-assistant",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.ASSISTANT},
)


async def client_for(
    make_client: Callable[..., Any], user: Principal
) -> AdminClient:
    return await make_client(CONFIG, auth=lambda request: user)


async def test_administrator_has_the_assistant(
    make_client: Callable[..., Any],
) -> None:
    client = await client_for(
        make_client, Principal(name="ada", user_id="ada", roles=(ADMINISTRATOR,))
    )
    assert (await client.get("/assistant/panel")).status_code == 200
    assert "/assistant/" in (await client.get("/")).text


async def test_a_role_without_the_right_has_no_assistant(
    make_client: Callable[..., Any],
) -> None:
    user = Principal(name="ada", user_id="ada", roles=(READ_ONLY_ROLE,))
    client = await client_for(make_client, user)
    answer = await client.get("/assistant/panel")
    assert answer.status_code == 403
    assert "Assistant is not among the rights you hold" in answer.text
    assert "assistant/panel" not in (await client.get("/")).text
    assert (await client.get("/assistant/context")).status_code == 403


async def test_a_role_that_lists_the_right_has_it(
    make_client: Callable[..., Any],
) -> None:
    user = Principal(name="ada", user_id="ada", roles=(ASSIST_ROLE,))
    client = await client_for(make_client, user)
    assert (await client.get("/assistant/panel")).status_code == 200


async def test_the_server_setting_is_still_the_ceiling(
    make_client: Callable[..., Any],
) -> None:
    user = Principal(name="ada", user_id="ada", roles=(ASSIST_ROLE,))
    off = AdminConfig(
        run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET, assistant=False
    )
    client = await make_client(off, auth=lambda request: user)
    refused = await client.get("/assistant/panel")
    assert refused.status_code == 403
    assert (
        "The assistant is off. The site that hosts this panel turns it on."
        in refused.text
    )
