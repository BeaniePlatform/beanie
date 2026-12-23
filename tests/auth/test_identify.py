"""RequestInfo, transports, Identified contract, strategies, and Auth.identify reasons."""

import base64
import dataclasses
import hashlib
import hmac
import struct
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from joserfc.jwk import RSAKey

import beanie.auth
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    MFA,
    AccessRefresh,
    Auth,
    AuthResult,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    BearerTransport,
    CookieTransport,
    Credential,
    Factor,
    HeaderTransport,
    Identified,
    Identifier,
    Identifiers,
    IdentifyReason,
    Issued,
    JWTConfig,
    JWTStrategy,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.exceptions import AuthSetupError, BeanieError
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_SECRET,
    DEFAULT_START,
    EXTERNAL_PROVIDER,
    LocalIdP,
    ProviderClock,
    serve_idp,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
SAMPLE_SECRET = "bns_" + "s3cret-value-" * 4
SAMPLE_CREDENTIAL = Credential(value=SAMPLE_SECRET, transport="bearer")


class IdentifyMember(User):
    company: str = ""


class IdentifyIdentifier(Identifier):
    pass


class IdentifyToken(Token):
    pass


class IdentifySocial(SocialAccount):
    pass


class Clock:
    def __init__(self) -> None:
        self.now = DEFAULT_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


def basic_header(user: str, password: str) -> str:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return f"Basic {raw}"


