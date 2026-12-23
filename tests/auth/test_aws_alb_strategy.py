"""AWS Application Load Balancer (x-amzn-oidc-data) ES256 assertion strategy over real HTTPS."""

import asyncio
import base64
import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, cast

import httpx2
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, utils
from fastapi import Depends, FastAPI
from joserfc import jws
from joserfc.jwk import ECKey

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    HeaderTransport,
    Identifier,
    Identifiers,
    IdentifyReason,
    LinkPolicy,
    MFARealm,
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
    AWSALBStrategy,
    Create,
    ExternalJWTStrategy,
    Lookup,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import JWTSetupError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import (
    ProviderClock,
    Respond,
    answer,
    serve_routes,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

ALB_HEADER = "x-amzn-oidc-data"
ALB_PROVIDER = "aws-alb"
ALB_REGION = "us-east-1"
ALB_ARN = (
    "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
    "loadbalancer/app/my-alb/1234567890abcdef"
)
OTHER_ALB_ARN = (
    "arn:aws:elasticloadbalancing:us-east-1:123456789012:"
    "loadbalancer/app/other-alb/fedcba0987654321"
)
ALB_KID = "12345678-1234-1234-1234-123456789abc"
ALB_KID_NEXT = "87654321-4321-4321-4321-cba987654321"


class ALBUser(User):
    pass


class ALBIdentifier(Identifier):
    pass


class ALBToken(Token):
    pass


class ALBSocial(SocialAccount):
    pass


def _b64url(raw: bytes, *, padded: bool) -> str:
    encoded = base64.urlsafe_b64encode(raw).decode("ascii")
    return encoded if padded else encoded.rstrip("=")


def _public_pem(
    private_key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey,
) -> bytes:
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _sign_es256_bytes(
    private_key: ec.EllipticCurvePrivateKey,
    head_bytes: bytes,
    body_bytes: bytes,
    *,
    padded: bool = True,
) -> str:
    head_part = _b64url(head_bytes, padded=padded)
    body_part = _b64url(body_bytes, padded=padded)
    signing_input = f"{head_part}.{body_part}"
    der_sig = private_key.sign(
        signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256())
    )
    r_val, s_val = utils.decode_dss_signature(der_sig)
    raw_sig = r_val.to_bytes(32, "big") + s_val.to_bytes(32, "big")
    sig_part = _b64url(raw_sig, padded=padded)
    return f"{signing_input}.{sig_part}"


def _sign_es256_alb(
    private_key: ec.EllipticCurvePrivateKey,
    header: Mapping[str, Any],
    claims: Mapping[str, Any],
    *,
    padded: bool = True,
) -> str:
    return _sign_es256_bytes(
        private_key,
        json.dumps(header, separators=(",", ":")).encode("utf-8"),
        json.dumps(claims, separators=(",", ":")).encode("utf-8"),
        padded=padded,
    )


