"""Writing roles via `AccessRole` and `Preset`, custom full-set refusal, and
Sensitive-field grant warnings (`role_grant_warnings`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right, every_right
from beanie._rights_patterns import Name
from beanie.exceptions import AccessError
from beanie.fields import Sensitive
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._presets import preset
from beanie.platform.access._sensitive_warning import (
    WARNING_TEXT,
    role_grant_warnings,
)
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class CardPart(BaseModel):
    number: Sensitive[str]
    kind: str


class Customer(Document):
    name: str
    email: Sensitive[str]
    card: CardPart

    class Settings:
        name = "customers"


class PlainItem(Document):
    name: str

    class Settings:
        name = "plain"


@pytest.fixture
async def accounts_db() -> AsyncIterator[tuple[Accounts, AsyncDatabase[Any]]]:
    async with scratch_database("acc_role_w") as db:
        found = Accounts(db)
        await found._start()
        yield found, db


async def test_create_role_stores_and_reads_back_preset_and_custom_roles(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> None:
    accounts, _ = accounts_db
    viewer = preset("viewer").role("desk")
    saved = await accounts.create_role(viewer)
    assert saved == viewer
    assert await accounts.get_role("desk") == viewer

    custom = AccessRole(
        name="desk_edit",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={
            Right.READ,
            Right.QUERY,
            Right.EXPORT,
            Right.HISTORY,
            Right.CREATE,
            Right.EDIT,
            Right.ASSISTANT,
        },
    )
    made = await accounts.create_role(custom)
    assert made == custom
    assert await accounts.get_role("desk_edit") == custom


async def test_custom_role_with_full_set_is_refused(
    accounts_db: tuple[Accounts, AsyncDatabase[Any]],
) -> None:
    accounts, _ = accounts_db
    boss = AccessRole(
        name="boss",
        mode=Mode.FULL,
        collections=Collections.ALL,
        rights=every_right(),
        notebook_login="analysts",
    )
    with pytest.raises(AccessError) as caught:
        await accounts.create_role(boss)
    assert caught.value.beanie_hint


def test_role_grant_warnings_flags_sensitive_collections_when_readable() -> (
    None
):
    all_role = AccessRole(
        name="all",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        rights={Right.READ},
    )
    warnings = role_grant_warnings([Customer, PlainItem], all_role)
    assert warnings == [
        WARNING_TEXT.format(
            collection="customers", fields="card.number, email"
        )
    ]

    ns_role = AccessRole(
        name="ns",
        mode=Mode.READ_ONLY,
        collections=Collections.NON_SENSITIVE,
        rights={Right.READ},
    )
    assert role_grant_warnings([Customer, PlainItem], ns_role) == []

    plain_only = AccessRole(
        name="plain_only",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("plain"),),
        rights={Right.READ},
    )
    assert role_grant_warnings([Customer, PlainItem], plain_only) == []

    excluded = AccessRole(
        name="no_cust",
        mode=Mode.READ_ONLY,
        collections=Collections.ALL,
        exclude=(Name("customers"),),
        rights={Right.READ},
    )
    assert role_grant_warnings([Customer, PlainItem], excluded) == []