def basic_req(user: str, password: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": basic_header(user, password)})


def bearer_req(secret: str) -> RequestInfo:
    return RequestInfo(headers={"authorization": f"Bearer {secret}"})


def cookie_req(secret: str, name: str = "sid") -> RequestInfo:
    return RequestInfo(cookies={name: secret})


def make_auth(
    clock: Clock,
    *,
    backends: list[Backend] | None = None,
    jwt: JWTConfig | None = None,
    social_model: type[SocialAccount] | None = None,
) -> Auth[IdentifyMember]:
    token_kwargs: dict[str, Any] = {
        "policies": {
            "web": Session(
                idle=timedelta(hours=2), absolute=timedelta(hours=10)
            ),
            "script": Bearer(ttl=timedelta(hours=1)),
            "never": Bearer(ttl=None),
            "mobile": AccessRefresh(
                access_format="jwt" if jwt is not None else "opaque"
            ),
        },
        "jwt": jwt,
    }
    if backends is not None:
        token_kwargs["backends"] = backends
    return Auth(
        user_model=IdentifyMember,
        identifier_model=IdentifyIdentifier,
        token_model=IdentifyToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        throttle=LoginThrottle(per_user=2, window=60, clock=lambda: 0.0),
        tokens=TokenSettings(**token_kwargs),
        social=(
            SocialSettings(social_model=social_model)
            if social_model is not None
            else SocialSettings()
        ),
        rights=RightsSettings(
            roles=[
                Role(name="viewer", rights={Right.READ}),
                Role(name="editor", rights={Right.READ, Right.EDIT}),
            ]
        ),
        mfa=MFARealm.disabled(),
    )


# -- RequestInfo and Transports ---------------------------------------------------------


def test_request_info_headers_and_user_agent() -> None:
    request = RequestInfo(
        headers={"Authorization": "Bearer x", "User-Agent": "Firefox"}
    )
    assert request.header("authorization") == "Bearer x"
    assert request.header("AUTHORIZATION") == "Bearer x"
    assert request.header("x-missing") is None
    assert request.user_agent == "Firefox"
    assert RequestInfo().user_agent is None


def test_transports_extract_and_ignore_malformed_inputs() -> None:
    cookie = CookieTransport("sid")
    got_cookie = cookie.extract(RequestInfo(cookies={"sid": "abc"}))
    assert got_cookie is not None
    assert (got_cookie.value, got_cookie.transport) == ("abc", "cookie")
    assert cookie.extract(RequestInfo(cookies={"other": "abc"})) is None
    assert cookie.extract(RequestInfo(cookies={"sid": ""})) is None

    for header in ("Bearer abc", "bearer abc", "BEARER abc", "Bearer   abc "):
        got = BearerTransport().extract(
            RequestInfo(headers={"authorization": header})
        )
        assert got is not None
        assert (got.value, got.transport) == ("abc", "bearer")
    for bad in ("", "Bearer", "Bearer ", "Basic abc", "Token abc", "abc"):
        assert (
            BearerTransport().extract(
                RequestInfo(headers={"authorization": bad})
            )
            is None
        )

    got_basic = BasicTransport().extract(basic_req("ann", "se:cret"))
    assert got_basic is not None
    assert (got_basic.username, got_basic.value, got_basic.transport) == (
        "ann",
        "se:cret",
        "basic",
    )
    for bad_basic in (
        "Basic",
        "Basic !!!",
        "Basic " + base64.b64encode(b"nocolon").decode(),
    ):
        assert (
            BasicTransport().extract(
                RequestInfo(headers={"authorization": bad_basic})
            )
            is None
        )

    header_t = HeaderTransport("X-API-Key")
    got_h = header_t.extract(RequestInfo(headers={"x-api-key": "abc"}))
    assert got_h is not None
    assert (got_h.value, got_h.transport) == ("abc", "header")
    assert header_t.extract(RequestInfo()) is None


# -- Identified & IdentifyReason value contract -----------------------------------------


def test_identified_and_identify_reason_contract() -> None:
    assert "Identified" in beanie.auth.__all__
    assert "IdentifyReason" in beanie.auth.__all__
    assert {m.name for m in IdentifyReason} == {
        "NONE",
        "INVALID",
        "EXPIRED",
        "THROTTLED",
        "SECOND_FACTOR",
        "UNAVAILABLE",
    }
    for member in IdentifyReason:
        assert member == member.name.lower()
        assert isinstance(member, str)

    assert [f.name for f in dataclasses.fields(Identified)] == [
        "principal",
        "reason",
        "credential",
        "retry_after",
    ]

    principal = AuthResult(
        user=IdentifyMember.model_construct(company="Acme"), method="session"
    )
    ok = Identified(principal, None, SAMPLE_CREDENTIAL, None)
    assert ok.principal is principal
    assert ok.reason is None
    assert ok.credential is SAMPLE_CREDENTIAL
    assert ok.retry_after is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        cast(Any, ok).reason = IdentifyReason.INVALID

    assert Identified(None, IdentifyReason.NONE, None, None).credential is None
    assert (
        Identified(
            None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, 12.5
        ).retry_after
        == 12.5
    )
    assert (
        Identified(
            None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, None
        ).retry_after
        is None
    )
    assert (
        Identified(
            None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, 15.0
        ).retry_after
        == 15.0
    )

    # Secrets and passwords never appear in repr or str
    refused = Identified(None, IdentifyReason.INVALID, SAMPLE_CREDENTIAL, None)
    assert SAMPLE_SECRET not in repr(refused)
    assert SAMPLE_SECRET not in repr(SAMPLE_CREDENTIAL)
    assert SAMPLE_SECRET not in str(refused)
    basic_cred = Credential(
        value="hunter2-password", transport="basic", username="ann"
    )
    assert "hunter2-password" not in repr(
        Identified(None, IdentifyReason.INVALID, basic_cred, None)
    )

    # Contradictions raise AuthSetupError with specific message and hint
    bad_cases: list[tuple[tuple[Any, ...], str, str]] = [
        (
            (principal, IdentifyReason.INVALID, SAMPLE_CREDENTIAL, None),
            "cannot both be set",
            "reason None",
        ),
        (
            (None, None, SAMPLE_CREDENTIAL, None),
            "cannot both be set",
            "reason None",
        ),
        (
            (None, IdentifyReason.NONE, SAMPLE_CREDENTIAL, None),
            "no credential",
            "credential None",
        ),
        (
            (None, IdentifyReason.INVALID, None, None),
            "names the credential",
            "Credential",
        ),
        (
            (principal, None, None, None),
            "names the credential",
            "Credential",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, None),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, 0),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, -1),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, "5"),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, float("inf")),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, float("nan")),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, True),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.THROTTLED, SAMPLE_CREDENTIAL, 10**400),
            "THROTTLED needs retry_after",
            "wait",
        ),
        (
            (None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, 0),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, -1),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, True),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, 10**400),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (None, IdentifyReason.UNAVAILABLE, SAMPLE_CREDENTIAL, "5"),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (
                None,
                IdentifyReason.UNAVAILABLE,
                SAMPLE_CREDENTIAL,
                float("inf"),
            ),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (
                None,
                IdentifyReason.UNAVAILABLE,
                SAMPLE_CREDENTIAL,
                float("nan"),
            ),
            "UNAVAILABLE retry_after must be",
            "wait",
        ),
        (
            (None, IdentifyReason.INVALID, SAMPLE_CREDENTIAL, 5.0),
            "retry_after belongs to THROTTLED or UNAVAILABLE only",
            "retry_after None",
        ),
        (
            (principal, None, SAMPLE_CREDENTIAL, 5.0),
            "retry_after belongs to THROTTLED or UNAVAILABLE only",
            "retry_after None",
        ),
        (
            (None, "invalid", SAMPLE_CREDENTIAL, None),
            "is not an IdentifyReason",
            "IdentifyReason",
        ),
    ]
    for args, expected_msg, expected_hint in bad_cases:
        with pytest.raises(AuthSetupError, match=expected_msg) as caught:
            Identified(*args)
        assert isinstance(caught.value, BeanieError)
        assert caught.value.beanie_hint is not None
        assert expected_hint in caught.value.beanie_hint