def _sign_rs256_raw(
    private_key: rsa.RSAPrivateKey,
    header: Mapping[str, Any],
    claims: Mapping[str, Any],
    *,
    padded: bool = True,
) -> str:
    head_part = _b64url(
        json.dumps(header, separators=(",", ":")).encode("utf-8"),
        padded=padded,
    )
    body_part = _b64url(
        json.dumps(claims, separators=(",", ":")).encode("utf-8"),
        padded=padded,
    )
    signing_input = f"{head_part}.{body_part}"
    sig = private_key.sign(
        signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    return f"{signing_input}.{_b64url(sig, padded=padded)}"


def _sign_hs256_raw(
    secret: bytes,
    header: Mapping[str, Any],
    claims: Mapping[str, Any],
    *,
    padded: bool = True,
) -> str:
    head_part = _b64url(
        json.dumps(header, separators=(",", ":")).encode("utf-8"),
        padded=padded,
    )
    body_part = _b64url(
        json.dumps(claims, separators=(",", ":")).encode("utf-8"),
        padded=padded,
    )
    signing_input = f"{head_part}.{body_part}"
    sig = hmac.new(
        secret, signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{signing_input}.{_b64url(sig, padded=padded)}"


class LocalALBKeys:
    """Real local HTTPS key endpoint mimicking AWS ALB per-kid PEM responses."""

    def __init__(self) -> None:
        self.key: ec.EllipticCurvePrivateKey = ec.generate_private_key(
            ec.SECP256R1()
        )
        self.keys: dict[str, bytes] = {ALB_KID: _public_pem(self.key)}
        self.status_by_kid: dict[str, int] = {}
        self.redirect_kids: set[str] = set()
        self.requested_paths: list[str] = []

    def add_ec_key(self, kid: str) -> ec.EllipticCurvePrivateKey:
        key = ec.generate_private_key(ec.SECP256R1())
        self.keys[kid] = _public_pem(key)
        return key

    def route(self, path: str) -> Respond:
        self.requested_paths.append(path)
        kid = path.lstrip("/")
        if kid in self.redirect_kids:
            return answer(
                "302 Found", b"", "Location: https://evil.example/key"
            )
        if kid in self.status_by_kid:
            status = self.status_by_kid[kid]
            return answer(f"{status} Error", b"")
        pem = self.keys.get(kid)
        if pem is None:
            return answer("404 Not Found", b"")
        return answer("200 OK", pem, "Content-Type: text/plain")

    def assertion(
        self,
        *,
        sub: Any = "alb-user-1",
        kid: str = ALB_KID,
        signer: str | None = ALB_ARN,
        alg: str = "ES256",
        typ: str | None = None,
        key: ec.EllipticCurvePrivateKey | None = None,
        padded: bool = True,
        now: int | None = None,
        header_extra: Mapping[str, Any] | None = None,
        **claim_changes: Any,
    ) -> str:
        issued = int(time.time()) if now is None else now
        header: dict[str, Any] = {
            "kid": kid,
            "alg": alg,
            "iss": "https://idp.example.com/",
            "client": "alb-client-1",
            "exp": issued + 600,
        }
        if typ is not None:
            header["typ"] = typ
        if signer is not None:
            header["signer"] = signer
        if header_extra:
            header.update(header_extra)
        claims: dict[str, Any] = {
            "sub": sub,
            "email": "ann@example.com",
            "email_verified": True,
            "name": "Ann",
            "exp": issued + 600,
            **claim_changes,
        }
        claims = {k: v for k, v in claims.items() if v is not None}
        return _sign_es256_alb(key or self.key, header, claims, padded=padded)


def _alb_request(
    token: str | None, *, header: str = ALB_HEADER
) -> RequestInfo:
    return RequestInfo(headers={header: token} if token is not None else {})


def _build_alb_auth(
    strategy: AWSALBStrategy,
    *,
    rights: RightsSettings | None = None,
) -> Auth[ALBUser]:
    extra: dict[str, Any] = {"rights": rights} if rights is not None else {}
    return Auth(
        user_model=ALBUser,
        identifier_model=ALBIdentifier,
        token_model=ALBToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(social_model=ALBSocial),
        tokens=TokenSettings(
            backends=[
                Backend(
                    HeaderTransport(ALB_HEADER),
                    strategy,
                    credential_source="gateway",
                )
            ]
        ),
        mfa=MFARealm.disabled(),
        **extra,
    )


@asynccontextmanager
async def serve_alb(
    tmp_path: Path,
    alb: LocalALBKeys,
    *,
    clock: ProviderClock | None = None,
    user: Lookup | Create | None = None,
    scopes: tuple[Right, ...] | None = (Right.READ, Right.EDIT),
    rights: RightsSettings | None = None,
    **strategy_kwargs: Any,
) -> AsyncIterator[tuple[Auth[ALBUser], ALBUser, AWSALBStrategy, str]]:
    async with (
        init(ALBUser, ALBIdentifier, ALBToken, ALBSocial),
        serve_routes(tmp_path, alb.route) as (base, http_transport),
    ):
        clock_kwargs: dict[str, Any] = {}
        if clock is not None:
            clock_kwargs["_clock"] = clock.now
            clock_kwargs["_monotonic"] = clock.monotonic
        strategy = AWSALBStrategy(
            region=ALB_REGION,
            expected_signer=ALB_ARN,
            user=user if user is not None else Lookup(ALB_PROVIDER),
            scopes=scopes,
            transport=http_transport,
            key_base_url=base,
            **clock_kwargs,
            **strategy_kwargs,
        )
        auth = _build_alb_auth(strategy, rights=rights)
        registered = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=None,
            roles=["editor"] if rights is not None else [],
        )
        await auth.link_account(
            registered,
            ProviderIdentity(provider=ALB_PROVIDER, subject="alb-user-1"),
        )
        yield auth, registered, strategy, base


# -- setup validation ------------------------------------------------------


def test_aws_alb_strategy_validates_setup_and_gives_hints() -> None:
    strategy = AWSALBStrategy(
        region="us-east-1",
        expected_signer=ALB_ARN,
        provider=ALB_PROVIDER,
    )
    assert strategy.region == "us-east-1"
    assert strategy.expected_signer == ALB_ARN
    assert (
        strategy.key_base_url
        == "https://public-keys.auth.elb.us-east-1.amazonaws.com"
    )

    for bad_region in (
        "",
        "US-EAST-1",
        "us-east-1/evil",
        "us-east-1?x=1",
        "../us-east-1",
        "us east 1",
        "us-east",
        "us-east-1.evil.com",
    ):
        with pytest.raises(JWTSetupError, match="region") as region_err:
            AWSALBStrategy(
                region=bad_region,
                expected_signer=ALB_ARN,
                provider=ALB_PROVIDER,
            )
        assert region_err.value.beanie_hint is not None
        assert "region" in region_err.value.beanie_hint.lower()

    for bad_signer in ("", "   "):
        with pytest.raises(JWTSetupError, match="expected_signer") as sig_err:
            AWSALBStrategy(
                region="us-east-1",
                expected_signer=bad_signer,
                provider=ALB_PROVIDER,
            )
        assert sig_err.value.beanie_hint is not None
        assert "expected_signer" in sig_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="user=Lookup") as user_err:
        AWSALBStrategy(region="us-east-1", expected_signer=ALB_ARN)
    assert user_err.value.beanie_hint is not None
    assert "Lookup" in user_err.value.beanie_hint

    for bad_url in (
        "http://public-keys.auth.elb.us-east-1.amazonaws.com",
        "ftp://keys.example.test",
        "",
    ):
        with pytest.raises(JWTSetupError, match="https") as url_err:
            AWSALBStrategy(
                region="us-east-1",
                expected_signer=ALB_ARN,
                provider=ALB_PROVIDER,
                key_base_url=bad_url,
            )
        assert url_err.value.beanie_hint is not None
        assert "https" in url_err.value.beanie_hint.lower()

    for bad_leeway in (
        timedelta(seconds=-1),
        timedelta(minutes=5, seconds=1),
        cast(Any, 60),
    ):
        with pytest.raises(JWTSetupError, match="leeway") as leeway_err:
            AWSALBStrategy(
                region="us-east-1",
                expected_signer=ALB_ARN,
                provider=ALB_PROVIDER,
                leeway=bad_leeway,
            )
        assert "0 to 5 minutes" in str(leeway_err.value)
        assert leeway_err.value.beanie_hint is not None
        assert "timedelta" in leeway_err.value.beanie_hint

    with pytest.raises(JWTSetupError, match="scopes") as scope_err:
        AWSALBStrategy(
            region="us-east-1",
            expected_signer=ALB_ARN,
            provider=ALB_PROVIDER,
            scopes=cast(Any, "read"),
        )
    assert "right enum" in str(scope_err.value)
    assert scope_err.value.beanie_hint is not None
    assert "StrEnum" in scope_err.value.beanie_hint


