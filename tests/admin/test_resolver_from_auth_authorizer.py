"""Feature tests: resolver_from_auth refuses an authorizer that does not list roles, once and loudly (BEANI-1461)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    Auth,
    Bearer,
    Identifier,
    Identifiers,
    MFARealm,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import AdminSettingsError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.admin.embedded import resolver_from_auth
from tests.support.database import init
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

READER = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ},
)


class SiteUser(User):
    pass


class SiteIdentifier(Identifier):
    pass


class SiteToken(Token):
    pass


class BareAuthorizer:
    """The site's own authorizer: it answers yes or no and lists nothing."""

    def can(self, subject: Any, right: Any, obj: Any = None) -> bool:
        return True

    def is_administrator(self, subject: Any) -> bool:
        return False


class ListingAuthorizer(BareAuthorizer):
    """The same, and it says which roles it knows."""

    def __init__(self) -> None:
        self.roles = {"reader": READER}


def _auth(authorizer: Any) -> Auth[SiteUser]:
    return Auth(
        user_model=SiteUser,
        identifier_model=SiteIdentifier,
        token_model=SiteToken,
        identifiers=[Identifiers.email()],
        authorizer=authorizer,
        tokens=TokenSettings(policies={"api": Bearer()}),
        mfa=MFARealm.disabled(),
    )


async def test_an_authorizer_that_lists_no_roles_is_refused_when_the_resolver_is_made() -> (
    None
):
    async with init(SiteUser, SiteIdentifier, SiteToken):
        # the control: an authorizer that lists its roles makes a resolver
        assert callable(resolver_from_auth(_auth(ListingAuthorizer())))
        with pytest.raises(AdminSettingsError) as caught:
            resolver_from_auth(_auth(BareAuthorizer()))
    assert caught.value.message == (
        "the authorizer of this Auth (BareAuthorizer) does not list its "
        "roles, so the panel cannot tell what a person may do"
    )
    assert caught.value.beanie_hint == (
        "Write your own resolver that returns a Principal for each "
        "request, and give it to create_admin_app(auth=...), or give the "
        "authorizer a `roles` mapping of name to role."
    )


def test_the_docs_say_that_the_authorizer_must_list_its_roles() -> None:
    page = (REPOSITORY / "docs" / "batteries" / "admin-server.md").read_text(
        encoding="utf-8"
    )
    assert "must list its roles (a `roles` mapping of name to role" in page
    assert "is refused when `resolver_from_auth(auth)` is called" in page
