"""Contract tests for actionable hints across beanie.auth and Authenticator Protocol mypy conformance."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed448, rsa
from joserfc import jwt

from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    Identifier,
    Identifiers,
    JWTConfig,
    LinkPolicy,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    UsedLogoutToken,
    User,
)
from beanie.auth._social import check_group_roles, read_group_roles
from beanie.auth._totp import check as totp_check
from beanie.auth._totp import hotp, otpauth_uri, step_of
from beanie.auth.keys import KeyRing, SigningKey
from beanie.auth.oauth import (
    OIDC,
    Assurance,
    GitHub,
    OAuthProof,
    OAuthService,
)
from beanie.exceptions import (
    AuthError,
    AuthSetupError,
    IdentifierError,
    IdentifierTakenError,
    IdentityConflictError,
    JWTSetupError,
    OAuthError,
    OAuthSetupError,
)
from tests.support.auth_providers import MovableClock
from tests.support.database import init
from tests.support.oauth_providers import (
    ISSUER,
    LocalRequest,
    LocalResponse,
    LoopbackRoutingTransport,
    code_challenge,
    serve_github,
    serve_oidc,
)
from tests.support.process import REPOSITORY
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.contract

SECRET = "k" * 40
PASSWORD = "correct horse battery staple"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
BASE_URL = "https://app.example.test"
CALLBACK = f"{BASE_URL}/oauth/fake/callback"
GH_CALLBACK = f"{BASE_URL}/oauth/github/callback"
EVENT = "http://schemas.openid.net/event/backchannel-logout"


class HintMember(User):
    pass


class HintIdentifier(Identifier):
    pass


class HintToken(Token):
    pass


class HintSocial(SocialAccount):
    pass


class HintLogoutJti(UsedLogoutToken):
    pass


def make_auth(
    *,
    with_secret: bool = True,
    authenticators: list[Any] | None = None,
    link_policy: LinkPolicy | None = None,
    with_logout_store: bool = False,
) -> Auth[HintMember]:
    social_kwargs: dict[str, Any] = {
        "social_model": HintSocial,
        "authenticators": authenticators or [],
    }
    if link_policy is not None:
        social_kwargs["link_policy"] = link_policy
    if with_logout_store:
        social_kwargs["logout_jti_model"] = HintLogoutJti
    return Auth(
        user_model=HintMember,
        identifier_model=HintIdentifier,
        token_model=HintToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[
            Identifiers.email(),
            Identifiers.username(),
            Identifiers.phone(),
        ],
        clock=MovableClock(),
        secrets=Secrets(current=SECRET) if with_secret else None,
        tokens=TokenSettings(policies={"web": Session()}),
        social=SocialSettings(**social_kwargs),
        mfa=MFARealm.disabled(),
    )


def assert_hint(error: Any, *expected: str) -> str:
    assert expected, "assert_hint requires at least one expected keyword"
    hint = error.beanie_hint
    assert isinstance(hint, str), (
        f"expected actionable beanie_hint on {type(error).__name__}({error!r}), got {hint!r}"
    )
    assert hint.strip(), (
        f"expected non-blank beanie_hint on {type(error).__name__}({error!r})"
    )
    lowered = hint.lower()
    for term in expected:
        assert term.lower() in lowered, (
            f"expected {term!r} in beanie_hint={hint!r} for {type(error).__name__}({error!r})"
        )
    return hint


# -- JWTConfig, SigningKey, KeyRing hints --------------------------------------


def test_jwt_config_key_property_with_keys_has_hint() -> None:
    ring = KeyRing(SigningKey.generate(kid="k1"))
    config = JWTConfig(
        keys=ring, issuer="https://api.example.com", audience="api"
    )
    with pytest.raises(JWTSetupError, match="keys, not a secret") as caught:
        _ = config.key
    assert_hint(caught.value, "keys")


def test_signing_key_and_key_ring_errors_carry_hints() -> None:
    with pytest.raises(JWTSetupError, match="kid") as bad_kid:
        SigningKey.generate(kid="bad kid!")
    assert_hint(bad_kid.value, "kid")

    with pytest.raises(JWTSetupError, match="algorithm") as bad_alg:
        SigningKey.generate("HS256", kid="k1")
    assert_hint(bad_alg.value, "es256")

    weak_rsa = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    weak_pem = weak_rsa.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(JWTSetupError, match="2048") as weak_err:
        SigningKey.from_pem(weak_pem, kid="weak")
    assert_hint(weak_err.value, "2048")

    wrong_ec = ec.generate_private_key(ec.SECP384R1())
    ec_pem = wrong_ec.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(JWTSetupError, match="P-256") as ec_err:
        SigningKey.from_pem(ec_pem, kid="p384")
    assert_hint(ec_err.value, "p-256")

    wrong_okp = ed448.Ed448PrivateKey.generate()
    okp_pem = wrong_okp.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(JWTSetupError, match="Ed25519") as okp_err:
        SigningKey.from_pem(okp_pem, kid="ed448")
    assert_hint(okp_err.value, "ed25519")

    with pytest.raises(JWTSetupError, match="PEM") as pem_err:
        SigningKey.from_pem("not a pem", kid="bad")
    assert_hint(pem_err.value, "pem")

    gen = SigningKey.generate(kid="pub")
    pub = SigningKey.from_pem(gen.to_pem(private=False), kid="pub")
    with pytest.raises(JWTSetupError, match="no private part") as no_priv:
        pub.to_pem(private=True)
    assert_hint(no_priv.value, "private=false")

    with pytest.raises(JWTSetupError, match="at least one key") as empty_ring:
        KeyRing()
    assert_hint(empty_ring.value, "signingkey")

    k1 = SigningKey.generate(kid="dup")
    k2 = SigningKey.generate(kid="dup")
    with pytest.raises(JWTSetupError, match="same kid") as dup_err:
        KeyRing(k1, k2)
    assert_hint(dup_err.value, "kid")

    with pytest.raises(JWTSetupError, match="signing key") as bad_signing:
        KeyRing(pub, signing="pub")
    assert_hint(bad_signing.value, "private")

    with pytest.raises(JWTSetupError, match="no signing key") as req_err:
        KeyRing(pub).require_signing_key()
    assert_hint(req_err.value, "private")


# -- _social.py hints ----------------------------------------------------------


def test_group_role_helpers_carry_hints() -> None:
    with pytest.raises(OAuthSetupError, match="group_roles") as bad_roles:
        check_group_roles({}, "groups")
    assert_hint(bad_roles.value, "group_roles")

    with pytest.raises(OAuthSetupError, match="groups_claim") as bad_claim:
        check_group_roles({"a": ADMINISTRATOR}, "")
    assert_hint(bad_claim.value, "groups_claim")

    with pytest.raises(OAuthError, match="more groups") as overage:
        read_group_roles(
            {"_claim_names": {"groups": "src1"}},
            "groups",
            {"a": ADMINISTRATOR},
        )
    assert_hint(overage.value, "group")

    with pytest.raises(OAuthError, match="not a list") as not_list:
        read_group_roles(
            {"groups": "admins"}, "groups", {"admins": ADMINISTRATOR}
        )
    assert_hint(not_list.value, "list")

    with pytest.raises(OAuthError, match="more than 500") as too_many:
        read_group_roles(
            {"groups": [f"g{i}" for i in range(501)]},
            "groups",
            {"g0": ADMINISTRATOR},
        )
    assert_hint(too_many.value, "500")

    with pytest.raises(OAuthError, match="longer than 256") as too_long:
        read_group_roles(
            {"groups": ["x" * 257]}, "groups", {"a": ADMINISTRATOR}
        )
    assert_hint(too_long.value, "256")


def test_read_group_roles_keep_last_administrator_defaults_to_false() -> None:
    present = read_group_roles(
        {"groups": ["admins"]}, "groups", {"admins": ADMINISTRATOR}
    )
    assert present.keep_last_administrator is False

    missing = read_group_roles({}, "groups", {"admins": ADMINISTRATOR})
    assert missing.keep_last_administrator is False


# -- _totp.py hints ------------------------------------------------------------


def test_totp_setup_errors_carry_hints() -> None:
    with pytest.raises(AuthSetupError, match="hash") as bad_alg:
        hotp(b"secret", 1, algorithm="md5")
    assert_hint(bad_alg.value, "sha1")

    with pytest.raises(AuthSetupError, match="six to eight") as bad_digits:
        hotp(b"secret", 1, digits=4)
    assert_hint(bad_digits.value, "6")

    with pytest.raises(AuthSetupError, match="time zone") as naive_dt:
        step_of(datetime(2026, 1, 1, 12, 0))
    assert_hint(naive_dt.value, "utc")

    with pytest.raises(AuthSetupError, match="base32") as bad_secret:
        totp_check(
            "!!!not-base32!!!", "123456", datetime(2026, 1, 1, tzinfo=UTC)
        )
    assert_hint(bad_secret.value, "base32")

    with pytest.raises(AuthSetupError, match="hash") as bad_uri_alg:
        otpauth_uri(
            "JBSWY3DPEHPK3PXP", "ann@example.com", "App", algorithm="md5"
        )
    assert_hint(bad_uri_alg.value, "sha1")


# -- _identifiers.py hints -----------------------------------------------------


def test_identifier_errors_carry_hints() -> None:
    email = Identifiers.email()
    phone = Identifiers.phone()
    username = Identifiers.username()

    with pytest.raises(IdentifierError, match="text") as non_str:
        email.prepare(cast(Any, 123))
    assert_hint(non_str.value, "string")

    with pytest.raises(IdentifierError, match="too long") as too_long:
        email.prepare("a" * 300 + "@example.com")
    assert_hint(too_long.value, "254")

    with pytest.raises(IdentifierError, match="empty") as empty:
        email.prepare("   ")
    assert_hint(empty.value, "email")

    with pytest.raises(IdentifierError, match="e-mail") as bad_email:
        email.prepare("not-an-email")
    assert_hint(bad_email.value, "@")

    with pytest.raises(IdentifierError, match="international") as bad_phone:
        phone.prepare("12345")
    assert_hint(bad_phone.value, "+")

    with pytest.raises(IdentifierError, match="at least") as short_user:
        username.prepare("ab")
    assert_hint(short_user.value, "3")

    with pytest.raises(IdentifierError, match="at most") as long_user:
        username.prepare("a" * 65)
    assert_hint(long_user.value, "64")

    with pytest.raises(IdentifierError, match="letters") as bad_user:
        username.prepare("bad name!")
    assert_hint(bad_user.value, "letters")


# -- _core hints (_base, _sessions, _social, _links, _roles) -------------------


async def test_core_auth_errors_carry_hints() -> None:
    auth_no_secret = make_auth(with_secret=False)
    auth = make_auth(with_secret=True)

    async with init(HintMember, HintIdentifier, HintToken, HintSocial):
        with pytest.raises(
            AuthSetupError, match="does not know the kind"
        ) as bad_kind:
            await auth.find_user("unknown_kind", "x")
        assert_hint(bad_kind.value, "identifiers")

        with pytest.raises(
            AuthSetupError, match="at least one identifier"
        ) as no_ident:
            await auth.register(identifiers={}, password=PASSWORD)
        assert_hint(no_ident.value, "identifiers")

        user1 = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        with pytest.raises(
            IdentifierTakenError, match="already in use"
        ) as taken:
            await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
        assert_hint(taken.value, "email")

        unsaved = HintMember()
        with pytest.raises(AuthError, match="not saved") as unsaved_session:
            await auth.login(unsaved, policy="web")
        assert_hint(unsaved_session.value, "insert")

        with pytest.raises(
            AuthSetupError, match="no authenticator"
        ) as no_provider:
            await auth.login_with("missing", "proof")
        assert_hint(no_provider.value, "authenticators")

        identity = ProviderIdentity(provider="idp", subject="sub-1")
        with pytest.raises(AuthError, match="not saved") as unsaved_social:
            await auth.link_account(unsaved, identity)
        assert_hint(unsaved_social.value, "insert")

        await auth.link_account(user1, identity)
        user2 = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        with pytest.raises(
            IdentityConflictError, match="another user"
        ) as conflict:
            await auth.link_account(user2, identity)
        assert_hint(conflict.value, "unlink")

        with pytest.raises(AuthSetupError, match="cannot bind") as bad_bind:
            auth.issue_link(
                user1,
                "verify",
                ttl=timedelta(minutes=5),
                bind=cast(Any, "invalid"),
            )
        assert_hint(bad_bind.value, "password", "last_login")

        with pytest.raises(AuthSetupError, match="secret") as link_no_secret:
            auth_no_secret.issue_link(
                user1, "verify", ttl=timedelta(minutes=5)
            )
        assert_hint(link_no_secret.value, "secrets")

        with pytest.raises(AuthSetupError, match="secret") as state_no_secret:
            auth_no_secret.issue_state(
                "oauth", "fake", ttl=timedelta(minutes=5)
            )
        assert_hint(state_no_secret.value, "secrets")

        with pytest.raises(AuthSetupError, match="role_model") as del_role:
            await auth.delete_role("admin")
        assert_hint(del_role.value, "role_model")


# -- OAuthError invalid code & Assurance hints ---------------------------------


def test_oauth_error_invalid_code_and_assurance_errors_carry_hints() -> None:
    with pytest.raises(
        OAuthSetupError, match="code must be one of"
    ) as bad_code:
        OAuthError("not_a_code", "reason")
    assert_hint(bad_code.value, "cancelled", "provider_error")

    with pytest.raises(OAuthSetupError, match="factors") as bad_factors:
        Assurance(factors=3)
    assert_hint(bad_factors.value, "factors")

    with pytest.raises(OAuthSetupError, match="max_age") as bad_age:
        Assurance(max_age=timedelta(seconds=-1))
    assert_hint(bad_age.value, "timedelta")


# -- OIDC hints (setup, metadata, jwks, token exchange inner hint preservation) -


async def test_oidc_errors_carry_hints_and_preserve_inner_hint(
    tmp_path: Path,
) -> None:
    with pytest.raises(OAuthSetupError, match="name") as bad_name:
        OIDC(
            "BAD NAME",
            discovery_url=DISCOVERY,
            client_id="a",
            client_secret="b",
        )
    assert_hint(bad_name.value, "lowercase")

    with pytest.raises(OAuthSetupError, match="https") as bad_url:
        OIDC(
            "fake",
            discovery_url="http://idp.example.test/.well-known/openid-configuration",
            client_id="a",
            client_secret="b",
        )
    assert_hint(bad_url.value, "https://")

    with pytest.raises(OAuthSetupError, match="client_id") as no_secret:
        OIDC("fake", discovery_url=DISCOVERY, client_id="", client_secret="b")
    assert_hint(no_secret.value, "client_id", "client_secret")

    with pytest.raises(OAuthSetupError, match="issuer") as no_suffix:
        OIDC(
            "fake",
            discovery_url="https://idp.example.test/custom",
            client_id="a",
            client_secret="b",
        )
    assert_hint(no_suffix.value, "issuer=")

    with pytest.raises(OAuthSetupError, match="openid") as no_openid:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="a",
            client_secret="b",
            scopes=("email",),
        )
    assert_hint(no_openid.value, "openid")

    with pytest.raises(OAuthSetupError, match="extra_params") as reserved:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="a",
            client_secret="b",
            extra_params={"state": "x"},
        )
    assert_hint(reserved.value, "extra_params")

    with pytest.raises(OAuthSetupError, match="Assurance") as bad_assurance:
        OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="a",
            client_secret="b",
            assurance=cast(Any, "mfa"),
        )
    assert_hint(bad_assurance.value, "assurance(")

    # Issuer mismatch in discovery document
    async with serve_oidc(tmp_path) as (idp, transport):

        def wrong_issuer(req: LocalRequest) -> LocalResponse | None:
            if req.path.endswith("/.well-known/openid-configuration"):
                doc = idp.discovery()
                doc["issuer"] = "https://other.example.test"
                return LocalResponse.json_body(doc)
            return None

        idp.response_override = wrong_issuer
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
        )
        with pytest.raises(OAuthError, match="expected") as iss_err:
            await provider.metadata()
        assert_hint(iss_err.value, "issuer")

    # Invalid JWKS body
    async with serve_oidc(tmp_path) as (idp, transport):

        def bad_jwks(req: LocalRequest) -> LocalResponse | None:
            if req.path == "/jwks":
                return LocalResponse.json_body({"keys": [{"kty": "UNKNOWN"}]})
            return None

        idp.response_override = bad_jwks
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
        )
        start = await provider.start(CALLBACK)
        code = idp.authorize(
            redirect_uri=CALLBACK,
            nonce=start.nonce,
            code_challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(
            OAuthError, match="key set is not valid"
        ) as jwks_err:
            await provider.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(jwks_err.value, "jwks")

    # Token exchange failure preserves inner _ProviderFetchError beanie_hint
    async with serve_oidc(tmp_path) as (idp, transport):

        def token_503(req: LocalRequest) -> LocalResponse | None:
            if req.path == "/token":
                return LocalResponse.json_body(
                    {"error": "temporarily_unavailable"}, status=503
                )
            return None

        idp.response_override = token_503
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
        )
        start = await provider.start(CALLBACK)
        with pytest.raises(OAuthError, match="token request failed") as ex_err:
            await provider.identify(
                OAuthProof(
                    code="code-1",
                    redirect_uri=CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert "503" in str(ex_err.value)
        assert_hint(ex_err.value, "availability", "provider")


# -- GitHub hints --------------------------------------------------------------


async def test_github_errors_carry_hints(tmp_path: Path) -> None:
    with pytest.raises(OAuthSetupError, match="client_id") as no_cred:
        GitHub(client_id="", client_secret="secret")
    assert_hint(no_cred.value, "client_id", "client_secret")

    with pytest.raises(OAuthSetupError, match="extra_params") as reserved:
        GitHub(client_id="c", client_secret="s", extra_params={"state": "x"})
    assert_hint(reserved.value, "extra_params")

    # Token request HTTP error (connection refused on closed port)
    dead_port = closed_port()
    inner = httpx2.AsyncHTTPTransport(trust_env=False)
    try:
        dead_transport = LoopbackRoutingTransport(
            inner, host=LOCALHOST, port=dead_port
        )
        dead_gh = GitHub(
            client_id="c", client_secret="s", transport=dead_transport
        )
        with pytest.raises(
            OAuthError, match="token request failed"
        ) as tok_err:
            await dead_gh.identify(
                OAuthProof(
                    code="code",
                    redirect_uri=GH_CALLBACK,
                    nonce="n",
                    code_verifier="v",
                )
            )
        assert_hint(tok_err.value, "github")
    finally:
        await inner.aclose()

    # Missing access_token
    async with serve_github(tmp_path) as (gh_srv, transport):

        def no_access(req: LocalRequest) -> LocalResponse | None:
            if req.path == "/login/oauth/access_token":
                return LocalResponse.json_body({"token_type": "bearer"})
            return None

        gh_srv.response_override = no_access
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        with pytest.raises(OAuthError, match="no access_token") as no_tok:
            await gh.identify(
                OAuthProof(
                    code="code",
                    redirect_uri=GH_CALLBACK,
                    nonce="n",
                    code_verifier="v",
                )
            )
        assert_hint(no_tok.value, "access_token")

    # /user returns 500
    async with serve_github(tmp_path) as (gh_srv, transport):
        gh_srv.api_status = 500
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        start = await gh.start(GH_CALLBACK)
        code = gh_srv.authorize(
            redirect_uri=GH_CALLBACK,
            challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(OAuthError, match="HTTP 500") as api_500:
            await gh.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=GH_CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(api_500.value, "github")

    # /user returns non-JSON
    async with serve_github(tmp_path) as (gh_srv, transport):

        def html_user(req: LocalRequest) -> LocalResponse | None:
            if req.path == "/user":
                return LocalResponse(
                    status=200,
                    body=b"<html>error</html>",
                    headers={"Content-Type": "text/html"},
                )
            return None

        gh_srv.response_override = html_user
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        start = await gh.start(GH_CALLBACK)
        code = gh_srv.authorize(
            redirect_uri=GH_CALLBACK,
            challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(OAuthError, match="not JSON") as not_json:
            await gh.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=GH_CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(not_json.value, "json")

    # /user/emails returns non-list
    async with serve_github(tmp_path) as (gh_srv, transport):
        gh_srv.emails = {"error": "not a list"}
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        start = await gh.start(GH_CALLBACK)
        code = gh_srv.authorize(
            redirect_uri=GH_CALLBACK,
            challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(OAuthError, match="not a list") as not_list:
            await gh.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=GH_CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(not_list.value, "emails")

    # /user missing numeric id
    async with serve_github(tmp_path) as (gh_srv, transport):
        gh_srv.user = {"login": "octocat"}
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        start = await gh.start(GH_CALLBACK)
        code = gh_srv.authorize(
            redirect_uri=GH_CALLBACK,
            challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(OAuthError, match="numeric id") as no_id:
            await gh.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=GH_CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(no_id.value, "id")

    # /user transport error (after token succeeds)
    async with serve_github(tmp_path) as (gh_srv, transport):

        def drop_user(req: LocalRequest) -> LocalResponse | None:
            if req.path == "/user":
                raise ConnectionResetError("dropped")
            return None

        gh_srv.response_override = drop_user
        gh = GitHub(
            client_id="gh-client",
            client_secret="gh-secret",
            transport=transport,
        )
        start = await gh.start(GH_CALLBACK)
        code = gh_srv.authorize(
            redirect_uri=GH_CALLBACK,
            challenge=code_challenge(start.code_verifier),
        )
        with pytest.raises(OAuthError, match="GET /user failed") as api_err:
            await gh.identify(
                OAuthProof(
                    code=code,
                    redirect_uri=GH_CALLBACK,
                    nonce=start.nonce,
                    code_verifier=start.code_verifier,
                )
            )
        assert_hint(api_err.value, "github")


# -- OAuthService hints --------------------------------------------------------


async def test_oauth_service_errors_carry_hints(tmp_path: Path) -> None:
    auth_no_secret = make_auth(with_secret=False)
    auth_plain = make_auth(with_secret=True)

    with pytest.raises(
        OAuthSetupError, match="base_url is required"
    ) as empty_url:
        OAuthService(auth_plain, base_url="")
    assert_hint(empty_url.value, "base_url")

    with pytest.raises(OAuthSetupError, match="https address") as http_url:
        OAuthService(auth_plain, base_url="http://app.example.com")
    assert_hint(http_url.value, "https://")

    with pytest.raises(
        OAuthSetupError, match="query or fragment"
    ) as query_url:
        OAuthService(auth_plain, base_url="https://app.example.com?a=1")
    assert_hint(query_url.value, "base_url")

    with pytest.raises(OAuthSetupError, match="prefix") as bad_prefix:
        OAuthService(auth_plain, base_url=BASE_URL, prefix="oauth/")
    assert_hint(bad_prefix.value, "/oauth")

    with pytest.raises(OAuthSetupError, match="secret") as no_secret:
        OAuthService(auth_no_secret, base_url=BASE_URL)
    assert_hint(no_secret.value, "secrets")

    async with serve_oidc(tmp_path) as (idp, transport):
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id=idp.client_id,
            client_secret=idp.client_secret,
            transport=transport,
        )
        auth = make_auth(
            authenticators=[provider],
            link_policy=LinkPolicy(create=True, link_by_email=True),
            with_logout_store=True,
        )
        service = OAuthService(auth, base_url=BASE_URL)

        async with init(
            HintMember, HintIdentifier, HintToken, HintSocial, HintLogoutJti
        ):
            with pytest.raises(
                OAuthSetupError, match="no policy"
            ) as bad_policy:
                await service.begin("fake", policy="missing")
            assert_hint(bad_policy.value, "policies")

            begun = await service.begin("fake")
            user = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )

            with pytest.raises(
                OAuthError, match="no valid cookie"
            ) as no_cookie:
                await service.finish("fake", {"state": "x", "code": "c"}, None)
            assert_hint(no_cookie.value, "login")

            with pytest.raises(
                OAuthError, match="state does not match"
            ) as bad_state:
                await service.finish(
                    "fake", {"state": "wrong", "code": "c"}, begun.cookie
                )
            assert_hint(bad_state.value, "login")

            # Extract state from redirect url
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(begun.url).query)
            state = qs["state"][0]

            with pytest.raises(OAuthError, match="for a login") as wrong_mode:
                await service.finish(
                    "fake",
                    {"state": state, "code": "c"},
                    begun.cookie,
                    link_user=user,
                )
            assert_hint(wrong_mode.value, "link")

            with pytest.raises(
                OAuthError, match="provider answered"
            ) as prov_err:
                await service.finish(
                    "fake",
                    {"state": state, "error": "access_denied"},
                    begun.cookie,
                )
            assert_hint(prov_err.value, "sign in")

            with pytest.raises(OAuthError, match="no code") as no_code:
                await service.finish("fake", {"state": state}, begun.cookie)
            assert_hint(no_code.value, "callback")

            # IdentityConflictError during finish (unverified local email matches)
            code = idp.authorize(
                redirect_uri=CALLBACK,
                nonce=qs["nonce"][0],
                code_challenge=qs["code_challenge"][0],
            )
            with pytest.raises(OAuthError, match="verified") as conflict_err:
                await service.finish(
                    "fake", {"state": state, "code": code}, begun.cookie
                )
            assert_hint(conflict_err.value, "email")

            # Replayed back-channel logout token
            now = int(time.time())
            logout_jwt = jwt.encode(
                {"alg": "RS256", "kid": idp.kid},
                {
                    "iss": ISSUER,
                    "aud": idp.client_id,
                    "iat": now,
                    "exp": now + 120,
                    "jti": "jti-replay",
                    "sub": "u-1",
                    "sid": "sid-1",
                    "events": {EVENT: {}},
                },
                idp.key,
            )
            assert await service.backchannel_logout("fake", logout_jwt) == 0
            with pytest.raises(OAuthError, match="used before") as replay_err:
                await service.backchannel_logout("fake", logout_jwt)
            assert_hint(replay_err.value, "logout")


# -- Authenticator Protocol mypy conformance (AU6 F2) --------------------------


AUTHENTICATOR_PROBE = textwrap.dedent(
    """
    from typing import Any

    from beanie.auth import Authenticator, ProviderIdentity, SocialSettings
    from beanie.auth.oauth import GitHub, OIDC


    class InstanceAuthenticator:
        def __init__(self, name: str) -> None:
            self.name = name
            self.redirect = True
            self.logout = False

        async def start(self, redirect_uri: str) -> str:
            return redirect_uri

        async def identify(self, proof: Any) -> ProviderIdentity | None:
            return None


    def accept(provider: Authenticator) -> bool:
        return provider.redirect or provider.logout


    def probe() -> None:
        oidc = OIDC(
            "idp",
            discovery_url="https://idp.example.test/.well-known/openid-configuration",
            client_id="c",
            client_secret="s",
        )
        github = GitHub(client_id="c", client_secret="s")
        custom = InstanceAuthenticator("custom")
        accept(oidc)
        accept(github)
        accept(custom)
        SocialSettings(authenticators=[oidc, github, custom])
    """
)


def test_oidc_and_github_satisfy_authenticator_protocol_under_mypy(
    tmp_path: Path,
) -> None:
    pytest.importorskip("mypy")
    probe = tmp_path / "probe.py"
    probe.write_text(AUTHENTICATOR_PROBE)
    done = subprocess.run(
        [sys.executable, "-m", "mypy", str(probe), "--no-incremental"],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