# -- Strategies, sliding, reasons, and backend chains on real MongoDB -------------------


async def test_session_and_token_identify_sliding_expiry_and_reasons() -> None:
    clock = Clock()
    auth = make_auth(
        clock,
        backends=[
            Backend(CookieTransport("sid"), SessionStrategy()),
            Backend(BearerTransport(), TokenStrategy()),
        ],
    )
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )

        # Missing / empty credentials -> NONE
        for req in (
            RequestInfo(),
            RequestInfo(cookies={"sid": ""}),
            RequestInfo(headers={"authorization": "Bearer "}),
            RequestInfo(headers={"authorization": "Bearer"}),
            RequestInfo(headers={"authorization": "Basic abc"}),
            RequestInfo(cookies={"other": "x"}),
        ):
            found = await auth.identify(req)
            assert isinstance(found, Identified)
            assert found.principal is None
            assert found.reason == IdentifyReason.NONE
            assert found.credential is None

        # Valid session + sliding up to absolute limit + last_used throttling
        web = await auth.login(ann, policy="web")
        assert isinstance(web, Issued)
        found = await auth.identify(cookie_req(web.token))
        assert found.reason is None
        assert found.principal is not None
        assert found.principal.user.id == ann.id
        assert found.principal.method == "session"
        assert found.credential is not None
        assert found.credential.cookie == "sid"

        for _ in range(4):
            clock.advance(hours=1, minutes=30)
            assert (
                await auth.identify(cookie_req(web.token))
            ).principal is not None
        row = await auth.lookup(web.token)
        assert row is not None
        assert row.expires_at is not None
        assert row.expires_at.replace(tzinfo=UTC) == (
            DEFAULT_START + timedelta(hours=8)
        )

        # last_used is not updated within 1 minute
        first_used = row.last_used
        clock.advance(seconds=5)
        assert (
            await auth.identify(cookie_req(web.token))
        ).principal is not None
        after_5s = await auth.lookup(web.token)
        assert after_5s is not None
        assert after_5s.last_used == first_used

        # Past absolute limit (10 hours) -> EXPIRED
        clock.advance(hours=5)
        expired_web = await auth.identify(cookie_req(web.token))
        assert expired_web.principal is None
        assert expired_web.reason == IdentifyReason.EXPIRED

        # Unknown / logged out / inactive / wrong transport -> INVALID
        bad_cookie = await auth.identify(cookie_req("bns_" + "x" * 40))
        assert bad_cookie.reason == IdentifyReason.INVALID
        assert "x" * 40 not in repr(bad_cookie)

        web2 = await auth.login(ann, policy="web")
        assert isinstance(web2, Issued)
        assert (
            await auth.identify(bearer_req(web2.token))
        ).reason == IdentifyReason.INVALID
        await auth.logout(web2.token)
        assert (
            await auth.identify(cookie_req(web2.token))
        ).reason == IdentifyReason.INVALID

        # API token limit narrowing & expiry
        limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
        script = await auth.login(ann, policy="script", limit=limit)
        assert isinstance(script, Issued)
        api_found = await auth.identify(bearer_req(script.token))
        assert api_found.principal is not None
        assert api_found.principal.method == "api"
        assert api_found.principal.limit == limit
        assert auth.can(ann, Right.EDIT)
        assert auth.can(api_found.principal, Right.READ)
        assert not auth.can(api_found.principal, Right.EDIT)

        clock.advance(hours=2)
        assert (
            await auth.identify(bearer_req(script.token))
        ).reason == IdentifyReason.EXPIRED

        # Refresh token refused as bearer
        mobile = await auth.login(ann, policy="mobile")
        assert isinstance(mobile, Issued)
        assert mobile.refresh_token is not None
        assert (
            await auth.identify(bearer_req(mobile.token))
        ).principal.method == "access"
        assert (
            await auth.identify(bearer_req(mobile.refresh_token))
        ).reason == IdentifyReason.INVALID

        # Inactive user -> INVALID
        web3 = await auth.login(ann, policy="web")
        assert isinstance(web3, Issued)
        await ann.set({IdentifyMember.is_active: False})
        assert (
            await auth.identify(cookie_req(web3.token))
        ).reason == IdentifyReason.INVALID


