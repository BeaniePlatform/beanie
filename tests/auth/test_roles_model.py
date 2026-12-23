"""BEANI-2345 stage 1: the base role of `beanie.auth` (decision "this is ok"
of Roman, 2026-12-10): a role is a name and a set of opaque right names, the
members of a `StrEnum`. No inherits, no deny, no pattern, no star. `Auth`
knows the enums of its rights (`right_types`, row 1031 A), and the one
administrator is the built-in role object `ADMINISTRATOR` (941 C1, row 1033).
"""

import asyncio
import logging
from enum import StrEnum

import pytest
from pydantic import ValidationError

from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Identifier,
    Identifiers,
    ImportedUser,
    MFARealm,
    RightsSettings,
    Role,
    StoredRole,
    Token,
    User,
    import_users,
)
from beanie.exceptions import AuthSetupError, RoleDefinitionError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Account(User):
    company: str = ""


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Invoice(StrEnum):
    APPROVE = "invoice.approve"
    REFUND = "invoice.refund"


class AlsoApprove(StrEnum):
    APPROVE = "invoice.approve"


class ModeNamed(StrEnum):
    BIG = "full"


class Spaced(StrEnum):
    TWO = "two words"


ACCOUNTANT = Role(name="accountant", rights={Invoice.APPROVE})


class AccountRole(StoredRole):
    pass


def make(**extra) -> Auth:
    extra.setdefault("right_types", [Invoice])
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        identifiers=[Identifiers.email()],
        **extra,
    )


def person(*roles, **fields) -> Account:
    return Account(roles=list(roles), **fields)


# ---------------------------------------------------------------- the role


def test_a_role_is_a_name_and_a_set_of_enum_members():
    role = Role(
        name="accountant",
        rights={Invoice.APPROVE, Right.READ},
        description="pays the bills",
    )
    assert role.name == "accountant"
    assert role.rights == frozenset({Invoice.APPROVE, Right.READ})
    assert role.description == "pays the bills"
    assert Role(name="empty").rights == frozenset()
    assert Role(name="empty").description == ""


def test_a_role_is_a_frozen_value():
    again = Role(name="accountant", rights=frozenset({Invoice.APPROVE}))
    assert again == ACCOUNTANT
    assert hash(again) == hash(ACCOUNTANT)
    with pytest.raises(ValidationError):
        ACCOUNTANT.name = "other"


@pytest.mark.parametrize("text", ["invoice.approve", "orders*:read", "*"])
def test_a_text_is_no_right(text):
    with pytest.raises(ValidationError, match="StrEnum"):
        Role(name="x", rights={text})


@pytest.mark.parametrize(
    "old",
    [
        {"allow": ["post:read"]},
        {"deny": ["post:*"]},
        {"inherits": ["viewer"]},
    ],
)
def test_the_old_fields_are_refused_loudly(old):
    with pytest.raises(ValidationError, match="Extra inputs"):
        Role(name="x", **old)


def test_a_role_needs_a_name():
    with pytest.raises(ValidationError):
        Role()
    with pytest.raises(ValidationError):
        Role(name="")


# ----------------------------------------------------------- right_types


def test_the_list_of_enums_may_name_our_own_right_again():
    make(right_types=[Right, Invoice])
    make(right_types=[])


@pytest.mark.parametrize(
    "types, words",
    [
        (
            [Invoice, AlsoApprove],
            ("invoice.approve", "Invoice", "AlsoApprove"),
        ),
        ([ModeNamed], ("full", "mode")),
        ([Spaced], ("two words",)),
        (["invoice"], ("invoice",)),
        ([Invoice, "x"], ("x",)),
    ],
)
def test_a_bad_list_is_refused_when_auth_is_built(types, words):
    with pytest.raises(AuthSetupError) as caught:
        make(right_types=types)
    for word in words:
        assert word in caught.value.message + caught.value.beanie_hint
    assert caught.value.beanie_hint


