"""Feature tests for embedding the admin panel with beanie.auth (`resolver_from_auth`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from asgi_lifespan import LifespanManager
from pymongo.asynchronous.database import AsyncDatabase
from starlette.requests import Request

from beanie import Document
from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    MFARealm,
    RightsSettings,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.platform.access import AccessRole, Collections, Principal, RunMode
from beanie.platform.access._policy import Policy
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin.embedded import resolver_from_auth
from tests.support.admin import EMBEDDED_SECRET
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"

ANALYST = AccessRole(
    name="analyst",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Prefix("orders"),),
    exclude=(Name("payments"),),
    rights={Right.READ, Right.QUERY},
)
EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.CREATE, Right.EDIT},
)
ORDERS_EDITOR = AccessRole(
    name="orders-editor",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("orders"),),
    rights={Right.READ, Right.QUERY, Right.EDIT},
)
CUSTOMERS_READER = AccessRole(
    name="customers-reader",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("customers"),),
    rights={Right.READ, Right.QUERY},
)
NOTEBOOK_HOLDER = AccessRole(
    name="denies-notebook-data",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    exclude=(Name("notebook"),),
    rights={Right.READ, Right.NOTEBOOK},
    notebook_login="analysts",
)
APPROVER = AccessRole(
    name="approver",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("orders"),),
    rights={Right.READ, Right.APPROVE_ACCOUNTS},
)
ROLES = (
    ANALYST,
    EDITOR,
    ORDERS_EDITOR,
    CUSTOMERS_READER,
    NOTEBOOK_HOLDER,
    APPROVER,
)


class SiteUser(User):
    company: str = ""


class SiteIdentifier(Identifier):
    pass


class SiteToken(Token):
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


@pytest.fixture
async def site() -> AsyncIterator[tuple[Auth[SiteUser], AsyncDatabase[Any]]]:
    async with init(
        SiteUser, SiteIdentifier, SiteToken, Order, Payment
    ) as throwaway:
        auth = Auth(
            user_model=SiteUser,
            identifier_model=SiteIdentifier,
            token_model=SiteToken,
            identifiers=[Identifiers.email()],
            rights=RightsSettings(roles=ROLES),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        yield auth, throwaway.database


async def _register_and_login(
    auth: Auth[SiteUser], email: str, *roles: str, **fields: Any
) -> tuple[SiteUser, str]:
    user = await auth.register(
        identifiers={"email": email},
        password=PASSWORD,
        roles=list(roles),
        **fields,
    )
    issued = await auth.login(user, policy="api")
    return user, issued.token


def _request_with(token: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": headers,
            "client": ("10.0.0.1", 5000),
        }
    )


def _policy_of(found: Principal) -> Policy:
    return Policy(mode=Mode.FULL, person=found.effective)


async def test_role_maps_to_principal_and_effective_policy(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, _ = site
    _, token = await _register_and_login(auth, "ann@example.com", "analyst")
    found = await resolver_from_auth(auth)(_request_with(token))
    assert isinstance(found, Principal)
    assert found.effective.mode_on("orders_2026") == Mode.READ_ONLY
    assert found.effective.sees("payments") is False
    assert found.administrator is False

    _, mixed_token = await _register_and_login(
        auth, "mix@example.com", "orders-editor", "customers-reader"
    )
    mixed = await resolver_from_auth(auth)(_request_with(mixed_token))
    assert isinstance(mixed, Principal)
    policy = _policy_of(mixed)
    assert Right.EDIT in policy.rights_of("orders")
    assert Right.EDIT not in policy.rights_of("customers")
    assert Right.READ in policy.rights_of("customers")


async def test_notebook_and_administrator_rights_are_explicit(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, _ = site
    resolve = resolver_from_auth(auth)

    _, nb_token = await _register_and_login(
        auth, "nb@example.com", "denies-notebook-data"
    )
    nb = await resolve(_request_with(nb_token))
    assert isinstance(nb, Principal)
    assert nb.holds(Right.NOTEBOOK) is True
    assert nb.effective.sees("notebook") is False
    assert nb.administrator is False


async def test_administrator_roleless_invalid_inactive_and_limited_tokens(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, _ = site
    resolve = resolver_from_auth(auth)

    _, root_token = await _register_and_login(
        auth, "root@example.com", ADMINISTRATOR.name
    )
    root = await resolve(_request_with(root_token))
    assert isinstance(root, Principal)
    assert root.administrator is True
    assert root.effective.top_mode() == Mode.FULL

    _, nobody_token = await _register_and_login(auth, "nobody@example.com")
    nobody = await resolve(_request_with(nobody_token))
    assert isinstance(nobody, Principal)
    assert nobody.administrator is False
    assert _policy_of(nobody).rights_of("orders") == frozenset()

    assert await resolve(_request_with()) is None
    assert await resolve(_request_with("bna_" + "x" * 43)) is None

    editor, _ = await _register_and_login(auth, "ed@example.com", "editor")
    scoped = await auth.create_token(
        editor,
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        policy="api",
    )
    narrowed = await resolve(_request_with(scoped))
    assert isinstance(narrowed, Principal)
    assert narrowed.effective.mode_on("orders") == Mode.READ_ONLY
    assert narrowed.holds(Right.EDIT, "orders") is False

    gone, gone_token = await _register_and_login(
        auth, "gone@example.com", "analyst"
    )
    await gone.set({SiteUser.is_active: False})
    assert await resolve(_request_with(gone_token)) is None


async def test_custom_name_of_and_end_to_end_panel_access(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, db = site
    _, token = await _register_and_login(
        auth, "ann@example.com", "analyst", company="Acme"
    )
    plain = await resolver_from_auth(auth)(_request_with(token))
    named = await resolver_from_auth(auth, name_of=lambda u: u.company)(
        _request_with(token)
    )
    assert plain is not None
    assert named is not None
    assert plain.name != "Acme"
    assert named.name == "Acme"

    await db["orders"].insert_one({"total": 3, "email": "x@y.z"})
    await db["payments"].insert_one({"amount": 1})
    app = create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=EMBEDDED_SECRET),
        database=db,
        auth=resolver_from_auth(auth),
        models=[Order, Payment],
    )
    async with (
        LifespanManager(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        assert (await client.get("/")).status_code == 401
        headers = {"authorization": f"Bearer {token}"}
        home = await client.get("/", headers=headers)
        assert home.status_code == 200
        assert "orders" in home.text
        assert "/c/payments" not in home.text
        denied = await client.get("/c/payments", headers=headers)
        assert denied.status_code == 404


async def test_rights_mapping_for_administrator_and_reader(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, _ = site
    resolve = resolver_from_auth(auth)

    _, root_token = await _register_and_login(
        auth, "root2@example.com", ADMINISTRATOR.name
    )
    root = await resolve(_request_with(root_token))
    assert isinstance(root, Principal)
    assert {
        Right.READ,
        Right.EDIT,
        Right.DELETE,
        Right.EXPORT,
        Right.HISTORY,
    } <= _policy_of(root).rights_of("anything")

    _, rd_token = await _register_and_login(auth, "rd@example.com", "analyst")
    rd = await resolve(_request_with(rd_token))
    assert isinstance(rd, Principal)
    held = _policy_of(rd).rights_of("orders_2026")
    assert {Right.READ, Right.QUERY} <= held
    assert not held & {
        Right.EXPORT,
        Right.HISTORY,
        Right.CREATE,
        Right.EDIT,
        Right.DELETE,
    }
    assert _policy_of(rd).rights_of("payments") == frozenset()


async def test_approve_right_requires_explicit_right_and_unscoped_token(
    site: tuple[Auth[SiteUser], AsyncDatabase[Any]],
) -> None:
    auth, _ = site
    resolve = resolver_from_auth(auth)

    _, token = await _register_and_login(auth, "ap@example.com", "approver")
    found = await resolve(_request_with(token))
    assert isinstance(found, Principal)
    assert found.holds(Right.APPROVE_ACCOUNTS) is True

    user, _ = await _register_and_login(auth, "sc@example.com", "approver")
    scoped = await auth.create_token(
        user,
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Name("orders"),),
        policy="api",
    )
    scoped_user = await resolve(_request_with(scoped))
    assert isinstance(scoped_user, Principal)
    assert scoped_user.limit == TokenLimit(
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=(Name("orders"),),
    )
    assert scoped_user.holds(Right.APPROVE_ACCOUNTS) is False