async def test_bad_bearer_vetoes_good_cookie_without_touching_session() -> (
    None
):
    clock = Clock()
    auth = make_auth(
        clock,
        backends=[
            Backend(CookieTransport("sid"), SessionStrategy()),
            Backend(BearerTransport(), TokenStrategy()),
        ],
    )
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        web = await auth.login(ann, policy="web")
        script = await auth.login(bob, policy="script")
        assert isinstance(web, Issued)
        assert isinstance(script, Issued)

        # Good cookie + good bearer -> first backend (cookie) wins
        both_good = await auth.identify(
            RequestInfo(
                cookies={"sid": web.token},
                headers={"authorization": f"Bearer {script.token}"},
            )
        )
        assert both_good.principal is not None
        assert both_good.principal.user.id == ann.id

        # Bad bearer + good cookie -> refused, and session last_used untouched
        row_before = await IdentifyToken.find_one(
            IdentifyToken.user_id == ann.id
        )
        assert row_before is not None
        last_used_before = row_before.last_used
        clock.advance(minutes=30)
        bad_bearer = await auth.identify(
            RequestInfo(
                cookies={"sid": web.token},
                headers={"authorization": "Bearer bna_" + "x" * 40},
            )
        )
        assert bad_bearer.principal is None
        assert bad_bearer.reason == IdentifyReason.INVALID
        assert bad_bearer.credential is not None
        assert bad_bearer.credential.transport == "bearer"
        row_after = await IdentifyToken.find_one(
            IdentifyToken.user_id == ann.id
        )
        assert row_after is not None
        assert row_after.last_used == last_used_before

        # Expired bearer + good cookie -> EXPIRED
        clock.advance(hours=2)
        fresh_web = await auth.login(ann, policy="web")
        assert isinstance(fresh_web, Issued)
        exp_bearer = await auth.identify(
            RequestInfo(
                cookies={"sid": fresh_web.token},
                headers={"authorization": f"Bearer {script.token}"},
            )
        )
        assert exp_bearer.reason == IdentifyReason.EXPIRED


async def test_basic_strategy_throttling_and_two_backends_on_one_transport() -> (
    None
):
    clock = Clock()
    auth = make_auth(
        clock,
        backends=[
            Backend(BasicTransport(), BasicStrategy()),
            Backend(BearerTransport(), SessionStrategy()),
            Backend(BearerTransport(), TokenStrategy()),
        ],
    )
    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        ok = await auth.identify(basic_req("ann@example.com", PASSWORD))
        assert ok.principal is not None
        assert ok.principal.method == "basic"
        assert ok.credential is not None
        assert ok.credential.username == "ann@example.com"

        assert (
            await auth.identify(basic_req("nobody@example.com", "x" * 12))
        ).reason == IdentifyReason.INVALID

        wrong = basic_req("ann@example.com", "wrong one")
        for _ in range(2):
            assert (
                await auth.identify(wrong)
            ).reason == IdentifyReason.INVALID
        throttled = await auth.identify(wrong)
        assert throttled.principal is None
        assert throttled.reason == IdentifyReason.THROTTLED
        assert throttled.retry_after is not None
        assert 0 < throttled.retry_after <= 60
        assert (
            await auth.identify(basic_req("ann@example.com", PASSWORD))
        ).reason == IdentifyReason.THROTTLED

        # Two backends on BearerTransport pass through to TokenStrategy
        script = await auth.login(ann, policy="script")
        assert isinstance(script, Issued)
        found = await auth.identify(bearer_req(script.token))
        assert found.principal is not None
        assert found.principal.method == "api"


