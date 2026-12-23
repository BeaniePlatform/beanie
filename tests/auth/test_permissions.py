"""Role-based exact right checks, TokenLimit narrowing, object rules, and custom authorizers."""

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    AuthResult,
    MFARealm,
    RightsSettings,
    Role,
    TokenLimit,
    User,
)
from beanie.exceptions import RoleDefinitionError

pytestmark = pytest.mark.unit


@dataclass
class Post:
    author_id: str


class Account(User):
    pass


def user(*roles: str, **fields: Any) -> Account:
    return Account(roles=list(roles), **fields)


VIEWER = Role(name="viewer", rights={Right.READ})
EDITOR = Role(name="editor", rights={Right.READ, Right.CREATE, Right.EDIT})
ANALYST = Role(name="analyst", rights={Right.READ, Right.QUERY})

ROLES = [VIEWER, EDITOR, ANALYST]


@pytest.fixture
def auth() -> Auth[Account]:
    return Auth(
        user_model=Account,
        rights=RightsSettings(roles=ROLES),
        mfa=MFARealm.disabled(),
    )


def test_a_role_allows_what_it_lists(auth: Auth[Account]) -> None:
    assert auth.can(user("viewer"), Right.READ)
    assert not auth.can(user("viewer"), Right.EDIT)


def test_a_user_without_roles_may_do_nothing(auth: Auth[Account]) -> None:
    assert not auth.can(user(), Right.READ)


def test_an_unknown_role_grants_nothing(auth: Auth[Account]) -> None:
    assert not auth.can(user("ghost"), Right.READ)


def test_roles_add_up(auth: Auth[Account]) -> None:
    both = user("viewer", "analyst")
    assert auth.can(both, Right.READ)
    assert auth.can(both, Right.QUERY)


def test_administrator_may_do_everything(auth: Auth[Account]) -> None:
    assert auth.can(user(ADMINISTRATOR.name), Right.DELETE)
    assert auth.is_administrator(user(ADMINISTRATOR.name))


def test_an_inactive_user_may_do_nothing(auth: Auth[Account]) -> None:
    assert not auth.can(user(ADMINISTRATOR.name, is_active=False), Right.READ)


