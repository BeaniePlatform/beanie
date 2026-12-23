"""BEANI-2345 stage 1: the typed token (rows 5 A of the demo, 1034 A).

A token carries a ceiling of the mode, a set of right names and an optional
list of collections, and it only narrows. It is made with
`auth.create_token(person, mode=, rights=, collections=)`. At the edge (the
database row, the JWT) it is `{"scope": "read-only read", "collections":
[{"prefix": "Order"}]}`. A token never carries the notebook right.
"""

import logging
from enum import StrEnum

import pytest
from pydantic import ValidationError

from beanie._modes import Mode
from beanie._rights import Right
from beanie._rights_patterns import Name, Prefix
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    Bearer,
    BearerTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    RequestInfo,
    RightsSettings,
    Role,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.exceptions import AuthRefusedError, AuthSetupError
from tests.support.database import init

pytestmark = pytest.mark.feature


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class Invoice(StrEnum):
    APPROVE = "invoice.approve"


READER = Role(name="reader", rights={Right.READ, Right.QUERY, Invoice.APPROVE})


# ------------------------------------------------------------------ the value


def test_a_limit_is_a_value():
    one = TokenLimit(
        mode=Mode.READ_ONLY, rights={Right.READ}, collections=[Prefix("Order")]
    )
    two = TokenLimit(
        mode=Mode.READ_ONLY,
        rights=frozenset({Right.READ}),
        collections=(Prefix("Order"),),
    )
    assert one == two
    assert hash(one) == hash(two)
    assert one.mode is Mode.READ_ONLY
    assert one.rights == {Right.READ}
    assert one.collections == (Prefix("Order"),)


def test_no_list_of_collections_means_the_collections_stay():
    assert TokenLimit(mode=Mode.FULL, rights={Right.READ}).collections is None


def test_the_wire_form_is_the_scope_text_and_the_list_of_matchers():
    limit = TokenLimit(
        mode=Mode.READ_ONLY, rights={Right.READ}, collections=[Prefix("Order")]
    )
    assert limit.wire() == {
        "scope": "read-only read",
        "collections": [{"prefix": "Order"}],
    }


def test_the_names_of_the_scope_are_sorted_so_the_text_is_always_the_same():
    limit = TokenLimit(
        mode=Mode.NO_DELETE,
        rights={Right.QUERY, Right.READ, Right.EXPORT},
        collections=[Name("Customer"), Prefix("Order")],
    )
    assert limit.wire() == {
        "scope": "no-delete aggregate export read",
        "collections": [{"name": "Customer"}, {"prefix": "Order"}],
    }


def test_without_a_list_the_wire_form_has_no_collections_key():
    limit = TokenLimit(mode=Mode.FULL, rights={Right.READ})
    assert limit.wire() == {"scope": "full read"}


@pytest.mark.parametrize(
    "limit",
    [
        TokenLimit(mode=Mode.FULL, rights={Right.READ}),
        TokenLimit(
            mode=Mode.READ_ONLY,
            rights={Right.READ, Invoice.APPROVE},
            collections=[Name("Customer"), Prefix("Order")],
        ),
        TokenLimit(mode=Mode.NO_DELETE, rights=set(), collections=[]),
    ],
)
def test_the_wire_form_reads_back_to_the_same_limit(limit):
    again = TokenLimit.from_wire(limit.wire(), right_types=[Right, Invoice])
    assert again == limit


@pytest.mark.parametrize(
    "scope, word",
    [
        ("huge read", "huge"),  # the first word is a mode
        ("", "mode"),
        ("read", "mode"),  # a right is no mode
        ("read-only no.such.right", "no.such.right"),
        ("read-only invoice.approve", "invoice.approve"),  # enum not given
    ],
)
def test_a_scope_with_an_unknown_word_is_refused_with_a_hint(scope, word):
    with pytest.raises(AuthSetupError) as caught:
        TokenLimit.from_wire({"scope": scope}, right_types=[Right])
    assert word in caught.value.message
    assert caught.value.beanie_hint


@pytest.mark.parametrize(
    "collections", [["Order*"], [{"glob": "x"}], [{"name": ""}], "Order"]
)
def test_a_list_of_collections_that_is_no_matcher_is_refused(collections):
    with pytest.raises(ValidationError):
        TokenLimit.from_wire(
            {"scope": "read-only read", "collections": collections},
            right_types=[Right],
        )


def test_an_old_pattern_names_the_way_to_write_it():
    with pytest.raises(AuthSetupError) as caught:
        TokenLimit.from_wire(
            {"scope": "read-only orders*:read"}, right_types=[Right]
        )
    assert "orders*:read" in caught.value.message
    assert "AccessRole" in caught.value.beanie_hint


