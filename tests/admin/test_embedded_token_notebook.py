"""Characterization: a token never carries the direct notebook right in the embedded panel (BEANI-1461)."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from beanie._modes import Mode
from beanie._rights import Right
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
from beanie.platform.access import AccessRole, Collections, Principal
from beanie.platform.admin.embedded import resolver_from_auth
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
ANALYST = AccessRole(
    name="analyst",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY, Right.NOTEBOOK},
    notebook_login="analysts",
)


class SiteUser(User):
    pass


class SiteIdentifier(Identifier):
    pass


class SiteToken(Token):
    pass


def _request(token: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
            "client": ("10.0.0.1", 5000),
        }
    )


async def test_the_person_holds_the_notebook_and_a_token_of_theirs_does_not() -> (
    None
):
    async with init(SiteUser, SiteIdentifier, SiteToken):
        auth: Auth[SiteUser] = Auth(
            user_model=SiteUser,
            identifier_model=SiteIdentifier,
            token_model=SiteToken,
            identifiers=[Identifiers.email()],
            rights=RightsSettings(roles=(ANALYST,)),
            tokens=TokenSettings(policies={"api": Bearer()}),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["analyst"],
        )
        resolve = resolver_from_auth(auth)
        login = await auth.login(user, policy="api")
        whole = await resolve(_request(login.token))
        assert isinstance(whole, Principal)
        assert whole.holds(Right.NOTEBOOK) is True

        narrow = await auth.create_token(
            user, mode=Mode.READ_ONLY, rights={Right.READ}, policy="api"
        )
        found = await resolve(_request(narrow))
        assert isinstance(found, Principal)
        assert found.holds(Right.NOTEBOOK) is False
        assert found.holds(Right.READ) is True