def test_a_right_that_an_enum_of_the_auth_does_not_have_is_refused():
    auth = make(rights=RightsSettings(roles=[ACCOUNTANT]))
    ann = person("accountant")
    with pytest.raises(AuthSetupError) as caught:
        auth.can(ann, "invoice.approve")
    assert "member" in caught.value.beanie_hint

    class Stray(StrEnum):
        THING = "stray.thing"

    with pytest.raises(AuthSetupError) as caught:
        auth.can(ann, Stray.THING)
    assert "right_types" in caught.value.beanie_hint
    assert "stray.thing" in caught.value.message


def test_two_roles_with_one_name_are_refused():
    with pytest.raises(AuthSetupError) as caught:
        make(
            rights=RightsSettings(
                roles=[
                    Role(name="clerk", rights={Invoice.REFUND}),
                    Role(name="clerk", rights={Invoice.APPROVE}),
                ]
            )
        )
    assert "'clerk'" in caught.value.message
    assert caught.value.beanie_hint


def test_an_old_pattern_given_to_can_names_the_way_to_write_it():
    auth = make(rights=RightsSettings(roles=[ACCOUNTANT]))
    with pytest.raises(AuthSetupError) as caught:
        auth.can(person("accountant"), "orders*:read")
    assert "orders*:read" in caught.value.message
    assert "AccessRole" in caught.value.beanie_hint


def test_a_rule_is_keyed_by_a_right_that_the_auth_knows():
    with pytest.raises(AuthSetupError):
        make(
            rights=RightsSettings(rules={"invoice.approve": lambda u, o: True})
        )

    class Stray(StrEnum):
        THING = "stray.thing"

    with pytest.raises(AuthSetupError) as caught:
        make(rights=RightsSettings(rules={Stray.THING: lambda u, o: True}))
    assert "right_types" in caught.value.beanie_hint


# ------------------------------------------------------------------- can


def test_a_right_is_held_by_its_exact_name():
    auth = make(rights=RightsSettings(roles=[ACCOUNTANT]))
    ann = person("accountant")
    assert auth.can(ann, Invoice.APPROVE)
    assert not auth.can(ann, Invoice.REFUND)
    assert not auth.can(ann, Right.READ)
    assert not auth.can(person("nobody"), Invoice.APPROVE)
    assert not auth.can(person(), Invoice.APPROVE)


def test_two_roles_give_the_rights_of_both():
    auth = make(
        rights=RightsSettings(
            roles=[ACCOUNTANT, Role(name="clerk", rights={Invoice.REFUND})]
        )
    )
    ann = person("accountant", "clerk")
    assert auth.can(ann, Invoice.APPROVE)
    assert auth.can(ann, Invoice.REFUND)


def test_an_inactive_person_holds_nothing():
    auth = make(rights=RightsSettings(roles=[ACCOUNTANT]))
    assert not auth.can(person("accountant", is_active=False), Invoice.APPROVE)


def test_a_rule_on_the_object_runs_for_its_right_only():
    class Bill:
        def __init__(self, amount):
            self.amount = amount

    auth = make(
        rights=RightsSettings(
            roles=[
                Role(name="clerk", rights={Invoice.APPROVE, Invoice.REFUND})
            ],
            rules={Invoice.APPROVE: lambda user, bill: bill.amount < 100},
        )
    )
    ann = person("clerk")
    assert auth.can(ann, Invoice.APPROVE, Bill(50))
    assert not auth.can(ann, Invoice.APPROVE, Bill(500))
    assert auth.can(ann, Invoice.REFUND, Bill(500))


