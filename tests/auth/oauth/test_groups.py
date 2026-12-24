"""OIDC group-to-role sync at login: managed roles, manual roles, overage refusal, and last-admin protection."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest

from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RightsSettings,
    Role,
    RoleSync,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.oauth import OIDC, OAuthProof
from beanie.exceptions import OAuthError, OAuthSetupError
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalOIDC,
    LoopbackRoutingTransport,
    code_challenge,
    serve_oidc,
)

pytestmark = pytest.mark.feature

REDIRECT = "https://app.example.test/oauth/fake/callback"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
SECRET = "k" * 40
DEV = Role(name="dev", rights={Right.READ})
EDITOR = Role(name="editor", rights={Right.EDIT})
MAP = {"admins": ADMINISTRATOR, "eng": DEV}
ROLES = [DEV, EDITOR]


class GroupMember(User):
    company: str | None = None


class GroupIdentifier(Identifier):
    pass


class GroupToken(Token):
    pass


class GroupSocial(SocialAccount):
    pass


@pytest.fixture
async def oidc_server(
    tmp_path: Path,
) -> AsyncIterator[tuple[LocalOIDC, LoopbackRoutingTransport]]:
    async with serve_oidc(tmp_path) as pair:
        yield pair


@pytest.fixture
def idp(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> LocalOIDC:
    return oidc_server[0]


def grouped(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    **options: Any,
) -> OIDC:
    server, transport = oidc_server
    options.setdefault("group_roles", MAP)
    return OIDC(
        "fake",
        discovery_url=DISCOVERY,
        client_id=server.client_id,
        client_secret=server.client_secret,
        transport=transport,
        **options,
    )


def build_auth(provider: OIDC, clock: MovableClock) -> Auth[GroupMember]:
    return Auth(
        user_model=GroupMember,
        identifier_model=GroupIdentifier,
        token_model=GroupToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=SECRET),
        tokens=TokenSettings(policies={"web": Session()}),
        rights=RightsSettings(roles=ROLES),
        social=SocialSettings(
            social_model=GroupSocial,
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
        ),
        mfa=MFARealm.disabled(),
    )


async def proof_for(
    idp: LocalOIDC, provider: OIDC, **claims: Any
) -> OAuthProof:
    start = await provider.start(REDIRECT)
    code = idp.authorize(
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_challenge=code_challenge(start.code_verifier),
        **claims,
    )
    return OAuthProof(
        code=code,
        redirect_uri=REDIRECT,
        nonce=start.nonce,
        code_verifier=start.code_verifier,
    )


async def login(
    auth: Auth[GroupMember],
    idp: LocalOIDC,
    provider: OIDC,
    groups: list[str] | None = None,
    **claims: Any,
) -> GroupMember:
    extra = {} if groups is None else {"groups": groups}
    proof = await proof_for(idp, provider, extra=extra, **claims)
    issued = await auth.login_with("fake", proof)
    assert issued is not None
    found = await GroupMember.find_one({"company": None})
    assert found is not None
    return found


# -- provider-level RoleSync extraction ----------------------------------------


async def test_the_identity_carries_the_role_sync(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server)
    proof = await proof_for(idp, provider, extra={"groups": ["eng", "x"]})
    identity = await provider.identify(proof)
    assert identity.role_sync == RoleSync(
        managed=frozenset({"admin", "dev"}), granted=frozenset({"dev"})
    )


async def test_without_a_map_there_is_no_role_sync(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server, group_roles=None)
    proof = await proof_for(idp, provider, extra={"groups": ["admins"]})
    assert (await provider.identify(proof)).role_sync is None


async def test_a_custom_claim_name(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server, groups_claim="roles")
    proof = await proof_for(
        idp, provider, extra={"roles": ["eng"], "groups": ["admins"]}
    )
    identity = await provider.identify(proof)
    assert identity.role_sync is not None
    assert identity.role_sync.granted == frozenset({"dev"})


async def test_an_overage_stops_the_login(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server)
    proof = await proof_for(
        idp, provider, extra={"_claim_names": {"groups": "src1"}}
    )
    with pytest.raises(OAuthError, match="more groups than") as caught:
        await provider.identify(proof)
    assert caught.value.beanie_code == "provider_error"


def test_a_bad_map_is_refused_at_setup() -> None:
    with pytest.raises(OAuthSetupError, match="group_roles"):
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            group_roles={},
        )


def test_a_claim_name_without_a_map_is_refused() -> None:
    with pytest.raises(OAuthSetupError, match="group_roles") as caught:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            group_roles=None,
            groups_claim="roles",
        )
    assert caught.value.beanie_hint is not None
    assert "group_roles" in caught.value.beanie_hint


def test_an_empty_groups_claim_is_refused_at_setup() -> None:
    with pytest.raises(OAuthSetupError, match="groups_claim") as caught:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            group_roles=MAP,
            groups_claim="",
        )
    assert caught.value.beanie_hint is not None
    assert "groups_claim" in caught.value.beanie_hint


def test_keep_last_administrator_without_group_roles_is_refused() -> None:
    with pytest.raises(OAuthSetupError, match="group_roles") as caught:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            group_roles=None,
            keep_last_administrator=True,
        )
    assert caught.value.beanie_hint is not None
    assert "group_roles" in caught.value.beanie_hint


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_non_bool_keep_last_administrator_is_refused(bad: object) -> None:
    with pytest.raises(
        OAuthSetupError, match="keep_last_administrator"
    ) as caught:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="client-1",
            client_secret="secret-1",
            group_roles=MAP,
            keep_last_administrator=cast(Any, bad),
        )
    assert caught.value.beanie_hint is not None
    assert "keep_last_administrator" in caught.value.beanie_hint


async def test_oidc_keep_last_administrator_defaults_to_false(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server)
    assert provider.keep_last_administrator is False
    proof = await proof_for(idp, provider, extra={"groups": ["admins"]})
    identity = await provider.identify(proof)
    assert identity.role_sync == RoleSync(
        managed=frozenset({"admin", "dev"}),
        granted=frozenset({"admin"}),
        keep_last_administrator=False,
    )


async def test_oidc_forwards_keep_last_administrator_to_role_sync(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    provider = grouped(oidc_server, keep_last_administrator=True)
    assert provider.keep_last_administrator is True

    proof_with_groups = await proof_for(
        idp, provider, extra={"groups": ["eng"]}
    )
    identity_with_groups = await provider.identify(proof_with_groups)
    assert identity_with_groups.role_sync == RoleSync(
        managed=frozenset({"admin", "dev"}),
        granted=frozenset({"dev"}),
        keep_last_administrator=True,
    )

    proof_missing_claim = await proof_for(idp, provider, extra={})
    identity_missing_claim = await provider.identify(proof_missing_claim)
    assert identity_missing_claim.role_sync == RoleSync(
        managed=frozenset({"admin", "dev"}),
        granted=frozenset(),
        keep_last_administrator=True,
    )


# -- Auth role synchronization at login ----------------------------------------


@pytest.fixture
async def auth(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> AsyncIterator[Auth[GroupMember]]:
    clock = MovableClock()
    provider = grouped(oidc_server)
    async with init(GroupMember, GroupIdentifier, GroupToken, GroupSocial):
        yield build_auth(provider, clock)


async def test_a_new_user_gets_the_roles_of_the_groups(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    user = await login(auth, idp, provider, ["eng", "admins"])
    assert sorted(user.roles) == ["admin", "dev"]


async def test_a_removed_group_lowers_the_roles_at_the_next_login(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["eng", "admins"])
    await GroupMember(roles=[ADMINISTRATOR.name], company="other").insert()
    user = await login(auth, idp, provider, ["eng"])
    assert user.roles == ["dev"]


async def test_a_missing_claim_removes_every_managed_role(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["eng"])
    user = await login(auth, idp, provider, None)
    assert user.roles == []


async def test_a_role_set_by_hand_is_never_touched(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["eng"])
    await first.set({"roles": ["editor", "dev"]})
    user = await login(auth, idp, provider, [])
    assert user.roles == ["editor"]


async def test_a_role_named_like_a_managed_one_is_managed(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["eng"])
    await first.set({"roles": ["dev", "editor"]})
    user = await login(auth, idp, provider, [])
    assert user.roles == ["editor"]


async def test_an_unknown_group_changes_nothing(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["eng"])
    await first.set({"roles": ["editor", "dev"]})
    user = await login(auth, idp, provider, ["eng", "lunch"])
    assert user.roles == ["editor", "dev"]


async def test_group_names_that_differ_by_case_do_not_match(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    user = await login(auth, idp, provider, ["Admins", "ENG"])
    assert user.roles == []


async def take_admin_away(
    auth: Auth[GroupMember], *, keep_last_administrator: bool
) -> GroupMember | None:
    """The groups of the person no longer give the administrator role."""
    account = await GroupSocial.find_one()
    assert account is not None
    return await auth.resolve_identity(
        ProviderIdentity(
            provider=account.provider,
            subject=account.subject,
            role_sync=RoleSync(
                managed=frozenset({ADMINISTRATOR.name}),
                granted=frozenset(),
                keep_last_administrator=keep_last_administrator,
            ),
        )
    )


async def test_a_sync_takes_the_administrator_role_from_the_only_one(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    user = await login(auth, idp, provider, [])
    assert user.roles == []


async def test_the_last_administrator_keeps_the_role_when_asked(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    user = await take_admin_away(auth, keep_last_administrator=True)
    assert user is not None
    assert user.roles == ["admin"]


def auth_log_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "beanie.auth"
        or record.name.startswith("beanie.auth.")
    ]


async def test_keeping_the_last_administrator_is_logged(
    auth: Auth[GroupMember], idp: LocalOIDC, caplog: pytest.LogCaptureFixture
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["admins"])
    caplog.clear()
    with caplog.at_level("WARNING", logger="beanie.auth"):
        await take_admin_away(auth, keep_last_administrator=True)
    assert auth_log_messages(caplog) == [
        f"the groups of user {first.id} no longer give the administrator "
        "role, kept because this is the last administrator"
    ]


async def test_nothing_is_logged_when_the_role_goes(
    auth: Auth[GroupMember], idp: LocalOIDC, caplog: pytest.LogCaptureFixture
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    other = await GroupMember(
        roles=[ADMINISTRATOR.name], company="other", password_hash="x"
    ).insert()
    await GroupIdentifier(
        user_id=other.id, kind="email", value="other@example.com"
    ).insert()
    caplog.clear()
    with caplog.at_level("WARNING", logger="beanie.auth"):
        user = await take_admin_away(auth, keep_last_administrator=True)
    assert user is not None
    assert user.roles == []
    assert auth_log_messages(caplog) == []


async def test_an_administrator_who_cannot_sign_in_does_not_count(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    await GroupMember(roles=["admin"], company="no way in").insert()
    await GroupMember(
        roles=["admin"], is_active=False, company="x", password_hash="x"
    ).insert()
    user = await take_admin_away(auth, keep_last_administrator=True)
    assert user is not None
    assert user.roles == ["admin"]


async def test_an_administrator_with_a_password_counts(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    other = await GroupMember(
        roles=["admin"], company="other", password_hash="x"
    ).insert()
    await GroupIdentifier(
        user_id=other.id, kind="email", value="other-pw@example.com"
    ).insert()
    user = await take_admin_away(auth, keep_last_administrator=True)
    assert user is not None
    assert user.roles == []


async def test_an_administrator_with_a_linked_identity_counts(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    await login(auth, idp, provider, ["admins"])
    other = await GroupMember(roles=["admin"], company="other").insert()
    await GroupSocial(
        provider="fake", subject="other-subject", user_id=other.id
    ).insert()
    user = await take_admin_away(auth, keep_last_administrator=True)
    assert user is not None
    assert user.roles == []


async def test_oidc_keep_last_administrator_keeps_sole_admin_and_logs(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    caplog: pytest.LogCaptureFixture,
) -> None:
    idp, _ = oidc_server
    clock = MovableClock()
    provider = grouped(oidc_server, keep_last_administrator=True)
    async with init(GroupMember, GroupIdentifier, GroupToken, GroupSocial):
        guarded_auth = build_auth(provider, clock)
        first = await login(guarded_auth, idp, provider, ["admins", "eng"])
        assert sorted(first.roles) == ["admin", "dev"]

        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            after_empty = await login(guarded_auth, idp, provider, [])
        assert after_empty.roles == ["admin"]
        assert auth_log_messages(caplog) == [
            f"the groups of user {first.id} no longer give the administrator "
            "role, kept because this is the last administrator"
        ]

        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            after_missing = await login(guarded_auth, idp, provider, None)
        assert after_missing.roles == ["admin"]
        assert auth_log_messages(caplog) == [
            f"the groups of user {first.id} no longer give the administrator "
            "role, kept because this is the last administrator"
        ]


async def test_oidc_keep_last_administrator_drops_when_another_admin_can_sign_in(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
    caplog: pytest.LogCaptureFixture,
) -> None:
    idp, _ = oidc_server
    clock = MovableClock()
    provider = grouped(oidc_server, keep_last_administrator=True)
    async with init(GroupMember, GroupIdentifier, GroupToken, GroupSocial):
        guarded_auth = build_auth(provider, clock)
        first = await login(guarded_auth, idp, provider, ["admins"])
        assert first.roles == ["admin"]
        other = await GroupMember(
            roles=[ADMINISTRATOR.name], company="other", password_hash="x"
        ).insert()
        await GroupIdentifier(
            user_id=other.id, kind="email", value="other-oidc@example.com"
        ).insert()

        caplog.clear()
        with caplog.at_level("WARNING", logger="beanie.auth"):
            user = await login(guarded_auth, idp, provider, [])
        assert user.roles == []
        assert auth_log_messages(caplog) == []


async def test_a_login_without_a_map_leaves_roles_alone(
    oidc_server: tuple[LocalOIDC, LoopbackRoutingTransport],
) -> None:
    idp, _ = oidc_server
    clock = MovableClock()
    provider = grouped(oidc_server, group_roles=None)
    async with init(GroupMember, GroupIdentifier, GroupToken, GroupSocial):
        unmapped_auth = build_auth(provider, clock)
        first = await login(unmapped_auth, idp, provider, ["eng"])
        await first.set({"roles": ["dev"]})
        user = await login(unmapped_auth, idp, provider, [])
        assert user.roles == ["dev"]


async def test_an_overage_refuses_the_login_and_changes_nothing(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["eng"])
    proof = await proof_for(
        idp, provider, extra={"_claim_names": {"groups": "s"}}
    )
    with pytest.raises(OAuthError) as caught:
        await auth.login_with("fake", proof)
    assert caught.value.beanie_code == "provider_error"
    assert "more groups than" in str(caught.value)
    refreshed = await GroupMember.get(first.id)
    assert refreshed is not None
    assert refreshed.roles == ["dev"]


async def test_an_inactive_user_is_not_synced(
    auth: Auth[GroupMember], idp: LocalOIDC
) -> None:
    provider = auth.authenticators[0]
    assert isinstance(provider, OIDC)
    first = await login(auth, idp, provider, ["eng"])
    await first.set({"is_active": False})
    proof = await proof_for(idp, provider, extra={"groups": ["admins"]})
    assert await auth.login_with("fake", proof) is None
    refreshed = await GroupMember.get(first.id)
    assert refreshed is not None
    assert refreshed.roles == ["dev"]
