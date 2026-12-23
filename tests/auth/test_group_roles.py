"""External JWT group-to-role mapping: managed roles, claim validation, Entra overage, and size limits."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2
import pytest
from joserfc import jws
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    Role,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.external import Create, ExternalJWTStrategy, JWKSCache
from beanie.auth.keys import KeyRing, SigningKey
from beanie.exceptions import JWTSetupError
from tests.support.database import init

pytestmark = pytest.mark.feature

START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)
ISSUER = "https://idp.example.test/"
AUDIENCE = "beanie-api"
DEV = Role(name="dev", rights={Right.READ})
OPS = Role(name="ops", rights={Right.READ})
LEAD = Role(name="lead", rights={Right.EDIT})
MAP = {"leads": LEAD, "eng": DEV}
ADMIN_MAP = {"admins": ADMINISTRATOR, "eng": DEV}


class Account(User):
    pass


class AccountIdentifier(Identifier):
    pass


class AccountToken(Token):
    pass


class AccountSocial(SocialAccount):
    pass


def sign_token(key: SigningKey, claims: dict[str, object]) -> str:
    body = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "exp": int((START + timedelta(minutes=10)).timestamp()),
        "iat": int(START.timestamp()),
        **claims,
    }
    return jws.serialize_compact(
        {"alg": key.alg, "kid": key.kid, "typ": "at+jwt"},
        json.dumps(body).encode(),
        key.key,
    )


def build_auth(
    key: SigningKey,
    *,
    group_roles: dict[str, Role] = MAP,
    groups_claim: str | None = None,
    keep_last_administrator: bool | None = None,
) -> Auth[Account]:
    jwks_doc = KeyRing(key).jwks()
    jwks_app = Starlette(
        routes=[Route("/jwks.json", lambda request: JSONResponse(jwks_doc))]
    )
    cache = JWKSCache(
        "https://idp.example.test/jwks.json",
        transport=httpx2.ASGITransport(app=jwks_app),
    )
    create_kwargs: dict[str, Any] = {
        "provider": "idp",
        "policy": LinkPolicy(create=True),
        "group_roles": group_roles,
        "groups_claim": groups_claim,
    }
    if keep_last_administrator is not None:
        create_kwargs["keep_last_administrator"] = keep_last_administrator
    strategy = ExternalJWTStrategy(
        cache,
        issuer=ISSUER,
        audience=AUDIENCE,
        algorithms=(key.alg,),
        user=Create(**create_kwargs),
        _clock=lambda: START,
    )
    return Auth(
        user_model=Account,
        identifier_model=AccountIdentifier,
        token_model=AccountToken,
        social=SocialSettings(social_model=AccountSocial),
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=lambda: START,
        tokens=TokenSettings(
            backends=[Backend(BearerTransport(), strategy)],
        ),
        mfa=MFARealm.disabled(),
    )


async def identify_claims(
    claims: dict[str, object],
    *,
    group_roles: dict[str, Role] = MAP,
    groups_claim: str | None = None,
    initial_roles: list[str] | None = None,
):
    key = SigningKey.generate("ES256", kid="k1")
    auth = build_auth(key, group_roles=group_roles, groups_claim=groups_claim)
    async with init(*auth.models):
        if initial_roles is not None:
            first_token = sign_token(key, {"groups": ["leads"]})
            first = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {first_token}"})
            )
            assert first.principal is not None
            await first.principal.user.set({Account.roles: initial_roles})
        token = sign_token(key, claims)
        return await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {token}"})
        )


async def test_listed_groups_give_their_roles() -> None:
    identified = await identify_claims({"groups": ["eng", "leads"]})
    assert identified.principal is not None
    assert set(identified.principal.user.roles) == {"lead", "dev"}


async def test_a_group_that_is_not_in_the_map_gives_nothing() -> None:
    identified = await identify_claims({"groups": ["eng", "lunch"]})
    assert identified.principal is not None
    assert identified.principal.user.roles == ["dev"]


async def test_a_missing_claim_revokes_managed_roles_and_keeps_unmanaged() -> (
    None
):
    identified = await identify_claims(
        {}, initial_roles=["lead", "dev", "local-only"]
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["local-only"]


async def test_an_empty_list_grants_no_managed_roles() -> None:
    identified = await identify_claims(
        {"groups": []}, initial_roles=["lead", "local-only"]
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["local-only"]


async def test_group_names_are_compared_exactly() -> None:
    identified = await identify_claims(
        {"groups": ["Admins", " admins", "ADMINS"]}
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == []


async def test_two_groups_may_give_the_same_role() -> None:
    identified = await identify_claims(
        {"groups": ["b"]}, group_roles={"a": OPS, "b": OPS}
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["ops"]


async def test_the_claim_name_is_the_one_given() -> None:
    identified = await identify_claims(
        {"cognito:groups": ["eng"], "groups": ["admins"]},
        groups_claim="cognito:groups",
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["dev"]


@pytest.mark.parametrize(
    "value", ["eng", {"eng": True}, 5, None, True, ["eng", 5], [["eng"]]]
)
async def test_a_claim_that_is_not_a_list_of_text_is_refused(
    value: object,
) -> None:
    identified = await identify_claims({"groups": value})
    assert identified.principal is None


async def test_the_entra_overage_marker_is_refused() -> None:
    claims = {
        "_claim_names": {"groups": "src1"},
        "_claim_sources": {"src1": {"endpoint": "https://graph.example/x"}},
    }
    identified = await identify_claims(claims)
    assert identified.principal is None


async def test_the_overage_marker_of_another_claim_is_not_ours() -> None:
    identified = await identify_claims(
        {"_claim_names": {"other": "src1"}, "groups": ["eng"]}
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["dev"]


async def test_the_marker_beats_a_partial_list() -> None:
    identified = await identify_claims(
        {"groups": ["eng"], "_claim_names": {"groups": "src1"}}
    )
    assert identified.principal is None


async def test_a_malformed_marker_is_not_an_overage() -> None:
    identified = await identify_claims(
        {"_claim_names": "x", "groups": ["eng"]}
    )
    assert identified.principal is not None
    assert identified.principal.user.roles == ["dev"]


async def test_too_many_groups_is_refused() -> None:
    many = [f"g{i}" for i in range(501)]
    identified = await identify_claims({"groups": many})
    assert identified.principal is None


async def test_500_groups_are_fine() -> None:
    many = [f"g{i}" for i in range(500)]
    identified = await identify_claims({"groups": many})
    assert identified.principal is not None
    assert identified.principal.user.roles == []


async def test_a_very_long_group_name_is_refused() -> None:
    identified = await identify_claims({"groups": ["x" * 257]})
    assert identified.principal is None


@pytest.mark.parametrize(
    "mapping",
    [{}, {"a": ""}, {"": "a"}, {"a": 1}, {1: "a"}, ["a"], "a"],
)
def test_a_bad_map_is_refused(mapping: object) -> None:
    with pytest.raises(JWTSetupError, match="group_roles") as caught:
        Create(provider="idp", group_roles=cast(Any, mapping))
    assert caught.value.beanie_hint is not None
    assert "group_roles" in caught.value.beanie_hint


@pytest.mark.parametrize("claim", ["", 5])
def test_a_bad_claim_name_is_refused(claim: object) -> None:
    with pytest.raises(JWTSetupError, match="groups_claim") as caught:
        Create(provider="idp", group_roles=MAP, groups_claim=cast(Any, claim))
    assert caught.value.beanie_hint is not None
    assert "groups_claim" in caught.value.beanie_hint


async def test_create_keep_last_administrator_defaults_to_false() -> None:
    mapping = Create(provider="idp", group_roles=ADMIN_MAP)
    assert mapping.keep_last_administrator is False

    key = SigningKey.generate("ES256", kid="k1")
    auth = build_auth(key, group_roles=ADMIN_MAP)
    async with init(*auth.models):
        grant_token = sign_token(key, {"groups": ["admins"]})
        first = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {grant_token}"})
        )
        assert first.principal is not None
        assert first.principal.user.roles == ["admin"]

        drop_token = sign_token(key, {"groups": []})
        second = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {drop_token}"})
        )
        assert second.principal is not None
        assert second.principal.user.roles == []


async def test_create_keep_last_administrator_keeps_sole_admin_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    key = SigningKey.generate("ES256", kid="k1")
    auth = build_auth(key, group_roles=ADMIN_MAP, keep_last_administrator=True)
    async with init(*auth.models):
        grant_token = sign_token(key, {"groups": ["admins", "eng"]})
        first = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {grant_token}"})
        )
        assert first.principal is not None
        assert sorted(first.principal.user.roles) == ["admin", "dev"]

        drop_token = sign_token(key, {"groups": []})
        with caplog.at_level("WARNING", logger="beanie.auth"):
            after_empty = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {drop_token}"})
            )
        assert after_empty.principal is not None
        assert after_empty.principal.user.roles == ["admin"]
        assert [r.getMessage() for r in caplog.records] == [
            f"the groups of user {first.principal.user.id} no longer give "
            "the administrator role, kept because this is the last "
            "administrator"
        ]

        caplog.clear()
        missing_token = sign_token(key, {})
        with caplog.at_level("WARNING", logger="beanie.auth"):
            after_missing = await auth.identify(
                RequestInfo(
                    headers={"authorization": f"Bearer {missing_token}"}
                )
            )
        assert after_missing.principal is not None
        assert after_missing.principal.user.roles == ["admin"]
        assert [r.getMessage() for r in caplog.records] == [
            f"the groups of user {first.principal.user.id} no longer give "
            "the administrator role, kept because this is the last "
            "administrator"
        ]


async def test_create_keep_last_administrator_drops_when_another_admin_can_sign_in(
    caplog: pytest.LogCaptureFixture,
) -> None:
    key = SigningKey.generate("ES256", kid="k1")
    auth = build_auth(key, group_roles=ADMIN_MAP, keep_last_administrator=True)
    async with init(*auth.models):
        grant_token = sign_token(key, {"groups": ["admins"]})
        first = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {grant_token}"})
        )
        assert first.principal is not None
        assert first.principal.user.roles == ["admin"]
        other = await Account(
            roles=[ADMINISTRATOR.name], password_hash="x"
        ).insert()
        await AccountIdentifier(
            user_id=other.id, kind="email", value="other@example.com"
        ).insert()

        drop_token = sign_token(key, {"groups": []})
        with caplog.at_level("WARNING", logger="beanie.auth"):
            second = await auth.identify(
                RequestInfo(headers={"authorization": f"Bearer {drop_token}"})
            )
        assert second.principal is not None
        assert second.principal.user.roles == []
        assert caplog.records == []


def test_create_keep_last_administrator_without_group_roles_is_refused() -> (
    None
):
    with pytest.raises(JWTSetupError, match="group_roles") as caught:
        Create(provider="idp", keep_last_administrator=True)
    assert caught.value.beanie_hint is not None
    assert "group_roles" in caught.value.beanie_hint


def test_create_model_validate_refuses_keep_last_administrator_without_group_roles() -> (
    None
):
    with pytest.raises(
        ValidationError, match="keep_last_administrator needs group_roles"
    ):
        Create.model_validate(
            {"provider": "idp", "keep_last_administrator": True}
        )


def test_create_non_bool_keep_last_administrator_raises_validation_error() -> (
    None
):
    with pytest.raises(ValidationError) as caught:
        Create(
            provider="idp",
            group_roles=ADMIN_MAP,
            keep_last_administrator=cast(Any, "not-a-bool"),
        )
    errors = caught.value.errors()
    assert len(errors) == 1
    assert errors[0]["loc"] == ("keep_last_administrator",)
    assert errors[0]["type"] == "bool_parsing"
