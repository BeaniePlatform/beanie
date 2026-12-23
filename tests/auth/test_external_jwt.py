"""External JWT verification, user mapping, scopes, algorithms, and RFC checks."""

import hashlib
import hmac
import json
import time
import warnings
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, cast

import httpx2
import pytest
from fastapi import Depends, FastAPI
from joserfc import jws
from joserfc.errors import SecurityWarning
from joserfc.jwk import ECKey, OKPKey, RSAKey

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    BearerTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RequestInfo,
    RightsSettings,
    Role,
    SocialAccount,
    SocialSettings,
    Token,
    TokenLimit,
    TokenSettings,
    User,
)
from beanie.auth.external import (
    Create,
    ExternalJWTStrategy,
    JWKSCache,
    Lookup,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import JWTSetupError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import (
    EXTERNAL_AUDIENCE,
    EXTERNAL_ISSUER,
    EXTERNAL_PROVIDER,
    HUGE_TIME,
    LocalIdP,
    ProviderClock,
    answer,
    b64,
    by_hand,
    serve_idp,
    serve_jwks,
    served_oidc_pair,
    sign_rs256_raw,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
HTTPS_JWKS_URL = "https://idp.example.test/.well-known/jwks.json"


class ExternalMember(User):
    pass


class ExternalIdentifier(Identifier):
    pass


class ExternalToken(Token):
    pass


class ExternalSocial(SocialAccount):
    pass


def bearer(token: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {token}"})


def make_auth(
    strategy: ExternalJWTStrategy, *, with_roles: bool = False
) -> Auth[ExternalMember]:
    rights = (
        RightsSettings(
            roles=[Role(name="editor", rights={Right.READ, Right.EDIT})]
        )
        if with_roles
        else RightsSettings()
    )
    return Auth(
        user_model=ExternalMember,
        identifier_model=ExternalIdentifier,
        token_model=ExternalToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=ExternalSocial),
        rights=rights,
        tokens=TokenSettings(backends=[Backend(BearerTransport(), strategy)]),
        mfa=MFARealm.disabled(),
    )


async def link_member(
    auth: Auth[ExternalMember], subject: str = "idp-user-1", **fields: Any
) -> ExternalMember:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    await auth.link_account(
        user,
        ProviderIdentity(
            provider=EXTERNAL_PROVIDER, subject=subject, **fields
        ),
    )
    return user


# -- config validation (no network or database) -----------------------------------------


@pytest.mark.parametrize(
    "field,invalid,example",
    [
        pytest.param("issuer", b"idp", "issuer=", id="issuer"),
        pytest.param("audience", ["api", "web"], "audience=", id="audience"),
        pytest.param("provider", 5, "provider", id="provider"),
        pytest.param("typ", (1,), "typ=", id="typ"),
        pytest.param("leeway", 60, "timedelta", id="leeway"),
    ],
)
def test_external_jwt_rejects_wrong_config_types(
    field: str, invalid: object, example: str
) -> None:
    config: dict[str, Any] = {
        "issuer": EXTERNAL_ISSUER,
        "audience": EXTERNAL_AUDIENCE,
        "provider": EXTERNAL_PROVIDER,
    }
    config[field] = invalid
    with pytest.raises(JWTSetupError, match=field) as caught:
        ExternalJWTStrategy.from_url(HTTPS_JWKS_URL, **config)
    assert caught.value.beanie_hint is not None
    assert example in caught.value.beanie_hint


@pytest.mark.parametrize("mapping", [Lookup, Create])
def test_provider_mapping_validates_provider_name(
    mapping: type[Lookup] | type[Create],
) -> None:
    for bad in (5, "", "x" * 41):
        with pytest.raises(JWTSetupError, match="provider") as caught:
            mapping(cast(Any, bad))
        assert "1 to 40 characters" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "Lookup('idp')" in caught.value.beanie_hint
    assert mapping("x" * 40).provider == "x" * 40


def test_external_strategy_and_cache_setup_validation() -> None:
    for bad_url in (
        "http://idp.example.test/jwks",
        "ftp://x/y",
        "",
        "idp/jwks",
    ):
        with pytest.raises(JWTSetupError, match="https") as err:
            JWKSCache(bad_url)
        assert "https address" in str(err.value)
        assert err.value.beanie_hint is not None
        assert "https" in err.value.beanie_hint.lower()

    with pytest.raises(JWTSetupError, match="ttl") as ttl_err:
        JWKSCache(
            HTTPS_JWKS_URL,
            min_ttl=timedelta(hours=2),
            max_ttl=timedelta(hours=1),
        )
    assert "min_ttl cannot be longer than max_ttl" in str(ttl_err.value)
    assert ttl_err.value.beanie_hint is not None
    assert "max_ttl" in ttl_err.value.beanie_hint

    cache = JWKSCache(HTTPS_JWKS_URL)
    with pytest.raises(JWTSetupError, match="issuer") as iss_err:
        ExternalJWTStrategy(
            jwks=cache,
            issuer="",
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
        )
    assert "non-empty text" in str(iss_err.value)
    assert iss_err.value.beanie_hint is not None
    assert "issuer=" in iss_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="audience") as aud_err:
        ExternalJWTStrategy(
            jwks=cache,
            issuer=EXTERNAL_ISSUER,
            audience="",
            user=Lookup(EXTERNAL_PROVIDER),
        )
    assert "non-empty text" in str(aud_err.value)
    assert aud_err.value.beanie_hint is not None
    assert "audience=" in aud_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="user=Lookup") as user_err:
        ExternalJWTStrategy(
            jwks=cache, issuer=EXTERNAL_ISSUER, audience=EXTERNAL_AUDIENCE
        )
    assert "provider=" in str(user_err.value)
    assert user_err.value.beanie_hint is not None
    assert "Lookup" in user_err.value.beanie_hint

    for bad_alg in ("HS256", "none", "HS512"):
        with pytest.raises(JWTSetupError, match="algorithm") as alg_err:
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
                algorithms=(bad_alg,),
            )
        assert bad_alg in str(alg_err.value)
        assert alg_err.value.beanie_hint is not None
        assert "algorithms" in alg_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="algorithm") as empty_alg_err:
        ExternalJWTStrategy(
            jwks=cache,
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
            algorithms=(),
        )
    assert "RS256" in str(empty_alg_err.value)
    assert empty_alg_err.value.beanie_hint is not None
    assert "algorithms" in empty_alg_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="leeway") as leeway_err:
        ExternalJWTStrategy(
            jwks=cache,
            issuer=EXTERNAL_ISSUER,
            audience=EXTERNAL_AUDIENCE,
            user=Lookup(EXTERNAL_PROVIDER),
            leeway=timedelta(hours=1),
        )
    assert "0 to 5 minutes" in str(leeway_err.value)
    assert leeway_err.value.beanie_hint is not None
    assert "timedelta" in leeway_err.value.beanie_hint

    for bad_typ in ((), None):
        with pytest.raises(JWTSetupError, match="typ") as typ_err:
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
                typ=cast(Any, bad_typ),
            )
        assert "non-empty sequence" in str(typ_err.value)
        assert typ_err.value.beanie_hint is not None
        assert "typ=" in typ_err.value.beanie_hint

    for bad_scopes in ("post:read", (1,)):
        with pytest.raises(JWTSetupError, match="scopes") as scopes_err:
            ExternalJWTStrategy(
                jwks=cache,
                issuer=EXTERNAL_ISSUER,
                audience=EXTERNAL_AUDIENCE,
                user=Lookup(EXTERNAL_PROVIDER),
                scopes=cast(Any, bad_scopes),
            )
        assert "scopes=" in str(scopes_err.value)
        assert scopes_err.value.beanie_hint is not None
        assert "scopes" in scopes_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="group_roles") as map_err:
        Create(EXTERNAL_PROVIDER, group_roles={})
    assert "Role object" in str(map_err.value)
    assert map_err.value.beanie_hint is not None
    assert "group_roles" in map_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="group_roles") as claim_err:
        Create(EXTERNAL_PROVIDER, groups_claim="roles")
    assert "groups_claim" in str(claim_err.value)
    assert claim_err.value.beanie_hint is not None
    assert "group_roles" in claim_err.value.beanie_hint

    built = ExternalJWTStrategy.from_url(
        HTTPS_JWKS_URL,
        issuer=EXTERNAL_ISSUER,
        audience=EXTERNAL_AUDIENCE,
        user=Lookup(EXTERNAL_PROVIDER),
    )
    assert isinstance(built.jwks, JWKSCache)
    assert built.jwks.url == HTTPS_JWKS_URL


