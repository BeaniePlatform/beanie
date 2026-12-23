"""Enforcement of listed rights, exclusions, and permanent-delete rules through
`Policy`, `DataService`, and `Toolbox`."""

from __future__ import annotations

import pytest

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.exceptions import PolicyError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._policy import Policy
from beanie.platform.access._role import effective
from beanie.platform.access._service import DataService
from beanie.platform.mcp._toolbox import Toolbox
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class Order(Document):
    item: str = ""

    class Settings:
        name = "orders"


def test_a_role_holds_export_and_history_only_when_it_lists_them() -> None:
    plain = AccessRole(
        name="plain",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY},
    )
    policy = Policy(mode=Mode.READ_ONLY, person=effective([plain]))
    held = policy.rights_of("orders")
    assert Right.READ in held
    assert Right.EXPORT not in held
    assert Right.HISTORY not in held

    with_export = AccessRole(
        name="exporter",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        rights={Right.READ, Right.QUERY, Right.EXPORT},
    )
    listed = Policy(mode=Mode.READ_ONLY, person=effective([with_export]))
    assert Right.EXPORT in listed.rights_of("orders")
    assert Right.HISTORY not in listed.rights_of("orders")


def test_two_roles_union_and_exclusions_win() -> None:
    a = AccessRole(
        name="a",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Prefix("ord"),),
        rights={Right.READ, Right.EXPORT},
    )
    b = AccessRole(
        name="b",
        mode=Mode.READ_ONLY,
        collections=Collections.SELECTED,
        select=(Name("orders"),),
        exclude=(Name("orders_secret"),),
        rights={Right.READ, Right.HISTORY},
    )
    policy = Policy(mode=Mode.READ_ONLY, person=effective([a, b]))
    assert {Right.READ, Right.EXPORT, Right.HISTORY} <= policy.rights_of(
        "orders"
    )
    assert policy.rights_of("orders_secret") == frozenset()
    assert policy.rights_of("customers") == frozenset()


async def test_data_service_and_toolbox_enforce_role_rights() -> None:
    async with scratch_database("acc_enforce") as db:
        await init_on(db, Order)
        await db["orders"].insert_one({"item": "a"})
        role = AccessRole(
            name="reader",
            mode=Mode.READ_ONLY,
            collections=Collections.SELECTED,
            select=(Name("orders"),),
            rights={Right.READ, Right.QUERY},
        )
        policy = Policy(mode=Mode.FULL, person=effective([role]))
        service = DataService(db, policy, models={"orders": Order})
        assert len((await service.find("orders")).documents) == 1
        with pytest.raises(PolicyError):
            await service.insert("orders", [{"item": "b"}])

        box = Toolbox(service)
        names = {t.name for t in box.tools()}
        assert "query" in names
        assert "delete" not in names