def test_a_limit_may_name_no_right_at_all():
    # the wire form `read-only` alone is a scope with no right word: it holds
    # no right (also what a token of a provider with no known scope gets)
    limit = TokenLimit(mode=Mode.READ_ONLY, rights=set())
    assert limit.wire() == {"scope": "read-only"}
    assert (
        TokenLimit.from_wire({"scope": "read-only"}, right_types=[Right])
        == limit
    )


def test_an_unknown_right_names_the_way_out():
    with pytest.raises(AuthSetupError) as caught:
        TokenLimit.from_wire(
            {"scope": "read-only invoice.aprove"}, right_types=[Right, Invoice]
        )
    assert "invoice.aprove" in caught.value.message
    assert "right_types" in caught.value.beanie_hint
    assert "invoice.approve" in caught.value.beanie_hint


def test_a_token_never_carries_the_notebook_right():
    # pydantic wraps the error of our own validator, so the hint is in the text
    for rights in ({Right.NOTEBOOK}, {Right.READ, Right.NOTEBOOK}):
        with pytest.raises(ValidationError) as caught:
            TokenLimit(mode=Mode.FULL, rights=rights)
        assert "notebook" in str(caught.value)
        assert "Right.READ" in str(caught.value)


def test_the_wire_form_cannot_bring_the_notebook_right_back():
    """The word `$tools:notebook-direct` is a known name, so it parses to
    `Right.NOTEBOOK`; `TokenLimit` then refuses it, like a limit built by
    hand (a pydantic `ValidationError`, not an `AuthSetupError`: the word is
    known, it is only not allowed)."""
    assert Right.NOTEBOOK.value == "$tools:notebook-direct"
    with pytest.raises(ValidationError) as caught:
        TokenLimit.from_wire(
            {"scope": "full read $tools:notebook-direct"}, right_types=[Right]
        )
    assert "notebook" in str(caught.value)
    assert "Right.READ" in str(caught.value)


def test_a_bare_text_is_no_right_and_no_matcher():
    with pytest.raises(ValidationError):
        TokenLimit(mode=Mode.FULL, rights={"read"})
    with pytest.raises(ValidationError):
        TokenLimit(mode=Mode.FULL, rights={Right.READ}, collections=["Order*"])
    with pytest.raises(ValidationError):
        TokenLimit(mode="huge", rights={Right.READ})


# ------------------------------------------------------- made by the auth


@pytest.fixture
async def auth():
    async with init(Account, AccountIdentifier, AccountToken):
        yield Auth(
            user_model=Account,
            identifier_model=AccountIdentifier,
            token_model=AccountToken,
            identifiers=[Identifiers.email()],
            right_types=[Invoice],
            rights=RightsSettings(roles=[READER]),
            tokens=TokenSettings(policies={"api": Bearer(ttl=None)}),
            mfa=MFARealm.disabled(),
        )


@pytest.fixture
async def ann(auth):
    return await auth.register(
        identifiers={"email": "ann@example.com"}, roles=["reader"]
    )


async def test_create_token_gives_the_secret_and_the_limit_comes_back(
    auth, ann
):
    secret = await auth.create_token(
        ann,
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=[Prefix("Order")],
    )
    assert isinstance(secret, str)
    found = await auth.principal_for_token(secret, kinds=("api",))
    assert found is not None
    assert found.limit == TokenLimit(
        mode=Mode.READ_ONLY, rights={Right.READ}, collections=[Prefix("Order")]
    )


async def test_the_row_of_the_token_keeps_the_wire_form(auth, ann):
    await auth.create_token(
        ann,
        mode=Mode.READ_ONLY,
        rights={Right.READ},
        collections=[Prefix("Order")],
    )
    row = await AccountToken.find_one({"user_id": ann.id})
    assert row.limit == {
        "scope": "read-only read",
        "collections": [{"prefix": "Order"}],
    }


async def test_a_token_without_a_limit_does_not_narrow(auth, ann):
    issued = await auth.login(ann, policy="api")
    found = await auth.principal_for_token(issued.token, kinds=("api",))
    assert found.limit is None
    assert auth.can(found, Right.QUERY)


async def test_a_token_only_narrows_the_rights_of_the_person(auth, ann):
    secret = await auth.create_token(
        ann, mode=Mode.FULL, rights={Right.READ, Invoice.APPROVE}
    )
    found = await auth.principal_for_token(secret, kinds=("api",))
    assert auth.can(ann, Right.QUERY)
    assert auth.can(found, Right.READ)
    assert auth.can(found, Invoice.APPROVE)
    assert not auth.can(found, Right.QUERY)  # the person has it, the token not