async def test_an_async_rule_needs_acan():
    async def rule(user, bill):
        await asyncio.sleep(0)
        return bill == "small"

    auth = make(
        rights=RightsSettings(
            roles=[ACCOUNTANT], rules={Invoice.APPROVE: rule}
        )
    )
    ann = person("accountant")
    assert await auth.acan(ann, Invoice.APPROVE, "small")
    assert not await auth.acan(ann, Invoice.APPROVE, "large")
    with pytest.raises(RoleDefinitionError, match="acan"):
        auth.can(ann, Invoice.APPROVE, "small")


# ------------------------------------------------------- the administrator


def test_every_auth_knows_the_one_built_in_role():
    auth = make()
    root = person(ADMINISTRATOR.name)
    assert auth.is_administrator(root)
    assert not auth.is_administrator(person("accountant"))
    assert not auth.is_administrator(person())


def test_an_administrator_holds_every_right_of_the_host_too():
    auth = make(rights=RightsSettings(roles=[ACCOUNTANT]))
    root = person(ADMINISTRATOR.name)
    assert auth.can(root, Invoice.REFUND)
    assert auth.can(root, Right.MANAGE_USERS)
    assert not auth.can(
        person(ADMINISTRATOR.name, is_active=False), Invoice.REFUND
    )
    assert not auth.is_administrator(
        person(ADMINISTRATOR.name, is_active=False)
    )


def test_the_administrator_is_no_right_that_a_name_can_copy():
    twin = Role(name="boss", rights=ADMINISTRATOR.rights)
    auth = make(rights=RightsSettings(roles=[twin]))
    boss = person("boss")
    assert not auth.is_administrator(boss)
    assert not auth.can(boss, Invoice.REFUND)


def test_a_role_cannot_take_the_name_of_the_built_in_one():
    with pytest.raises(AuthSetupError) as caught:
        make(
            rights=RightsSettings(
                roles=[Role(name=ADMINISTRATOR.name, rights={Invoice.APPROVE})]
            )
        )
    assert "built-in" in caught.value.message
    assert caught.value.beanie_hint


def test_a_stored_flag_of_a_foreign_system_makes_nobody_an_administrator():
    auth = make()
    flagged = person(is_superuser=True)
    assert not auth.is_administrator(flagged)
    assert not auth.can(flagged, Right.READ)


def test_an_own_authorizer_answers_who_is_an_administrator():
    class Host:
        def can(self, subject, right, obj=None):
            return right is Invoice.APPROVE

        def is_administrator(self, subject):
            return subject.company == "root"

    auth = make(authorizer=Host())
    assert auth.is_administrator(person(company="root"))
    assert not auth.is_administrator(person(company="other"))
    assert auth.can(person(), Invoice.APPROVE)


def test_an_own_authorizer_without_the_hook_is_refused():
    class Host:
        def can(self, subject, right, obj=None):
            return True

    with pytest.raises(AuthSetupError) as caught:
        make(authorizer=Host())
    assert (
        "is_administrator" in caught.value.message + caught.value.beanie_hint
    )


# -------------------------------------------------------- stored roles


@pytest.fixture
async def roles_db():
    async with init(
        Account,
        AccountIdentifier,
        AccountToken,
        AccountRole,
    ) as db:
        yield db


def with_roles(**extra) -> Auth:
    return make(rights=RightsSettings(role_model=AccountRole), **extra)


async def test_a_saved_role_works_at_once_and_is_stored_by_name(roles_db):
    auth = with_roles()
    ann = person("accountant")
    assert not auth.can(ann, Invoice.APPROVE)
    await auth.save_role(ACCOUNTANT)
    assert auth.can(ann, Invoice.APPROVE)
    row = await AccountRole.find_one({"name": "accountant"})
    assert row.rights == ["invoice.approve"]
    again = with_roles()
    await again.load_roles()
    assert again.can(ann, Invoice.APPROVE)


async def test_saving_a_role_again_replaces_its_rights(roles_db):
    auth = with_roles()
    await auth.save_role(ACCOUNTANT)
    await auth.save_role(Role(name="accountant", rights={Invoice.REFUND}))
    assert await AccountRole.find_all().count() == 1
    ann = person("accountant")
    assert auth.can(ann, Invoice.REFUND)
    assert not auth.can(ann, Invoice.APPROVE)