# -- Lookup and Create user mapping -----------------------------------------------------


async def test_lookup_finds_linked_user_and_isolates_provider_and_active_state(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (_url, _tr, cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            # stranger is not created
            assert (
                await auth.identify(bearer(idp.token(sub="stranger")))
            ).principal is None
            assert await ExternalMember.count() == 0

            user = await link_member(auth)
            found = await auth.identify(bearer(idp.token()))
            assert found.principal is not None
            assert found.principal.user.id == user.id
            assert found.principal.method == "external"

            # different provider name keeps accounts apart
            other_auth = make_auth(
                ExternalJWTStrategy(
                    jwks=cache,
                    issuer=EXTERNAL_ISSUER,
                    audience=EXTERNAL_AUDIENCE,
                    user=Lookup("another"),
                    _clock=clock.now,
                )
            )
            assert (
                await other_auth.identify(bearer(idp.token()))
            ).principal is None

            # inactive user is refused
            await user.set({ExternalMember.is_active: False})
            assert (await auth.identify(bearer(idp.token()))).principal is None


async def test_create_registers_links_verified_email_and_syncs_group_roles(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    group_map = {
        "leads": Role(name="lead", rights={Right.EDIT}),
        "eng": Role(name="dev", rights={Right.READ}),
    }
    async with serve_idp(
        tmp_path,
        idp,
        clock,
        user=Create(
            EXTERNAL_PROVIDER,
            policy=LinkPolicy(create=True, link_by_email=True),
            group_roles=group_map,
        ),
    ) as (_url, _tr, cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            first = (
                await auth.identify(bearer(idp.token(groups=["eng", "leads"])))
            ).principal
            assert first is not None
            assert set(first.user.roles) == {"dev", "lead"}
            assert await ExternalMember.count() == 1

            # roles follow token on subsequent requests and drop when absent
            narrowed = (
                await auth.identify(bearer(idp.token(groups=["eng"])))
            ).principal
            assert narrowed is not None
            assert narrowed.user.id == first.user.id
            assert narrowed.user.roles == ["dev"]

            cleared = (await auth.identify(bearer(idp.token()))).principal
            assert cleared is not None
            assert cleared.user.roles == []

            # overage and wrong-shaped groups fail closed
            overage = idp.token(
                sub="overage-user", _claim_names={"groups": "src1"}
            )
            assert (await auth.identify(bearer(overage))).principal is None
            assert (
                await auth.identify(bearer(idp.token(groups="eng")))
            ).principal is None

            # custom groups_claim name
            custom_auth = make_auth(
                ExternalJWTStrategy(
                    jwks=cache,
                    issuer=EXTERNAL_ISSUER,
                    audience=EXTERNAL_AUDIENCE,
                    user=Create(
                        EXTERNAL_PROVIDER,
                        policy=LinkPolicy(create=True, link_by_email=True),
                        group_roles=group_map,
                        groups_claim="roles",
                    ),
                    _clock=clock.now,
                )
            )
            custom = (
                await custom_auth.identify(
                    bearer(idp.token(roles=["eng"], groups=["admins"]))
                )
            ).principal
            assert custom is not None
            assert custom.user.roles == ["dev"]

            # Create with LinkPolicy(create=False) refuses new user
            no_create = make_auth(
                ExternalJWTStrategy(
                    jwks=cache,
                    issuer=EXTERNAL_ISSUER,
                    audience=EXTERNAL_AUDIENCE,
                    user=Create(
                        EXTERNAL_PROVIDER, policy=LinkPolicy(create=False)
                    ),
                    _clock=clock.now,
                )
            )
            assert (
                await no_create.identify(
                    bearer(idp.token(sub="nobody", email="nobody@example.com"))
                )
            ).principal is None


async def test_create_links_only_verified_email_and_refuses_unverified_conflict(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(
        tmp_path,
        idp,
        clock,
        user=Create(
            EXTERNAL_PROVIDER,
            policy=LinkPolicy(create=True, link_by_email=True),
        ),
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            local = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            # unverified local account refuses conflict
            assert (await auth.identify(bearer(idp.token()))).principal is None
            assert await ExternalSocial.find_all().count() == 0

            # verify local email
            row = await ExternalIdentifier.find_one(
                {"value": "ann@example.com"}
            )
            assert row is not None
            await row.set({"verified_at": clock.now()})

            # unverified email from IdP creates separate user
            unverified = idp.token(email_verified=False, sub="other-sub")
            made = (await auth.identify(bearer(unverified))).principal
            assert made is not None
            assert made.user.id != local.id

            # verified email from IdP links to existing local account
            verified = idp.token(email_verified=True, sub="third-sub")
            linked = (await auth.identify(bearer(verified))).principal
            assert linked is not None
            assert linked.user.id == local.id


async def test_create_with_default_policy_declines_provisioning(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(
        tmp_path, idp, clock, user=Create(EXTERNAL_PROVIDER)
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            assert (await auth.identify(bearer(idp.token()))).principal is None
            assert await ExternalMember.find_all().count() == 0
            assert await ExternalIdentifier.find_all().count() == 0
            assert await ExternalSocial.find_all().count() == 0


# -- scopes and FastAPI route enforcement -----------------------------------------------


async def test_scopes_parsing_fallback_and_fastapi_route_enforcement(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (_url, _tr, cache, strategy):
        auth = make_auth(strategy, with_roles=True)
        async with init(*auth.models):
            user = await link_member(auth)
            user.roles = ["editor"]
            await user.save()

            # no scope claim -> empty limit -> 403 even for editor
            no_scope = (await auth.identify(bearer(idp.token()))).principal
            assert no_scope is not None
            assert no_scope.limit == TokenLimit(mode=Mode.FULL, rights=set())
            assert auth.can(no_scope, Right.READ) is False

            # scope claim & scp claim (list and text)
            assert (
                await auth.identify(bearer(idp.token(scope="read aggregate")))
            ).principal.limit == TokenLimit(
                mode=Mode.FULL, rights={Right.READ, Right.QUERY}
            )
            assert (
                await auth.identify(
                    bearer(idp.token(scp=["read", "aggregate"]))
                )
            ).principal.limit == TokenLimit(
                mode=Mode.FULL, rights={Right.READ, Right.QUERY}
            )
            assert (
                await auth.identify(bearer(idp.token(scp="read aggregate")))
            ).principal.limit == TokenLimit(
                mode=Mode.FULL, rights={Right.READ, Right.QUERY}
            )

            # malformed scope -> empty, does not fall back to scp
            for bad_scope in (
                {"scope": 5},
                {"scope": {"a": 1}},
                {"scope": None},
                {"scp": [1, 2]},
                {"scope": True},
                {"scope": 5, "scp": "read aggregate"},
                {"scope": ""},
            ):
                p = (
                    await auth.identify(bearer(idp.token(**bad_scope)))
                ).principal
                assert p is not None
                assert p.limit == TokenLimit(mode=Mode.FULL, rights=set())

            # FastAPI route 403 without scope, 200 with scope or configured default
            def build_app(target_auth: Auth[ExternalMember]) -> FastAPI:
                fa = FastAPIAuth(target_auth)
                can_edit = fa.require(Right.EDIT)
                app = FastAPI()
                add_beanie_error_handlers(app)

                @app.post("/posts")
                async def make_post(
                    member: Annotated[ExternalMember, Depends(can_edit)],
                ) -> dict[str, bool]:
                    return {"ok": True}

                return app

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=build_app(auth)),
                base_url="https://test",
            ) as client:
                r_403 = await client.post(
                    "/posts",
                    headers={"authorization": f"Bearer {idp.token()}"},
                )
                r_200 = await client.post(
                    "/posts",
                    headers={
                        "authorization": f"Bearer {idp.token(scope='update')}"
                    },
                )
            assert r_403.status_code == 403
            assert r_200.status_code == 200

            fallback_auth = make_auth(
                ExternalJWTStrategy(
                    jwks=cache,
                    issuer=EXTERNAL_ISSUER,
                    audience=EXTERNAL_AUDIENCE,
                    user=Lookup(EXTERNAL_PROVIDER),
                    scopes=(Right.EDIT,),
                    _clock=clock.now,
                ),
                with_roles=True,
            )
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=build_app(fallback_auth)),
                base_url="https://test",
            ) as client:
                r_fallback = await client.post(
                    "/posts",
                    headers={"authorization": f"Bearer {idp.token()}"},
                )
            assert r_fallback.status_code == 200


# -- RFC 8725 / 9068 / 9864 validation --------------------------------------------------


async def test_external_jwt_refuses_bad_claims_headers_and_attacks(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (_url, _tr, cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)

            # audience list containing ours is accepted
            assert (
                await auth.identify(
                    bearer(idp.token(aud=["other", EXTERNAL_AUDIENCE]))
                )
            ).principal is not None

            # bad claims
            for changes in (
                {"iss": "https://evil.example/"},
                {"aud": "another-api"},
                {"aud": ["another-api"]},
                {"exp": int(time.time()) - 3600},
                {"nbf": int(time.time()) + 3600},
                {"nbf": HUGE_TIME},
                {"exp": "soon"},
                {"exp": float("nan")},
                {"exp": float("inf")},
                {"nbf": float("-inf")},
                {"sub": ""},
                {"sub": "x" * 256},
            ):
                assert (
                    await auth.identify(bearer(idp.token(**changes)))
                ).principal is None

            # missing required claims
            for missing in ("iss", "aud", "exp", "sub"):
                body = {
                    "iss": EXTERNAL_ISSUER,
                    "sub": "idp-user-1",
                    "aud": EXTERNAL_AUDIENCE,
                    "exp": int(time.time()) + 600,
                }
                del body[missing]
                tok = jws.serialize_compact(
                    {"alg": "RS256", "kid": "k1", "typ": "at+jwt"},
                    json.dumps(body).encode(),
                    idp.keys["k1"],
                    algorithms=["RS256"],
                )
                assert (await auth.identify(bearer(tok))).principal is None

            # wrong signing key, alg=none, HS256 confusion
            stranger = RSAKey.generate_key(2048, {"kid": "k1"})
            assert (
                await auth.identify(bearer(idp.token("k1", key=stranger)))
            ).principal is None

            base_claims = {
                "iss": EXTERNAL_ISSUER,
                "sub": "idp-user-1",
                "aud": EXTERNAL_AUDIENCE,
                "exp": int(time.time()) + 600,
            }
            none_tok = f"{b64({'alg': 'none', 'kid': 'k1', 'typ': 'at+jwt'})}.{b64(base_claims)}."
            assert (await auth.identify(bearer(none_tok))).principal is None

            pub = idp.keys["k1"].as_pem(private=False)
            h = b64({"alg": "HS256", "kid": "k1", "typ": "at+jwt"})
            p = b64(base_claims)
            sig = hmac.new(pub, f"{h}.{p}".encode(), hashlib.sha256).digest()
            assert (
                await auth.identify(bearer(f"{h}.{p}.{b64(sig)}"))
            ).principal is None

            # forbidden header keys (jwk, jku, x5u, x5c, crit) & bad kid signed with real IdP key
            idp_rsa = cast(RSAKey, idp.keys["k1"])
            control_raw = sign_rs256_raw(
                idp_rsa,
                {"alg": "RS256", "kid": "k1", "typ": "at+jwt"},
                base_claims,
            )
            assert (
                await auth.identify(bearer(control_raw))
            ).principal is not None

            for extra in (
                {"jwk": stranger.as_dict(private=False)},
                {"jku": "https://evil.example/k"},
                {"x5u": "https://evil.example/k"},
                {"x5c": ["MIIB"]},
                {"crit": ["exp"]},
            ):
                signed_forbidden = sign_rs256_raw(
                    idp_rsa,
                    {"alg": "RS256", "kid": "k1", "typ": "at+jwt", **extra},
                    base_claims,
                )
                found = await auth.identify(bearer(signed_forbidden))
                assert found.principal is None
                assert found.reason == IdentifyReason.INVALID

            for bad_head in (
                {"alg": "RS256", "typ": "at+jwt"},
                {"alg": "RS256", "kid": ["k1"], "typ": "at+jwt"},
                {"alg": "RS256", "kid": "", "typ": "at+jwt"},
            ):
                signed_bad_kid = sign_rs256_raw(idp_rsa, bad_head, base_claims)
                found = await auth.identify(bearer(signed_bad_kid))
                assert found.principal is None
                assert found.reason == IdentifyReason.INVALID

            # typ normalization, gateway assertion without typ, and ID token markers
            assert (
                await auth.identify(
                    bearer(idp.token(header={"typ": "application/at+jwt"}))
                )
            ).principal is not None
            assert (
                await auth.identify(
                    bearer(idp.token(header={"typ": "AT+JWT"}))
                )
            ).principal is not None
            for bad_typ in ("JWT", "id_token+jwt", "at+jwtx"):
                assert (
                    await auth.identify(
                        bearer(idp.token(header={"typ": bad_typ}))
                    )
                ).principal is None
            no_typ = jws.serialize_compact(
                {"alg": "RS256", "kid": "k1"},
                json.dumps(base_claims).encode(),
                idp.keys["k1"],
                algorithms=["RS256"],
            )
            assert (await auth.identify(bearer(no_typ))).principal is None

            jwt_typ_auth = make_auth(
                ExternalJWTStrategy(
                    jwks=cache,
                    issuer=EXTERNAL_ISSUER,
                    audience=EXTERNAL_AUDIENCE,
                    user=Lookup(EXTERNAL_PROVIDER),
                    typ=("JWT", "at+jwt"),
                    _clock=clock.now,
                )
            )
            assert (
                await jwt_typ_auth.identify(
                    bearer(idp.token(header={"typ": "JWT"}))
                )
            ).principal is not None
            for marker in ({"nonce": "n"}, {"at_hash": "h"}, {"c_hash": "h"}):
                tok = idp.token(header={"typ": "JWT"}, **marker)
                assert (
                    await jwt_typ_auth.identify(bearer(tok))
                ).principal is None

            # UTF-16 payload, strict base64url, non-object header, over-size token
            utf16_tok = jws.serialize_compact(
                {"alg": "RS256", "kid": "k1", "typ": "at+jwt"},
                json.dumps(base_claims).encode("utf-16"),
                idp.keys["k1"],
                algorithms=["RS256"],
            )
            assert (await auth.identify(bearer(utf16_tok))).principal is None

            calls_before = idp.calls
            for malformed in (
                "",
                "a.b",
                "a.b.c.d",
                "...",
                "eyJhIjoxfQ==.eyJzdWIiOiJ4In0.c2ln",
                f"{b64(b'[1, 2]')}.{b64({})}.{b64(b'sig')}",
                idp.token(padding="x" * 16384),
            ):
                assert (
                    await auth.identify(bearer(malformed))
                ).principal is None
            assert idp.calls == calls_before


@pytest.mark.filterwarnings("error:EdDSA is deprecated")
@pytest.mark.parametrize(
    "token_alg,jwk_alg,algorithms,accepted",
    [
        pytest.param("EdDSA", "Ed25519", ("EdDSA",), True, id="legacy-token"),
        pytest.param("Ed25519", "EdDSA", ("Ed25519",), True, id="legacy-jwk"),
        pytest.param(
            "Ed25519", "Ed25519", ("Ed25519",), True, id="ed25519-pinned"
        ),
        pytest.param("EdDSA", "EdDSA", ("EdDSA",), True, id="eddsa-pinned"),
        pytest.param(
            "Ed25519", None, ("Ed25519",), True, id="ed25519-unpinned"
        ),
        pytest.param("EdDSA", None, ("EdDSA",), True, id="eddsa-unpinned"),
        pytest.param(
            "EdDSA", "Ed25519", ("Ed25519", "EdDSA"), True, id="both-labels"
        ),
        pytest.param("RS256", "RS256", None, True, id="default-rs256"),
        pytest.param("PS256", "PS256", ("PS256",), True, id="ps256-pinned"),
        pytest.param("ES256", "ES256", ("ES256",), True, id="es256-pinned"),
        pytest.param(
            "EdDSA", "Ed25519", None, False, id="default-declines-eddsa"
        ),
        pytest.param(
            "PS256", "RS256", ("RS256", "PS256"), False, id="jwk-alg-pin"
        ),
    ],
)
async def test_external_jwt_algorithm_and_jwk_pin_policy(
    tmp_path: Path,
    token_alg: str,
    jwk_alg: str | None,
    algorithms: tuple[str, ...] | None,
    accepted: bool,
) -> None:
    key_id = "local-signing-key"
    signing_key: RSAKey | ECKey | OKPKey
    if token_alg in ("RS256", "PS256"):
        signing_key = RSAKey.generate_key(2048, {"kid": key_id})
    elif token_alg == "ES256":
        signing_key = ECKey.generate_key("P-256", {"kid": key_id})
    else:
        signing_key = OKPKey.generate_key("Ed25519", {"kid": key_id})
    public_key = signing_key.as_dict(private=False)
    public_key.update(use="sig", key_ops=["verify"])
    if jwk_alg is not None:
        public_key["alg"] = jwk_alg
    body = json.dumps({"keys": [public_key]}).encode("utf-8")
    respond = answer("200 OK", body, "Content-Type: application/jwk-set+json")

    async with serve_jwks(tmp_path, respond) as (jwks_url, transport):
        issuer = jwks_url.removesuffix("/.well-known/jwks.json")
        extra: dict[str, Any] = (
            {} if algorithms is None else {"algorithms": algorithms}
        )
        strategy = ExternalJWTStrategy.from_url(
            jwks_url,
            issuer=issuer,
            audience=EXTERNAL_AUDIENCE,
            provider=EXTERNAL_PROVIDER,
            transport=transport,
            **extra,
        )
        auth = make_auth(strategy)
        async with init(*auth.models):
            user = await link_member(auth)
            claims = {
                "iss": issuer,
                "sub": "idp-user-1",
                "aud": EXTERNAL_AUDIENCE,
                "exp": int(time.time()) + 60,
            }
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message="EdDSA is deprecated",
                    category=SecurityWarning,
                )
                token = jws.serialize_compact(
                    {"alg": token_alg, "kid": key_id, "typ": "at+jwt"},
                    json.dumps(claims).encode("utf-8"),
                    signing_key,
                    algorithms=[token_alg],
                )
            principal = (await auth.identify(bearer(token))).principal
            if accepted:
                assert principal is not None
                assert principal.user.id == user.id
                assert principal.token == claims
            else:
                assert principal is None


@pytest.mark.parametrize("kind", ["ed448", "rsa"])
async def test_eddsa_label_refuses_non_ed25519_jwk_keys(
    tmp_path: Path, kind: str
) -> None:
    idp = LocalIdP()
    idp.keys["k1"] = (
        OKPKey.generate_key("Ed448", {"kid": "k1"})
        if kind == "ed448"
        else RSAKey.generate_key(2048, {"kid": "k1"})
    )
    idp.jwk_extra["k1"] = {"alg": "EdDSA"}
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock, algorithms=("EdDSA",)) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            found = await auth.identify(
                bearer(
                    by_hand(
                        {"alg": "EdDSA", "kid": "k1", "typ": "at+jwt"},
                        {"sub": "idp-user-1"},
                    )
                )
            )
            assert found.principal is None
            assert found.reason == IdentifyReason.UNAVAILABLE


async def test_key_ops_duplicate_kid_and_wrong_ec_curve(
    tmp_path: Path,
) -> None:
    # key_ops=["sign"] skipped, key_ops=["verify"] accepted
    idp = LocalIdP()
    idp.jwk_extra["k1"] = {"key_ops": ["sign"]}
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            assert (await auth.identify(bearer(idp.token()))).principal is None

    # duplicate kid in JWKS is refused
    dup_dir = tmp_path / "dup"
    dup_dir.mkdir()
    dup_idp = LocalIdP()
    dup_idp.extra_jwks = [
        RSAKey.generate_key(2048, {"kid": "k1"}).as_dict(private=False)
    ]
    async with serve_idp(dup_dir, dup_idp, ProviderClock()) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            assert (
                await auth.identify(bearer(dup_idp.token()))
            ).principal is None

    # P-384 key refused when ES256 is requested
    ec_dir = tmp_path / "ec"
    ec_dir.mkdir()
    ec_idp = LocalIdP()
    ec_idp.keys["e384"] = ECKey.generate_key("P-384", {"kid": "e384"})
    async with serve_idp(
        ec_dir, ec_idp, ProviderClock(), algorithms=("RS256", "ES256")
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            assert (
                await auth.identify(bearer(ec_idp.token("e384", alg="ES384")))
            ).principal is None
            forged = by_hand(
                {"alg": "ES256", "kid": "e384", "typ": "at+jwt"},
                {"sub": "idp-user-1"},
            )
            assert (await auth.identify(bearer(forged))).principal is None


async def test_empty_kid_and_future_iat_refused_across_external_oidc_and_logout(
    tmp_path: Path,
) -> None:
    async with served_oidc_pair(tmp_path) as pair:
        auth = make_auth(pair.external)
        async with init(*auth.models):
            await link_member(auth, subject="user-1")

            control = pair.token(pair.access_claims())
            assert (await auth.identify(bearer(control))).principal is not None

            empty_kid = pair.token(pair.access_claims(), header={"kid": ""})
            assert (await auth.identify(bearer(empty_kid))).principal is None

            now = pair.times()["iat"]
            inside, beyond = {"iat": now + 30}, {"iat": now + 3600}

            assert (
                await auth.identify(
                    bearer(pair.token(pair.access_claims(), inside))
                )
            ).principal is not None
            assert (
                await auth.identify(
                    bearer(pair.token(pair.access_claims(), beyond))
                )
            ).principal is None

            assert await pair.accepted_by_oidc(
                pair.token(pair.id_claims(), inside)
            )
            assert not await pair.accepted_by_oidc(
                pair.token(pair.id_claims(), beyond)
            )

            assert await pair.accepted_by_logout(
                pair.token(pair.logout_claims(), inside)
            )
            assert not await pair.accepted_by_logout(
                pair.token(pair.logout_claims(), beyond)
            )


async def test_unavailable_jwks_propagates_retry_after_through_identify(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    idp.status = 503
    clock = ProviderClock()
    async with serve_idp(
        tmp_path,
        idp,
        clock,
        cache_options={"refresh_pause": timedelta(seconds=60)},
    ) as (_url, _tr, _cache, strategy):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)
            token = idp.token()

            first = await auth.identify(bearer(token))
            assert first.principal is None
            assert first.reason == IdentifyReason.UNAVAILABLE
            assert first.retry_after is None
            assert idp.calls == 1

            clock.advance(10)
            second = await auth.identify(bearer(token))
            assert second.principal is None
            assert second.reason == IdentifyReason.UNAVAILABLE
            assert second.retry_after == pytest.approx(50.0)
            assert idp.calls == 1


async def test_unknown_kid_and_mismatched_key_type_return_invalid_with_no_retry_after(
    tmp_path: Path,
) -> None:
    idp = LocalIdP()
    idp.keys["ec-1"] = ECKey.generate_key("P-256", {"kid": "ec-1"})
    clock = ProviderClock()
    async with serve_idp(tmp_path, idp, clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        auth = make_auth(strategy)
        async with init(*auth.models):
            await link_member(auth)

            unknown_kid = by_hand(
                {"alg": "RS256", "kid": "no-such-kid", "typ": "at+jwt"},
                {"sub": "idp-user-1"},
            )
            found_unknown = await auth.identify(bearer(unknown_kid))
            assert found_unknown.principal is None
            assert found_unknown.reason == IdentifyReason.INVALID
            assert found_unknown.retry_after is None

            wrong_type = by_hand(
                {"alg": "RS256", "kid": "ec-1", "typ": "at+jwt"},
                {"sub": "idp-user-1"},
            )
            found_wrong_type = await auth.identify(bearer(wrong_type))
            assert found_wrong_type.principal is None
            assert found_wrong_type.reason == IdentifyReason.INVALID
            assert found_wrong_type.retry_after is None