async def test_a_token_that_names_a_right_the_person_lacks_is_refused(
    auth, ann
):
    """One rule for both ways to make a token: a person gives only what they
    hold ("may only hand out what you hold"). The refusal is at creation;
    what is lost LATER is narrowed away when the rights are read."""
    with pytest.raises(AuthSetupError) as caught:
        await auth.create_token(
            ann, mode=Mode.FULL, rights={Right.READ, Right.DELETE}
        )
    assert "delete" in caught.value.message
    assert "hold" in caught.value.beanie_hint
    assert await AccountToken.find_all().count() == 0


async def test_a_right_lost_after_the_token_was_made_is_narrowed_away(
    auth, ann
):
    secret = await auth.create_token(
        ann, mode=Mode.FULL, rights={Right.READ, Right.QUERY}
    )
    await ann.set({Account.roles: []})
    found = await auth.principal_for_token(secret, kinds=("api",))
    assert not auth.can(found, Right.READ)
    assert not auth.can(found, Right.QUERY)


async def test_a_token_with_no_right_is_made_and_holds_nothing(auth, ann):
    secret = await auth.create_token(ann, mode=Mode.FULL, rights=set())
    found = await auth.principal_for_token(secret, kinds=("api",))
    assert found.limit == TokenLimit(mode=Mode.FULL, rights=set())
    assert not auth.can(found, Right.READ)


async def test_create_token_refuses_the_notebook_right(auth, ann):
    with pytest.raises(ValidationError) as caught:
        await auth.create_token(ann, mode=Mode.FULL, rights={Right.NOTEBOOK})
    assert "notebook" in str(caught.value)
    assert "Right.READ" in str(caught.value)
    assert await AccountToken.find_all().count() == 0


async def test_create_token_refuses_a_right_no_enum_of_the_auth_has(auth, ann):
    class Stray(StrEnum):
        THING = "stray.thing"

    with pytest.raises(AuthSetupError) as caught:
        await auth.create_token(ann, mode=Mode.FULL, rights={Stray.THING})
    assert "stray.thing" in caught.value.message
    assert "right_types" in caught.value.beanie_hint
    assert await AccountToken.find_all().count() == 0


async def test_create_token_refuses_an_inactive_user(auth, ann):
    await ann.set({Account.is_active: False})
    with pytest.raises(AuthRefusedError, match="login was refused") as err:
        await auth.create_token(ann, mode=Mode.READ_ONLY, rights=set())
    assert err.value.beanie_hint


async def test_identify_refuses_stored_token_with_unreadable_limit(
    auth, ann, caplog
):
    secret = await auth.create_token(
        ann, mode=Mode.READ_ONLY, rights={Right.READ}
    )
    row = await AccountToken.find_one({"user_id": ann.id})
    await row.set({AccountToken.limit: {"scope": "read-only ghost.right"}})
    with caplog.at_level(logging.WARNING, logger="beanie.auth"):
        found = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {secret}"})
        )
    assert found.principal is None
    assert found.reason is IdentifyReason.INVALID
    assert any("limit of a token" in r.getMessage() for r in caplog.records)


async def test_identify_refuses_jwt_with_unreadable_scope_right():
    jwt_cfg = JWTConfig(secret=b"s" * 32, issuer="https://iss", audience="api")
    async with init(Account, AccountIdentifier, AccountToken):
        issuer_auth = Auth(
            user_model=Account,
            identifier_model=AccountIdentifier,
            token_model=AccountToken,
            identifiers=[Identifiers.email()],
            right_types=[Invoice],
            rights=RightsSettings(roles=[READER]),
            tokens=TokenSettings(
                policies={"mobile": AccessRefresh(access_format="jwt")},
                jwt=jwt_cfg,
                backends=[Backend(BearerTransport(), JWTStrategy())],
            ),
            mfa=MFARealm.disabled(),
        )
        person = await issuer_auth.register(
            identifiers={"email": "jwt@example.com"}, roles=["reader"]
        )
        issued = await issuer_auth.login(
            person,
            policy="mobile",
            limit=TokenLimit(mode=Mode.READ_ONLY, rights={Invoice.APPROVE}),
        )
        # Reader Auth without Invoice in right_types cannot read invoice.approve
        reader_auth = Auth(
            user_model=Account,
            identifier_model=AccountIdentifier,
            token_model=AccountToken,
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(
                policies={"mobile": AccessRefresh(access_format="jwt")},
                jwt=jwt_cfg,
                backends=[Backend(BearerTransport(), JWTStrategy())],
            ),
            mfa=MFARealm.disabled(),
        )
        found = await reader_auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {issued.token}"})
        )
        assert found.principal is None
        assert found.reason is IdentifyReason.INVALID