async def test_the_built_in_role_cannot_be_saved_or_deleted(roles_db):
    auth = with_roles()
    with pytest.raises(AuthSetupError, match="built-in"):
        await auth.save_role(
            Role(name=ADMINISTRATOR.name, rights={Invoice.APPROVE})
        )
    with pytest.raises(AuthSetupError, match="built-in"):
        await auth.delete_role(ADMINISTRATOR.name)
    assert await AccountRole.find_all().count() == 0
    assert auth.is_administrator(person(ADMINISTRATOR.name))


async def test_a_stored_name_that_no_enum_has_refuses_that_role_only(
    roles_db, caplog
):
    auth = with_roles()
    await auth.save_role(ACCOUNTANT)
    await AccountRole(name="typo", rights=["invoice.aprove"]).insert()
    with caplog.at_level(logging.WARNING, logger="beanie.auth"):
        await auth.load_roles()
    assert auth.can(person("accountant"), Invoice.APPROVE)
    assert not auth.can(person("typo"), Invoice.APPROVE)
    assert not auth.can(person("accountant", "typo"), Invoice.REFUND)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'typo'" in text
    assert "'invoice.aprove'" in text
    assert "right_types" in text
    assert "invoice.approve" in text  # the known names are listed


async def test_an_old_pattern_string_is_refused_with_the_way_to_write_it(
    roles_db, caplog
):
    auth = with_roles()
    await AccountRole(name="legacy", rights=["orders*:read"]).insert()
    with caplog.at_level(logging.WARNING, logger="beanie.auth"):
        await auth.load_roles()
    assert not auth.can(person("legacy"), Right.READ)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "'orders*:read'" in text
    assert "AccessRole" in text


async def test_the_right_types_decide_what_a_stored_name_means(roles_db):
    await AccountRole(
        name="accountant", rights=["invoice.approve", "read"]
    ).insert()
    knows = with_roles()
    await knows.load_roles()
    assert knows.can(person("accountant"), Invoice.APPROVE)
    assert knows.can(person("accountant"), Right.READ)
    blind = with_roles(right_types=[])
    await blind.load_roles()
    # the whole role is refused, also the right that the auth does know
    assert not blind.can(person("accountant"), Right.READ)


# -------------------------------------------------------------- is_superuser


async def test_an_imported_superuser_is_given_the_built_in_role(roles_db):
    auth = with_roles()
    report = await import_users(
        auth,
        [
            ImportedUser(
                identifiers={"email": "root@example.com"},
                is_superuser=True,
                roles=("accountant",),
            ),
            ImportedUser(identifiers={"email": "ann@example.com"}),
        ],
    )
    assert report.created == 2
    ident = await AccountIdentifier.find_one({"value": "root@example.com"})
    root = await Account.get(ident.user_id)
    assert root.roles == ["accountant", ADMINISTRATOR.name]
    assert auth.is_administrator(root)
    ident = await AccountIdentifier.find_one({"value": "ann@example.com"})
    assert not auth.is_administrator(await Account.get(ident.user_id))


def test_passing_administrator_in_code_roles_is_accepted():
    auth = make(rights=RightsSettings(roles=[ADMINISTRATOR, ACCOUNTANT]))
    assert auth.is_administrator(person(ADMINISTRATOR.name))
    assert auth.can(person("accountant"), Invoice.APPROVE)


async def test_a_stored_role_named_like_administrator_is_skipped_on_load(
    roles_db,
):
    await AccountRole(name=ADMINISTRATOR.name, rights=["read"]).insert()
    auth = with_roles()
    await auth.load_roles()
    boss = person(ADMINISTRATOR.name)
    assert auth.is_administrator(boss)
    assert auth.can(boss, Invoice.APPROVE)