def test_token_limit_narrows_never_widens(auth: Auth[Account]) -> None:
    editor = AuthResult(
        user=user("editor"),
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert auth.can(editor, Right.READ)
    assert not auth.can(editor, Right.EDIT)
    viewer = AuthResult(
        user=user("viewer"),
        limit=TokenLimit(mode=Mode.FULL, rights={Right.READ, Right.EDIT}),
    )
    assert not auth.can(viewer, Right.EDIT)


def test_empty_limit_allows_nothing(auth: Auth[Account]) -> None:
    assert not auth.can(
        AuthResult(
            user=user(ADMINISTRATOR.name),
            limit=TokenLimit(mode=Mode.READ_ONLY, rights=set()),
        ),
        Right.READ,
    )


def test_no_limit_means_no_narrowing(auth: Auth[Account]) -> None:
    assert auth.can(
        AuthResult(user=user(ADMINISTRATOR.name), limit=None), Right.READ
    )


def test_token_limit_narrows_an_administrator_too(auth: Auth[Account]) -> None:
    boss = AuthResult(
        user=user(ADMINISTRATOR.name),
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert auth.can(boss, Right.READ)
    assert not auth.can(boss, Right.EDIT)


def test_is_administrator_returns_false_for_limited_token(
    auth: Auth[Account],
) -> None:
    limited_boss = AuthResult(
        user=user(ADMINISTRATOR.name),
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert not auth.is_administrator(limited_boss)
    assert auth.is_administrator(
        AuthResult(user=user(ADMINISTRATOR.name), limit=None)
    )
    assert auth.is_administrator(user(ADMINISTRATOR.name))


async def test_embedded_resolver_preserves_admin_role_with_token_limit() -> (
    None
):
    from starlette.requests import Request

    from beanie.auth import Identified
    from beanie.auth._backends import Credential
    from beanie.platform.admin.embedded import resolver_from_auth

    class CustomAdminAuthorizer:
        def __init__(self) -> None:
            self.roles: dict[str, Role] = {}

        def can(self, subject: Any, right: Any, obj: Any = None) -> bool:
            return True

        def is_administrator(self, subject: Any) -> bool:
            if isinstance(subject, AuthResult):
                return subject.limit is None and subject.user.is_active
            return bool(subject.is_active)

    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})

    class StaticAuth(Auth[Account]):
        async def identify(self, request: Any) -> Identified[Account]:
            return Identified(
                AuthResult(
                    user=user("custom_admin"),
                    limit=limit,
                    method="token",
                ),
                None,
                Credential(value="tok", transport="header"),
                None,
            )

    custom_auth = StaticAuth(
        user_model=Account,
        mfa=MFARealm.disabled(),
        authorizer=CustomAdminAuthorizer(),
    )
    resolve = resolver_from_auth(custom_auth, name_of=lambda u: "boss")
    req = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    principal = await resolve(req)
    assert principal is not None
    assert principal.name == "boss"
    assert principal.roles == (ADMINISTRATOR,)
    assert principal.limit == limit
    assert not principal.administrator
    assert principal.holds(Right.READ)
    assert not principal.holds(Right.EDIT)


RULES = {Right.EDIT: lambda person, post: post.author_id == person.id}


@pytest.fixture
def ruled() -> Auth[Account]:
    return Auth(
        user_model=Account,
        rights=RightsSettings(roles=ROLES, rules=RULES),
        mfa=MFARealm.disabled(),
    )


def test_a_rule_runs_when_an_object_is_given(ruled: Auth[Account]) -> None:
    ann = user("editor")
    ann.id = "ann-id"
    assert ruled.can(ann, Right.EDIT, Post("ann-id"))
    assert not ruled.can(ann, Right.EDIT, Post("bob-id"))


def test_a_rule_does_not_run_without_an_object(ruled: Auth[Account]) -> None:
    assert ruled.can(user("editor"), Right.EDIT)


def test_a_rule_cannot_allow_what_the_role_lacks(ruled: Auth[Account]) -> None:
    ann = user("editor")
    ann.id = "ann-id"
    assert not ruled.can(ann, Right.DELETE, Post("ann-id"))


def test_a_rule_sees_the_user_of_a_principal(ruled: Auth[Account]) -> None:
    ann = user("editor")
    ann.id = "ann-id"
    assert ruled.can(AuthResult(user=ann), Right.EDIT, Post("ann-id"))


async def test_an_async_rule_needs_acan() -> None:
    async def owner(person: Account, post: Post) -> bool:
        await asyncio.sleep(0)
        return post.author_id == person.id

    auth = Auth(
        user_model=Account,
        rights=RightsSettings(roles=ROLES, rules={Right.EDIT: owner}),
        mfa=MFARealm.disabled(),
    )
    ann = user("editor")
    ann.id = "ann-id"
    with pytest.raises(RoleDefinitionError, match="acan"):
        auth.can(ann, Right.EDIT, Post("ann-id"))
    assert await auth.acan(ann, Right.EDIT, Post("ann-id"))
    assert not await auth.acan(ann, Right.EDIT, Post("bob-id"))


async def test_acan_also_runs_plain_rules(ruled: Auth[Account]) -> None:
    ann = user("editor")
    ann.id = "ann-id"
    assert await ruled.acan(ann, Right.EDIT, Post("ann-id"))
    assert not await ruled.acan(ann, Right.EDIT, Post("bob-id"))


def test_an_own_authorizer_is_used() -> None:
    asked: list[tuple[object, object, object]] = []

    class CustomAuthorizer:
        def can(
            self, subject: object, right: object, obj: object = None
        ) -> bool:
            asked.append((subject, right, obj))
            return right is Right.READ

        def is_administrator(self, subject: object) -> bool:
            return False

    auth = Auth(
        user_model=Account,
        authorizer=CustomAuthorizer(),
        mfa=MFARealm.disabled(),
    )
    person = user()
    assert auth.can(person, Right.READ)
    assert not auth.can(person, Right.EDIT)
    assert asked == [(person, Right.READ, None), (person, Right.EDIT, None)]


async def test_a_rule_that_returns_any_awaitable_needs_acan() -> None:
    class Later:
        def __await__(self):
            yield
            return True

    auth = Auth(
        user_model=Account,
        rights=RightsSettings(
            roles=ROLES, rules={Right.EDIT: lambda person, post: Later()}
        ),
        mfa=MFARealm.disabled(),
    )
    ann = user("editor")
    with pytest.raises(RoleDefinitionError, match="acan"):
        auth.can(ann, Right.EDIT, Post("ann-id"))
    assert await auth.acan(ann, Right.EDIT, Post("ann-id"))