async def test_own_jwt_and_external_jwt_identify_reasons(
    tmp_path: Path,
) -> None:
    clock = Clock()
    jwt_auth = make_auth(
        clock,
        jwt=JWTConfig(
            secret=DEFAULT_SECRET, issuer=DEFAULT_ISSUER, audience="api"
        ),
        backends=[Backend(BearerTransport(), JWTStrategy())],
    )
    async with init(*jwt_auth.models):
        ann = await jwt_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        issued = await jwt_auth.login(ann, policy="mobile")
        assert isinstance(issued, Issued)
        assert (
            await jwt_auth.identify(bearer_req(issued.token))
        ).principal is not None
        head, body, sig = issued.token.split(".")
        flipped = sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")
        assert (
            await jwt_auth.identify(bearer_req(f"{head}.{body}.{flipped}"))
        ).reason == IdentifyReason.INVALID
        clock.advance(hours=5)
        assert (
            await jwt_auth.identify(bearer_req(issued.token))
        ).reason == IdentifyReason.EXPIRED

    idp = LocalIdP()
    ext_clock = ProviderClock()
    async with serve_idp(tmp_path, idp, ext_clock) as (
        _url,
        _tr,
        _cache,
        strategy,
    ):
        ext_auth = make_auth(
            clock,
            backends=[Backend(BearerTransport(), strategy)],
            social_model=IdentifySocial,
        )
        async with init(*ext_auth.models):
            ann = await ext_auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            await ext_auth.link_account(
                ann,
                ProviderIdentity(
                    provider=EXTERNAL_PROVIDER, subject="idp-user-1"
                ),
            )
            assert (
                await ext_auth.identify(bearer_req(idp.token()))
            ).principal.method == "external"

            other = RSAKey.generate_key(2048, {"kid": "k1"})
            assert (
                await ext_auth.identify(bearer_req(idp.token(key=other)))
            ).reason == IdentifyReason.INVALID

            old = int(time.time()) - 3600
            assert (
                await ext_auth.identify(
                    bearer_req(idp.token(exp=old, iat=old - 600))
                )
            ).reason == IdentifyReason.EXPIRED

            assert (
                await ext_auth.identify(bearer_req(idp.token(sub="stranger")))
            ).reason == IdentifyReason.INVALID

            # Provider down on malformed token -> INVALID without fetch
            idp.status = 503
            calls_before = idp.calls
            assert (
                await ext_auth.identify(bearer_req("not.a.jwt"))
            ).reason == IdentifyReason.INVALID
            assert idp.calls == calls_before


async def test_custom_strategy_protocol_enforcement() -> None:
    class Exploding:
        async def identify(
            self, auth: Any, credential: Credential, request: RequestInfo
        ) -> Identified:
            raise RuntimeError("bug in the strategy")

    class ReturnsNothing:
        async def identify(
            self, auth: Any, credential: Credential, request: RequestInfo
        ) -> Any:
            return None

    class ReturnsOldResult:
        async def identify(
            self, auth: Any, credential: Credential, request: RequestInfo
        ) -> Any:
            return AuthResult(
                user=IdentifyMember.model_construct(), method="old"
            )

    class Gateway:
        async def identify(
            self, auth: Any, credential: Credential, request: RequestInfo
        ) -> Identified:
            return Identified(
                None, IdentifyReason.UNAVAILABLE, credential, None
            )

    clock = Clock()
    exploding = make_auth(
        clock, backends=[Backend(BearerTransport(), Exploding())]
    )
    with pytest.raises(RuntimeError, match="bug in the strategy"):
        await exploding.identify(bearer_req("anything"))

    for bad_strategy in (ReturnsNothing(), ReturnsOldResult()):
        bad_auth = make_auth(
            clock, backends=[Backend(BearerTransport(), bad_strategy)]
        )
        with pytest.raises(AuthSetupError) as caught:
            await bad_auth.identify(bearer_req("anything"))
        assert "Identified" in str(caught.value)
        assert caught.value.beanie_hint is not None
        assert "beanie.auth.Identified" in caught.value.beanie_hint

    gw_auth = make_auth(
        clock, backends=[Backend(BearerTransport(), Gateway())]
    )
    found = await gw_auth.identify(bearer_req("abc"))
    assert found.reason == IdentifyReason.UNAVAILABLE
    assert found.credential == Credential(value="abc", transport="bearer")


def _totp_code(secret: str, clock: Clock) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


async def test_basic_of_a_person_with_a_factor_needs_the_second_factor() -> (
    None
):
    clock = Clock()
    auth = Auth(
        user_model=IdentifyMember,
        identifier_model=IdentifyIdentifier,
        token_model=IdentifyToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        identifiers=[Identifiers.email()],
        clock=clock,
        secrets=Secrets(current=DEFAULT_SECRET),
        throttle=LoginThrottle(per_user=2, window=60, clock=lambda: 0.0),
        tokens=TokenSettings(
            backends=[Backend(BasicTransport(), BasicStrategy())]
        ),
        mfa=MFARealm.required(),
    )
    mfa = MFA(auth, issuer="Acme")
    async with init(*auth.models, Factor, RecoveryCode):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        enrollment = await mfa.begin_totp(ann, password=PASSWORD)
        await mfa.confirm_totp(ann, _totp_code(enrollment.secret, clock))

        found = await auth.identify(basic_req("ann@example.com", PASSWORD))
        assert found.principal is None
        assert found.reason == IdentifyReason.SECOND_FACTOR
        assert found.credential is not None
        assert found.credential.username == "ann@example.com"

        other = await auth.identify(basic_req("bob@example.com", PASSWORD))
        assert other.principal is not None
        assert other.principal.user.id == bob.id
