"""Feature tests: a query of a collection outside the list of a token is not saved (BEANI-1284)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from bson import ObjectId
from fastapi import FastAPI
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name
from beanie.auth import (
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    MFARealm,
    RightsSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.platform.access import AccessRole, Collections, RunMode
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin.embedded import resolver_from_auth
from tests.support.admin import EMBEDDED_SECRET
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
MARKER = "PAYMARK-7731"
CLERK = AccessRole(
    name="clerk",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.EDIT,
        Right.CREATE,
        Right.DELETE,
        Right.EXPORT,
    },
)


class ShopUser(User):
    pass


class ShopIdentifier(Identifier):
    pass


class ShopToken(Token):
    pass


class Order(Document):
    total: int = 0

    class Settings:
        name = "orders"


class Payment(Document):
    amount: int = 0
    pay_marker: str | None = None

    class Settings:
        name = "payments"


class Panel:
    def __init__(self, app: FastAPI, auth: Auth[ShopUser]) -> None:
        self.app = app
        self.auth = auth
        self.payment = ObjectId()
        self.order = ObjectId()
        self.user: ShopUser | None = None
        self.db: AsyncDatabase[Any] | None = None

    async def token(self, **narrowing: Any) -> dict[str, str]:
        assert self.user is not None
        secret = await self.auth.create_token(
            self.user, policy="api", **narrowing
        )
        return {"authorization": f"Bearer {secret}"}


@pytest.fixture
async def panel() -> AsyncIterator[tuple[Panel, httpx2.AsyncClient]]:
    async with init(
        ShopUser, ShopIdentifier, ShopToken, Order, Payment
    ) as throwaway:
        auth = Auth(
            user_model=ShopUser,
            identifier_model=ShopIdentifier,
            token_model=ShopToken,
            identifiers=[Identifiers.email()],
            rights=RightsSettings(roles=(CLERK,)),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        db: AsyncDatabase[Any] = throwaway.database
        app = create_admin_app(
            AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
            database=db,
            auth=resolver_from_auth(auth),
            models=[Order, Payment],
        )
        found = Panel(app, auth)
        found.db = db
        found.user = await auth.register(
            identifiers={"email": "clerk@example.com"},
            password=PASSWORD,
            roles=["clerk"],
        )
        await db["orders"].insert_one({"_id": found.order, "total": 3})
        await db["payments"].insert_one(
            {"_id": found.payment, "amount": 9, "pay_marker": MARKER}
        )
        async with (
            LifespanManager(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            yield found, client


WRITER = {
    "mode": Mode.FULL,
    "rights": {
        Right.READ,
        Right.QUERY,
        Right.EDIT,
        Right.CREATE,
        Right.DELETE,
        Right.EXPORT,
    },
}


async def test_a_query_of_a_collection_outside_the_token_list_is_not_saved(
    panel: tuple[Panel, httpx2.AsyncClient],
) -> None:
    found, client = panel
    narrow = await found.token(collections=[Name("orders")], **WRITER)
    for name, target, saved in (
        ("fine", "orders", True),
        ("stolen", "payments", False),
    ):
        answer = await client.post(
            "/query/save",
            data={
                "q": json.dumps({"collection": target}),
                "name": name,
            },
            headers=narrow,
        )
        assert (answer.status_code == 303) is saved, name
        listed = await client.get("/c/orders/query", headers=narrow)
        assert (name in listed.text) is saved, name


async def test_saving_from_the_page_of_a_closed_collection_is_refused(
    panel: tuple[Panel, httpx2.AsyncClient],
) -> None:
    found, client = panel
    narrow = await found.token(collections=[Name("orders")], **WRITER)
    answer = await client.post(
        "/c/payments/query/save",
        data={"q": "[]", "name": "sneaky"},
        headers=narrow,
    )
    assert answer.status_code == 404
    listed = await client.get("/c/orders/query", headers=narrow)
    assert "sneaky" not in listed.text
