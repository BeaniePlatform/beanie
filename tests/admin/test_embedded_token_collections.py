"""Characterization: a token with a list of collections reaches only those in the embedded panel (BEANI-1284)."""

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


async def test_a_token_naming_one_collection_reaches_only_that_one(
    panel: tuple[Panel, httpx2.AsyncClient],
) -> None:
    found, client = panel
    plain = await found.token(
        mode=Mode.NO_DELETE, rights={Right.READ, Right.QUERY, Right.EXPORT}
    )
    narrow = await found.token(
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.QUERY, Right.EXPORT},
        collections=[Name("orders")],
    )

    # the control: the same person with a token that names no collection
    assert (await client.get("/c/payments", headers=plain)).status_code == 200

    home = await client.get("/", headers=narrow)
    assert home.status_code == 200
    assert "/c/orders" in home.text
    assert "/c/payments" not in home.text
    assert (await client.get("/c/orders", headers=narrow)).status_code == 200
    for path in (
        "/c/payments",
        f"/c/payments/d/{found.payment}",
        f"/c/payments/d/{found.payment}/peek",
        f"/c/payments/d/{found.payment}/in",
        "/c/payments/schema",
        "/c/payments/export?format=json",
        "/c/payments/export?format=csv",
        "/c/payments/query",
    ):
        # the control: the same path with the unnarrowed token answers, and
        # the marker (a field name or a value of payments) is on the page
        opened = await client.get(path, headers=plain)
        assert opened.status_code == 200, path
        if "/in" not in path and not path.endswith("/query"):
            assert "pay_marker" in opened.text or MARKER in opened.text, path
        answer = await client.get(path, headers=narrow)
        if path.endswith("/peek"):
            # a fragment: it says it cannot be shown, and shows nothing
            assert answer.status_code == 200, path
            assert "cannot be shown" in answer.text
        else:
            assert answer.status_code == 404, path
        assert "pay_marker" not in answer.text, path
        assert MARKER not in answer.text, path


async def test_a_token_cannot_reach_a_collection_by_jump_or_lookup(
    panel: tuple[Panel, httpx2.AsyncClient],
) -> None:
    found, client = panel
    narrow = await found.token(
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.QUERY, Right.EXPORT},
        collections=[Name("orders")],
    )
    jumped = await client.get(
        "/jump", params={"go": str(found.payment)}, headers=narrow
    )
    assert jumped.status_code == 404

    plain = await found.token(
        mode=Mode.NO_DELETE, rights={Right.READ, Right.QUERY}
    )
    lookup = {
        "collection": "orders",
        "pipeline": [
            {"$lookup": {"from": "payments", "pipeline": [], "as": "stolen"}},
            {"$unwind": "$stolen"},
            {"$replaceRoot": {"newRoot": "$stolen"}},
        ],
    }
    union = {
        "collection": "orders",
        "pipeline": [{"$unionWith": {"coll": "payments", "pipeline": []}}],
    }
    direct = {"collection": "payments", "pipeline": [{"$match": {}}]}
    for name, query in (
        ("lookup", lookup),
        ("union", union),
        ("direct", direct),
    ):
        params = {"q": json.dumps(query), "mode": "run"}
        # the control: without the list of collections the query reads it
        open_ = await client.get("/query", params=params, headers=plain)
        assert MARKER in open_.text, name
        ran = await client.get("/query", params=params, headers=narrow)
        assert MARKER not in ran.text, name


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
READ_ROUTES = [
    "/c/{c}/plan",
    "/c/{c}/indexes",
    "/c/{c}/stats",
    "/c/{c}/d/{id}/delete",
    "/c/{c}/delete",
    "/c/{c}/new",
]
WRITE_ROUTES = [
    ("/c/{c}/d/{id}/delete", {"confirm": "delete"}),
    ("/c/{c}/delete", {"ids": "{id}", "confirm": "delete"}),
    ("/c/{c}/new/save", {"f_amount": "1"}),
    ("/c/{c}/action", {"ids": "{id}", "name": "x"}),
    ("/c/{c}/action/run", {"ids": "{id}", "name": "x"}),
    ("/c/{c}/query/save", {"q": '{"collection": "{c}"}', "name": "stolenq"}),
]


def _filled(text: str, collection: str, doc: ObjectId) -> str:
    return text.replace("{c}", collection).replace("{id}", str(doc))


async def test_every_page_and_form_of_a_collection_checks_the_token_list(
    panel: tuple[Panel, httpx2.AsyncClient],
) -> None:
    found, client = panel
    assert found.db is not None
    narrow = await found.token(collections=[Name("orders")], **WRITER)
    plain = await found.token(**WRITER)
    kept = await found.db["payments"].find().to_list()

    for template in READ_ROUTES:
        path = _filled(template, "payments", found.payment)
        # the control: the same route of an allowed collection is not refused
        # (the token holds the right to edit)
        allowed = await client.get(
            _filled(template, "orders", found.order), headers=narrow
        )
        assert allowed.status_code not in (403, 404), template
        refused = await client.get(path, headers=narrow)
        assert refused.status_code in (403, 404), template
        assert MARKER not in refused.text, template
        assert (await client.get(path, headers=plain)).status_code not in (
            403,
            404,
        ), template

    for template, form in WRITE_ROUTES:
        data = {
            k: _filled(v, "payments", found.payment) for k, v in form.items()
        }
        refused = await client.post(
            _filled(template, "payments", found.payment),
            data=data,
            headers=narrow,
        )
        assert refused.status_code in (400, 403, 404), template
        assert MARKER not in refused.text, template
        assert await found.db["payments"].find().to_list() == kept, template

    inline = {
        "documents": [
            {
                "id": str(found.payment),
                "fields": [{"name": "amount", "old": "1", "new": "2"}],
            }
        ]
    }
    refused = await client.post(
        "/c/payments/inline", json=inline, headers=narrow
    )
    assert refused.status_code in (400, 403, 404)
    assert MARKER not in refused.text
    assert await found.db["payments"].find().to_list() == kept

    # nothing was saved under the name the forbidden saves used
    listed = await client.get("/c/orders/query", headers=plain)
    assert "stolenq" not in listed.text