# -- valid assertions, typ omitted, scopes & caching -----------------------


async def test_valid_padded_aws_alb_assertion_without_aud_or_typ_authenticates(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    # Real AWS ALB assertions have no `aud` claim and no `typ` header, and
    # pad base64url segments with `=`. Ensure all three segments carry `=`.
    token = alb.assertion(
        padded=True,
        typ=None,
        header_extra={"client": "alb-client-12"},
        name="Ann",
    )
    head_part, body_part, sig_part = token.split(".")
    assert "=" in head_part
    assert "=" in body_part
    assert "=" in sig_part

    async with serve_alb(tmp_path, alb) as (auth, user, _strategy, _base):
        result = await auth.identify(_alb_request(token))
        assert result.principal is not None
        assert result.principal.user.id == user.id
        assert result.principal.method == "external"
        assert result.principal.limit == TokenLimit(
            mode=Mode.FULL, rights=frozenset({Right.READ, Right.EDIT})
        )

        # Case-insensitive header, explicit typ="JWT", and unpadded token work.
        unpadded = alb.assertion(padded=False, typ="JWT")
        assert "=" not in unpadded
        second = await auth.identify(
            _alb_request(unpadded, header="X-AMZN-OIDC-DATA")
        )
        assert second.principal is not None
        assert second.principal.user.id == user.id
        # Same kid was served from cache without a second HTTP fetch.
        assert alb.requested_paths == [f"/{ALB_KID}"]


async def test_aws_alb_scopes_default_fail_closed_and_claim_narrowing(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    async with serve_alb(tmp_path, alb, scopes=None) as (
        auth_none,
        _user,
        _strategy,
        _base,
    ):
        found = await auth_none.identify(_alb_request(alb.assertion()))
        assert found.principal is not None
        assert found.principal.limit == TokenLimit(
            mode=Mode.FULL, rights=frozenset()
        )

    async with serve_alb(tmp_path, alb, scopes=(Right.READ, Right.EDIT)) as (
        auth_scoped,
        _user,
        _strategy,
        _base,
    ):
        by_scope = await auth_scoped.identify(
            _alb_request(alb.assertion(scope="read openid"))
        )
        assert by_scope.principal is not None
        assert by_scope.principal.limit == TokenLimit(
            mode=Mode.FULL, rights=frozenset({Right.READ})
        )

        by_scp = await auth_scoped.identify(
            _alb_request(alb.assertion(scp=[Right.EDIT.value]))
        )
        assert by_scp.principal is not None
        assert by_scp.principal.limit == TokenLimit(
            mode=Mode.FULL, rights=frozenset({Right.EDIT})
        )


async def test_aws_alb_caches_keys_per_kid_rotates_and_refreshes_after_ttl(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    clock = ProviderClock()
    now = int(clock.now().timestamp())
    next_key = alb.add_ec_key(ALB_KID_NEXT)
    async with serve_alb(
        tmp_path, alb, clock=clock, key_ttl=timedelta(minutes=5)
    ) as (auth, user, _strategy, _base):
        # Two concurrent requests on a cold cache coalesce into one HTTP fetch.
        first, second = await asyncio.gather(
            auth.identify(_alb_request(alb.assertion(kid=ALB_KID, now=now))),
            auth.identify(_alb_request(alb.assertion(kid=ALB_KID, now=now))),
        )
        rotated = await auth.identify(
            _alb_request(
                alb.assertion(kid=ALB_KID_NEXT, key=next_key, now=now)
            )
        )
        assert first.principal is not None
        assert second.principal is not None
        assert rotated.principal is not None
        assert rotated.principal.user.id == user.id
        assert alb.requested_paths == [f"/{ALB_KID}", f"/{ALB_KID_NEXT}"]

        # Advance monotonic clock past key_ttl -> must re-fetch ALB_KID.
        clock.advance(seconds=301)
        refreshed = await auth.identify(
            _alb_request(
                alb.assertion(kid=ALB_KID, now=int(clock.now().timestamp()))
            )
        )
        assert refreshed.principal is not None
        assert alb.requested_paths == [
            f"/{ALB_KID}",
            f"/{ALB_KID_NEXT}",
            f"/{ALB_KID}",
        ]


async def test_aws_alb_create_mapping_provisions_new_user(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    editor_role = Role(
        name="editor", rights=frozenset({Right.READ, Right.EDIT})
    )
    rights = RightsSettings(roles=[editor_role])
    async with serve_alb(
        tmp_path,
        alb,
        rights=rights,
        user=Create(
            ALB_PROVIDER,
            policy=LinkPolicy(create=True, link_by_email=True),
            group_roles={"editors": editor_role},
        ),
    ) as (auth, _existing, _strategy, _base):
        token = alb.assertion(
            sub="alb-new-user",
            email="new-alb@example.com",
            email_verified=True,
            groups=["editors"],
        )
        found = await auth.identify(_alb_request(token))
        assert found.principal is not None
        assert found.principal.method == "external"
        assert "editor" in found.principal.user.roles

        # Malformed groups claim fails closed (OAuthError -> INVALID).
        bad_groups = await auth.identify(
            _alb_request(
                alb.assertion(
                    sub="alb-bad-groups",
                    email="bad-groups@example.com",
                    email_verified=True,
                    groups="not-a-list",
                )
            )
        )
        assert bad_groups.principal is None
        assert bad_groups.reason == IdentifyReason.INVALID

        # Verified email from ALB colliding with an unverified local account
        # fails closed (IdentityConflictError -> INVALID).
        conflict = await auth.identify(
            _alb_request(
                alb.assertion(
                    sub="alb-conflict-user",
                    email="ann@example.com",
                    email_verified=True,
                    groups=["editors"],
                )
            )
        )
        assert conflict.principal is None
        assert conflict.reason == IdentifyReason.INVALID

    # Create without group_roles also provisions a user cleanly.
    async with serve_alb(
        tmp_path,
        alb,
        user=Create(ALB_PROVIDER, policy=LinkPolicy(create=True)),
    ) as (auth_plain, _existing_plain, _strategy_plain, _base_plain):
        plain = await auth_plain.identify(
            _alb_request(
                alb.assertion(
                    sub="alb-plain-user",
                    email="plain-alb@example.com",
                    email_verified=True,
                )
            )
        )
        assert plain.principal is not None
        assert plain.principal.method == "external"


# -- refusal cases: signer, alg, kid SSRF, malformed tokens & claims -------


async def test_aws_alb_refuses_wrong_or_missing_signer(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    async with serve_alb(tmp_path, alb) as (auth, _user, _strategy, _base):
        wrong = await auth.identify(
            _alb_request(alb.assertion(signer=OTHER_ALB_ARN))
        )
        missing = await auth.identify(_alb_request(alb.assertion(signer=None)))
        assert wrong.principal is None
        assert wrong.reason == IdentifyReason.INVALID
        assert missing.principal is None
        assert missing.reason == IdentifyReason.INVALID
        # Signer mismatch is rejected before fetching any key.
        assert alb.requested_paths == []


async def test_aws_alb_refuses_non_es256_algorithms_and_key_headers(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    alb.keys["rsa-kid"] = _public_pem(rsa_key)
    now = int(time.time())
    base_claims = {"sub": "alb-user-1", "exp": now + 600}

    rs256_tok = _sign_rs256_raw(
        rsa_key,
        {"alg": "RS256", "kid": "rsa-kid", "signer": ALB_ARN},
        base_claims,
    )
    hs256_tok = _sign_hs256_raw(
        b"super-secret-key-at-least-32-bytes!",
        {"alg": "HS256", "kid": ALB_KID, "signer": ALB_ARN},
        base_claims,
    )
    none_head = _b64url(
        json.dumps(
            {"alg": "none", "kid": ALB_KID, "signer": ALB_ARN}
        ).encode(),
        padded=True,
    )
    none_body = _b64url(json.dumps(base_claims).encode(), padded=True)
    none_tok = f"{none_head}.{none_body}."
    es384_tok = alb.assertion(alg="ES384")
    jwk_inject_tok = alb.assertion(
        header_extra={"jwk": {"kty": "EC", "crv": "P-256"}}
    )
    crit_tok = alb.assertion(header_extra={"crit": ["exp"]})

    async with serve_alb(tmp_path, alb) as (auth, _user, _strategy, _base):
        for bad_token in (
            rs256_tok,
            hs256_tok,
            none_tok,
            es384_tok,
            jwk_inject_tok,
            crit_tok,
        ):
            res = await auth.identify(_alb_request(bad_token))
            assert res.principal is None
            assert res.reason == IdentifyReason.INVALID
        assert alb.requested_paths == []


async def test_aws_alb_refuses_invalid_and_path_traversal_kids_without_http_fetch(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    bad_kids = (
        "",
        "..",
        "../secret",
        "a/b",
        "kid?foo=bar",
        "kid#frag",
        "kid with space",
        "kid%2f..",
        "kid\\win",
    )
    async with serve_alb(tmp_path, alb) as (auth, _user, _strategy, _base):
        for bad_kid in bad_kids:
            tok = alb.assertion(kid=bad_kid)
            res = await auth.identify(_alb_request(tok))
            assert res.principal is None
            assert res.reason == IdentifyReason.INVALID
        assert alb.requested_paths == []


async def test_aws_alb_refuses_malformed_structure_and_bad_base64_without_fetch(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    valid = alb.assertion()
    head, body, sig = valid.split(".")
    list_header = _sign_es256_bytes(
        alb.key, b"[1,2,3]", b'{"sub":"alb-user-1","exp":9999999999}'
    )
    oversized = f"{head}.{body}.{'A' * 9000}"

    malformed_tokens = (
        "a.b",
        "a.b.c.d",
        "...",
        list_header,
        oversized,
        f"bad+char.{body}.{sig}",
        f"bad/char.{body}.{sig}",
        f"{head.rstrip('=')}===.{body}.{sig}",
        f"abc==.{body}.{sig}",
        f"ab=cd.{body}.{sig}",
        f"{head} .{body}.{sig}",
        f"a.{body}.{sig}",  # len % 4 == 1
    )
    async with serve_alb(tmp_path, alb) as (auth, _user, _strategy, _base):
        for bad_token in malformed_tokens:
            res = await auth.identify(_alb_request(bad_token))
            assert res.principal is None
            assert res.reason == IdentifyReason.INVALID
        assert alb.requested_paths == []


async def test_aws_alb_refuses_malformed_claims_and_enforces_leeway_boundary(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    clock = ProviderClock()
    now = int(clock.now().timestamp())
    valid_head = json.dumps(
        {"alg": "ES256", "kid": ALB_KID, "signer": ALB_ARN},
        separators=(",", ":"),
    ).encode("utf-8")

    non_object_payload = _sign_es256_bytes(alb.key, valid_head, b'"hello"')
    nan_exp = _sign_es256_bytes(
        alb.key, valid_head, b'{"sub":"alb-user-1","exp":NaN}'
    )
    inf_exp = _sign_es256_bytes(
        alb.key, valid_head, b'{"sub":"alb-user-1","exp":Infinity}'
    )

    async with serve_alb(
        tmp_path, alb, clock=clock, leeway=timedelta(seconds=10)
    ) as (auth, _user, _strategy, _base):
        # Within custom 10s leeway -> accepted.
        within = await auth.identify(
            _alb_request(alb.assertion(now=now, exp=now - 5))
        )
        assert within.principal is not None

        # Past custom 10s leeway -> EXPIRED.
        past = await auth.identify(
            _alb_request(alb.assertion(now=now, exp=now - 15))
        )
        assert past.principal is None
        assert past.reason == IdentifyReason.EXPIRED

        # Missing payload exp (even though header has exp), malformed numeric
        # dates, future nbf/iat, bad sub types/length, non-object payload.
        invalid_tokens = (
            alb.assertion(now=now, exp=None),
            alb.assertion(now=now, exp="soon"),
            alb.assertion(now=now, nbf=now + 120),
            alb.assertion(now=now, iat=now + 120),
            alb.assertion(now=now, sub="x" * 256),
            alb.assertion(now=now, sub=123),
            non_object_payload,
            nan_exp,
            inf_exp,
        )
        for bad_token in invalid_tokens:
            res = await auth.identify(_alb_request(bad_token))
            assert res.principal is None
            assert res.reason == IdentifyReason.INVALID


async def test_aws_alb_refuses_expired_missing_bad_sig_unknown_and_disabled(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    clock = ProviderClock()
    now = int(clock.now().timestamp())
    other_key = ec.generate_private_key(ec.SECP256R1())

    async with serve_alb(tmp_path, alb, clock=clock) as (
        auth,
        user,
        _strategy,
        _base,
    ):
        missing = await auth.identify(_alb_request(None))
        assert missing.principal is None
        assert missing.reason == IdentifyReason.NONE
        assert missing.credential is None

        expired = await auth.identify(
            _alb_request(alb.assertion(now=now, exp=now - 120))
        )
        assert expired.principal is None
        assert expired.reason == IdentifyReason.EXPIRED

        bad_sig = await auth.identify(
            _alb_request(alb.assertion(now=now, key=other_key))
        )
        assert bad_sig.principal is None
        assert bad_sig.reason == IdentifyReason.INVALID

        unknown = await auth.identify(
            _alb_request(alb.assertion(now=now, sub="stranger"))
        )
        assert unknown.principal is None
        assert unknown.reason == IdentifyReason.INVALID

        empty_sub = await auth.identify(
            _alb_request(alb.assertion(now=now, sub=""))
        )
        assert empty_sub.principal is None
        assert empty_sub.reason == IdentifyReason.INVALID

        await user.set({ALBUser.is_active: False})
        disabled = await auth.identify(_alb_request(alb.assertion(now=now)))
        assert disabled.principal is None
        assert disabled.reason == IdentifyReason.INVALID


async def test_aws_alb_handles_key_fetch_404_redirect_failure_and_bad_pem(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    alb.status_by_kid["down-kid"] = 503
    alb.redirect_kids.add("redirect-kid")
    alb.keys["corrupt-kid"] = b"not a valid PEM public key"
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    alb.keys["rsa-pem-kid"] = _public_pem(rsa_key)
    p384_key = ec.generate_private_key(ec.SECP384R1())
    alb.keys["p384-pem-kid"] = _public_pem(p384_key)
    k256_key = ec.generate_private_key(ec.SECP256K1())
    alb.keys["k256-pem-kid"] = _public_pem(k256_key)

    async with serve_alb(tmp_path, alb) as (auth, _user, _strategy, _base):
        unknown_kid = await auth.identify(
            _alb_request(alb.assertion(kid="missing-valid-kid-1"))
        )
        assert unknown_kid.principal is None
        assert unknown_kid.reason == IdentifyReason.INVALID

        down = await auth.identify(_alb_request(alb.assertion(kid="down-kid")))
        assert down.principal is None
        assert down.reason == IdentifyReason.UNAVAILABLE

        redirected = await auth.identify(
            _alb_request(alb.assertion(kid="redirect-kid"))
        )
        assert redirected.principal is None
        assert redirected.reason == IdentifyReason.UNAVAILABLE

        corrupt = await auth.identify(
            _alb_request(alb.assertion(kid="corrupt-kid"))
        )
        assert corrupt.principal is None
        assert corrupt.reason == IdentifyReason.UNAVAILABLE

        rsa_pem = await auth.identify(
            _alb_request(alb.assertion(kid="rsa-pem-kid"))
        )
        assert rsa_pem.principal is None
        assert rsa_pem.reason == IdentifyReason.INVALID

        p384_pem = await auth.identify(
            _alb_request(alb.assertion(kid="p384-pem-kid"))
        )
        assert p384_pem.principal is None
        assert p384_pem.reason == IdentifyReason.INVALID

        # A valid signature from a non-P-256 256-bit curve (secp256k1) is still
        # refused because AWS ALB requires P-256 (SECP256R1) only.
        k256_pem = await auth.identify(
            _alb_request(alb.assertion(kid="k256-pem-kid", key=k256_key))
        )
        assert k256_pem.principal is None
        assert k256_pem.reason == IdentifyReason.INVALID


async def test_aws_alb_fastapi_gateway_header_and_error_hints(
    tmp_path: Path,
) -> None:
    alb = LocalALBKeys()
    alb.status_by_kid["down-kid"] = 503
    rights = RightsSettings(
        roles=[Role(name="editor", rights=frozenset({Right.READ, Right.EDIT}))]
    )
    async with serve_alb(tmp_path, alb, rights=rights) as (
        auth,
        _user,
        _strategy,
        _base,
    ):
        fa = FastAPIAuth(auth)
        can_edit = fa.require(Right.EDIT)
        app = FastAPI()
        add_beanie_error_handlers(app)

        @app.post("/items")
        async def create_item(
            user: Annotated[ALBUser, Depends(can_edit)],
        ) -> dict[str, bool]:
            return {"ok": True}

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://test",
        ) as client:
            ok_reply = await client.post(
                "/items", headers={ALB_HEADER: alb.assertion()}
            )
            down_reply = await client.post(
                "/items", headers={ALB_HEADER: alb.assertion(kid="down-kid")}
            )
        assert ok_reply.status_code == 200
        assert down_reply.status_code == 503
        detail = down_reply.json()["detail"]
        assert detail["code"] == "auth_service_unavailable"
        assert detail["message"] == "the service is not available"
        assert detail["hint"] == "Try again later."


# -- ExternalJWTStrategy stays strict on padded base64 ---------------------


async def test_external_jwt_strategy_still_rejects_padded_base64(
    tmp_path: Path,
) -> None:
    ec_jwk = ECKey.generate_key("P-256", {"kid": "strict-ec-1"})
    issuer = "https://strict-idp.example.com/"
    audience = "strict-api"

    def route(path: str) -> Respond:
        if path != "/jwks":
            return answer("404 Not Found", b"")
        body = json.dumps({"keys": [ec_jwk.as_dict(private=False)]}).encode()
        return answer("200 OK", body, "Content-Type: application/jwk-set+json")

    async with (
        init(ALBUser, ALBIdentifier, ALBToken, ALBSocial),
        serve_routes(tmp_path, route) as (base, http_transport),
    ):
        strategy = ExternalJWTStrategy.from_url(
            f"{base}/jwks",
            issuer=issuer,
            audience=audience,
            user=Lookup("strict-idp"),
            algorithms=("ES256",),
            typ=("JWT",),
            transport=http_transport,
        )
        auth = Auth(
            user_model=ALBUser,
            identifier_model=ALBIdentifier,
            token_model=ALBToken,
            identifiers=[Identifiers.email()],
            social=SocialSettings(social_model=ALBSocial),
            tokens=TokenSettings(
                backends=[
                    Backend(
                        HeaderTransport("X-Strict-Jwt"),
                        strategy,
                        credential_source="gateway",
                    )
                ]
            ),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "strict@example.com"}, password=None
        )
        await auth.link_account(
            user,
            ProviderIdentity(provider="strict-idp", subject="strict-user-1"),
        )
        now = int(time.time())
        header = {"alg": "ES256", "kid": "strict-ec-1", "typ": "JWT"}
        claims = {
            "iss": issuer,
            "aud": audience,
            "sub": "strict-user-1",
            "iat": now,
            "exp": now + 600,
        }
        unpadded = jws.serialize_compact(
            header,
            json.dumps(claims).encode(),
            ec_jwk,
            algorithms=["ES256"],
        )
        assert "=" not in unpadded
        ok = await auth.identify(_alb_request(unpadded, header="X-Strict-Jwt"))
        assert ok.principal is not None
        assert ok.principal.user.id == user.id

        assert isinstance(ec_jwk.raw_value, ec.EllipticCurvePrivateKey)
        padded = _sign_es256_alb(ec_jwk.raw_value, header, claims, padded=True)
        assert "=" in padded
        rejected = await auth.identify(
            _alb_request(padded, header="X-Strict-Jwt")
        )
        assert rejected.principal is None
        assert rejected.reason == IdentifyReason.INVALID
