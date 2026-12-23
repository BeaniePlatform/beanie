"""Second-factor login gate across Auth.login, HTTP Basic, social providers, and FastAPI routes."""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import struct
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI

from beanie.auth import (
    MFA,
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Bearer,
    CookieTransport,
    Factor,
    Hooks,
    Identifier,
    Identifiers,
    Issued,
    MFARealm,
    ProviderIdentity,
    RecoveryCode,
    RequestInfo,
    RoleSync,
    Secrets,
    Session,
    SessionStrategy,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import Assurance
from beanie.exceptions import (
    RecoveryCodesConflictError,
    SecondFactorRequiredError,
    TooManyAttemptsError,
)
from beanie.fastapi import add_beanie_error_handlers
from tests.support.database import init

pytestmark = pytest.mark.feature

TOTP_START = datetime(2090, 1, 1, 12, 0, 7, tzinfo=UTC)
SECRET = "k" * 40
PASSWORD = "a long enough password"
LOGIN = {"identifier": "ann@example.com", "password": PASSWORD}
DEV_SYNC = RoleSync(managed=frozenset({"dev"}), granted=frozenset({"dev"}))


class Member(User):
    class Settings:
        name = "mfa_gate_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "mfa_gate_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "mfa_gate_tokens"
        indexes = Token.Settings.indexes


class MemberSocial(SocialAccount):
    class Settings:
        name = "mfa_gate_social"
        indexes = SocialAccount.Settings.indexes


class Clock:
    def __init__(self) -> None:
        self.now = TOTP_START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class BareProvider:
    """Minimal Authenticator without an .assurance attribute."""

    name = "fake"

    def __init__(self, identity: ProviderIdentity) -> None:
        self.identity = identity

    async def identify(self, proof: Any) -> ProviderIdentity:
        return self.identity


class FakeProvider:
    name = "fake"

    def __init__(
        self,
        identity: ProviderIdentity,
        *,
        assurance: Assurance | None = None,
    ) -> None:
        self.identity = identity
        self.assurance = assurance

    async def identify(self, proof: Any) -> ProviderIdentity:
        return self.identity


def code_now(secret: str, clock: Clock, shift: int = 0) -> str:
    padded = secret + "=" * (-len(secret) % 8)
    raw = base64.b32decode(padded, casefold=True)
    step = int(clock.now.timestamp()) // 30 + shift
    digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def make_auth(clock: Clock, **extra: Any) -> Auth[Member]:
    extra.setdefault("mfa", MFARealm.required())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        clock=clock,
        social=SocialSettings(social_model=MemberSocial),
        tokens=TokenSettings(
            policies={"web": Session(), "api": Bearer()},
            backends=[Backend(BasicTransport(), BasicStrategy())],
        ),
        secrets=Secrets(current=SECRET),
        **extra,
    )


async def enrolled(
    mfa: MFA[Member], user: Member, clock: Clock
) -> tuple[str, list[str]]:
    enrollment = await mfa.begin_totp(user, password=PASSWORD)
    codes = await mfa.confirm_totp(user, code_now(enrollment.secret, clock))
    clock.advance(60)
    return enrollment.secret, codes


def route_client(
    auth: Auth[Member],
    *,
    raise_app_exceptions: bool = False,
    handlers: bool = True,
    policies: tuple[str, ...] = ("web",),
) -> httpx2.AsyncClient:
    app = FastAPI()
    if handlers:
        add_beanie_error_handlers(app)
    app.include_router(
        FastAPIAuth(auth).router(policies=policies), prefix="/auth"
    )
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(
            app=app, raise_app_exceptions=raise_app_exceptions
        ),
        base_url="https://test",
    )


async def first_step(
    client: httpx2.AsyncClient, policy: str = "web"
) -> httpx2.Response:
    return await client.post(
        "/auth/login", json=LOGIN, params={"policy": policy}
    )


# -- Auth.login gate ---------------------------------------------------------


async def test_login_requires_proof_for_enrolled_users_only() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )

        # unconfirmed enrollment does not gate login
        await mfa.begin_totp(ann, password=PASSWORD)
        assert (await auth.login(ann, policy="web")).token

        secret, _codes = await enrolled(mfa, ann, clock)
        # bob without factor still logs in
        assert (await auth.login(bob, policy="web")).token

        # ann is gated for both web and api policies
        with pytest.raises(SecondFactorRequiredError) as caught:
            await auth.login(ann, policy="web")
        assert caught.value.pending
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="api")

        # pending token finishes and proof unlocks login
        finished = await mfa.finish(
            caught.value.pending, code_now(secret, clock)
        )
        assert finished is not None
        user, policy, proof = finished
        issued = await auth.login(user, policy=policy, second_factor=proof)
        assert issued.token


async def test_proof_is_single_use_same_second_concurrent_user_policy_and_ttl_bound() -> (
    None
):
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        secret, codes = await enrolled(mfa, ann, clock)
        await enrolled(mfa, bob, clock)

        # single-use across two logins at the exact same instant
        p1 = await mfa.challenge(ann, policy="web")
        f1 = await mfa.finish(p1, code_now(secret, clock))
        assert f1 is not None
        await auth.login(ann, policy="web", second_factor=f1[2])
        ann = await Member.get(ann.id) or ann
        p2 = await mfa.challenge(ann, policy="web")
        f2 = await mfa.finish(p2, codes[0])
        assert f2 is not None
        await auth.login(ann, policy="web", second_factor=f2[2])
        ann = await Member.get(ann.id) or ann
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="web", second_factor=f2[2])

        # concurrent use of one proof lets only one in
        p3 = await mfa.challenge(ann, policy="web")
        f3 = await mfa.finish(p3, codes[1])
        assert f3 is not None
        results = await asyncio.gather(
            auth.login(ann, policy="web", second_factor=f3[2]),
            auth.login(ann, policy="web", second_factor=f3[2]),
            return_exceptions=True,
        )
        assert (
            sum(isinstance(r, SecondFactorRequiredError) for r in results) == 1
        )

        # bound to user, policy, and 1-minute TTL
        p4 = await mfa.challenge(ann, policy="web")
        f4 = await mfa.finish(p4, codes[2])
        assert f4 is not None
        proof = f4[2]
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(bob, policy="web", second_factor=proof)
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="api", second_factor=proof)
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="web", second_factor=p4)
        for bad in ("", "x", "bnl_a.b", None, 5):
            bad_proof: Any = bad
            with pytest.raises(SecondFactorRequiredError):
                await auth.login(ann, policy="web", second_factor=bad_proof)
        clock.advance(61)
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(ann, policy="web", second_factor=proof)


# -- other entry points: magic link, password reset, HTTP Basic, social ------


async def test_magic_link_password_reset_and_basic_cannot_bypass_mfa() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        await enrolled(mfa, ann, clock)

        # magic link
        link = auth.issue_link(ann, "magic", ttl=timedelta(minutes=10))
        user = await auth.user_for_link(link, "magic")
        assert user is not None
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(user, policy="web")

        # HTTP Basic refused for enrolled user, works for non-enrolled user
        def basic(name: str) -> RequestInfo:
            raw = base64.b64encode(f"{name}:{PASSWORD}".encode()).decode()
            return RequestInfo(headers={"authorization": f"Basic {raw}"})

        assert (
            await auth.identify(basic("ann@example.com"))
        ).principal is None
        assert (
            await auth.identify(basic("bob@example.com"))
        ).principal is not None

        # password reset preserves enrollment and gate
        reset = auth.issue_link(
            ann, "reset", ttl=timedelta(minutes=10), bind="password"
        )
        done = await auth.reset_password(reset, "another long enough password")
        assert done is not None
        assert await mfa.is_enrolled(ann) is True
        with pytest.raises(SecondFactorRequiredError):
            await auth.login(done, policy="web")


async def test_social_provider_amr_and_managed_roles() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await enrolled(mfa, ann, clock)
        await auth.link_account(
            ann,
            ProviderIdentity(
                provider="fake", subject="sub-1", email="ann@example.com"
            ),
        )

        # no amr -> gated
        auth.authenticators[:] = [
            FakeProvider(ProviderIdentity(provider="fake", subject="sub-1"))
        ]
        with pytest.raises(SecondFactorRequiredError):
            await auth.login_with("fake", "proof")

        # 1 factor with role_sync -> gated and roles NOT applied
        auth.authenticators[:] = [
            FakeProvider(
                ProviderIdentity(
                    provider="fake",
                    subject="sub-1",
                    amr=("pwd",),
                    role_sync=DEV_SYNC,
                )
            )
        ]
        with pytest.raises(SecondFactorRequiredError):
            await auth.login_with("fake", "proof")
        stored = await Member.get(ann.id)
        assert stored is not None
        assert list(stored.roles) == []

        # 2 factors WITHOUT an explicit Assurance rule -> STILL gated, roles NOT applied
        auth.authenticators[:] = [
            FakeProvider(
                ProviderIdentity(
                    provider="fake",
                    subject="sub-1",
                    amr=("pwd", "otp"),
                    role_sync=DEV_SYNC,
                )
            )
        ]
        with pytest.raises(SecondFactorRequiredError) as default_caught:
            await auth.login_with("fake", "proof")
        assert default_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(default_caught.value)
        assert default_caught.value.pending
        stored_default = await Member.get(ann.id)
        assert stored_default is not None
        assert list(stored_default.roles) == []

        # 2 factors on a minimal Authenticator with NO .assurance attribute -> STILL gated
        auth.authenticators[:] = [
            BareProvider(
                ProviderIdentity(
                    provider="fake",
                    subject="sub-1",
                    amr=("pwd", "otp"),
                    role_sync=DEV_SYNC,
                )
            )
        ]
        with pytest.raises(SecondFactorRequiredError) as bare_caught:
            await auth.login_with("fake", "proof")
        assert bare_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(bare_caught.value)
        assert bare_caught.value.pending
        stored_bare = await Member.get(ann.id)
        assert stored_bare is not None
        assert list(stored_bare.roles) == []

        # 2 factors with Assurance(factors=1) -> STILL gated, roles NOT applied
        auth.authenticators[:] = [
            FakeProvider(
                ProviderIdentity(
                    provider="fake",
                    subject="sub-1",
                    amr=("pwd", "otp"),
                    role_sync=DEV_SYNC,
                ),
                assurance=Assurance(factors=1),
            )
        ]
        with pytest.raises(SecondFactorRequiredError) as one_caught:
            await auth.login_with("fake", "proof")
        assert one_caught.value.beanie_code == "second_factor_required"
        assert "second factor" in str(one_caught.value)
        assert one_caught.value.pending
        stored_one = await Member.get(ann.id)
        assert stored_one is not None
        assert list(stored_one.roles) == []

        # Assurance(factors=2) but identity amr has < 2 factors -> STILL gated, roles NOT applied
        for weak_amr in ((), ("pwd",)):
            auth.authenticators[:] = [
                FakeProvider(
                    ProviderIdentity(
                        provider="fake",
                        subject="sub-1",
                        amr=weak_amr,
                        role_sync=DEV_SYNC,
                    ),
                    assurance=Assurance(factors=2),
                )
            ]
            with pytest.raises(SecondFactorRequiredError) as weak_caught:
                await auth.login_with("fake", "proof")
            assert weak_caught.value.beanie_code == "second_factor_required"
            assert "second factor" in str(weak_caught.value)
            assert weak_caught.value.pending
            stored_weak = await Member.get(ann.id)
            assert stored_weak is not None
            assert list(stored_weak.roles) == []

        # 2 factors with explicit Assurance(factors=2) on already-linked account -> accepted and roles applied
        auth.authenticators[:] = [
            FakeProvider(
                ProviderIdentity(
                    provider="fake",
                    subject="sub-1",
                    amr=("pwd", "otp"),
                    role_sync=DEV_SYNC,
                ),
                assurance=Assurance(factors=2),
            )
        ]
        issued = await auth.login_with("fake", "proof")
        assert issued is not None
        assert issued.token
        stored_after = await Member.get(ann.id)
        assert stored_after is not None
        assert list(stored_after.roles) == ["dev"]


# -- FastAPI login and /login/mfa routes -------------------------------------


async def test_fastapi_two_step_login_cookie_and_api_policies() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        secret, _codes = await enrolled(mfa, ann, clock)

        async with route_client(auth, policies=("web", "api")) as client:
            # non-enrolled logs in in one step
            bob_reply = await client.post(
                "/auth/login",
                json={"identifier": "bob@example.com", "password": PASSWORD},
            )
            assert bob_reply.status_code == 204

        async with route_client(auth, policies=("web", "api")) as client:
            step1 = await first_step(client)
            assert step1.status_code == 403
            body = step1.json()
            assert body["error"] == "mfa_required"
            assert set(body) == {"error", "pending"}
            assert "set-cookie" not in step1.headers
            assert "www-authenticate" not in step1.headers

            # wrong code & invalid pending refused
            wrong = await client.post(
                "/auth/login/mfa",
                json={"pending": body["pending"], "code": "000000"},
            )
            assert wrong.status_code == 401
            assert "set-cookie" not in wrong.headers
            for bad_pending in ("", "nonsense", "a.b.c"):
                bad = await client.post(
                    "/auth/login/mfa",
                    json={
                        "pending": bad_pending,
                        "code": code_now(secret, clock),
                    },
                )
                assert bad.status_code == 401

            # right code issues session and ignores query policy override
            code = code_now(secret, clock)
            step2 = await client.post(
                "/auth/login/mfa",
                json={"pending": body["pending"], "code": code},
                params={"policy": "api"},
            )
            assert step2.status_code == 204
            assert auth.cookie_name in step2.headers["set-cookie"]
            assert "access_token" not in step2.text
            me = await client.get("/auth/me")
            assert me.status_code == 200
            assert me.json()["id"] == str(ann.id)

            # pending works once
            clock.advance(30)
            again = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": body["pending"],
                    "code": code_now(secret, clock),
                },
            )
            assert again.status_code == 401

            # api policy from first step gives access_token
            clock.advance(30)
            api_pending = (await first_step(client, "api")).json()["pending"]
            api_reply = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": api_pending,
                    "code": code_now(secret, clock),
                },
            )
            assert api_reply.status_code == 200
            assert api_reply.json()["access_token"]
            assert "set-cookie" not in api_reply.headers


async def test_fastapi_second_step_404_without_mfa_and_429_when_locked() -> (
    None
):
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        plain_auth = make_auth(clock)
        async with route_client(plain_auth) as client:
            missing = await client.post(
                "/auth/login/mfa", json={"pending": "x", "code": "123456"}
            )
        assert missing.status_code == 404

        mfa: MFA[Member] = MFA(plain_auth, issuer="Acme")
        ann = await plain_auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        secret, _codes = await enrolled(mfa, ann, clock)
        async with route_client(plain_auth) as client:
            pending = (await first_step(client)).json()["pending"]
            for number in range(10):
                with contextlib.suppress(TooManyAttemptsError):
                    await mfa.verify(ann, "000000", address=f"10.0.0.{number}")
                clock.advance(5)
            locked = await client.post(
                "/auth/login/mfa",
                json={"pending": pending, "code": code_now(secret, clock)},
            )
        assert locked.status_code == 429
        assert int(locked.headers["retry-after"]) >= 1


@pytest.mark.parametrize(
    "nested_login", [False, True], ids=["raised", "nested"]
)
async def test_second_step_propagates_on_login_hook_error(
    nested_login: bool,
) -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        hook_errors: list[SecondFactorRequiredError] = []
        api_login_requested = False

        async def request_api_login(user: Member) -> None:
            nonlocal api_login_requested
            assert not api_login_requested
            api_login_requested = True
            try:
                await login_auth.login(user, policy="api")
            except SecondFactorRequiredError as error:
                hook_errors.append(error)
                raise

        def on_login(user: Member) -> Awaitable[None]:
            if nested_login:
                return request_api_login(user)
            error = SecondFactorRequiredError("application hook fixture")
            hook_errors.append(error)
            raise error

        login_auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            clock=clock,
            tokens=TokenSettings(
                policies={"web": Session(), "api": Session()}
            ),
            secrets=Secrets(current=SECRET),
            hooks=Hooks(on_login=on_login),
            mfa=MFARealm.required(),
        )
        mfa: MFA[Member] = MFA(login_auth, issuer="Fixture")
        user = await login_auth.register(
            identifiers={"email": LOGIN["identifier"]}, password=PASSWORD
        )
        secret, _codes = await enrolled(mfa, user, clock)

        async with route_client(
            login_auth, raise_app_exceptions=True, handlers=False
        ) as client:
            started = await first_step(client)
            assert started.status_code == 403
            with pytest.raises(SecondFactorRequiredError) as caught:
                await client.post(
                    "/auth/login/mfa",
                    json={
                        "pending": started.json()["pending"],
                        "code": code_now(secret, clock),
                    },
                )
        (hook_error,) = hook_errors
        assert caught.value is hook_error


@pytest.mark.parametrize(
    "make_error, status, code",
    [
        (
            lambda: SecondFactorRequiredError("pending"),
            403,
            "second_factor_required",
        ),
        (lambda: TooManyAttemptsError(5), 429, "too_many_attempts"),
    ],
    ids=["second-factor", "too-many"],
)
async def test_on_login_hook_refusal_answered_by_class(
    make_error: Callable[[], Exception], status: int, code: str
) -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()

        def on_login(user: Member) -> None:
            raise make_error()

        login_auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(policies={"web": Session()}),
            secrets=Secrets(current=SECRET),
            clock=clock,
            hooks=Hooks(on_login=on_login),
            mfa=MFARealm.required(),
        )
        mfa: MFA[Member] = MFA(login_auth, issuer="Fixture")
        user = await login_auth.register(
            identifiers={"email": LOGIN["identifier"]}, password=PASSWORD
        )
        secret, _codes = await enrolled(mfa, user, clock)
        async with route_client(login_auth) as client:
            started = await first_step(client)
            reply = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": started.json()["pending"],
                    "code": code_now(secret, clock),
                },
            )
        assert reply.status_code == status
        detail = reply.json()["detail"]
        assert set(detail) == {"message", "hint", "code"}
        assert detail["code"] == code
        if status == 429:
            assert reply.headers["retry-after"] == "5"


async def test_final_gate_refuses_superseded_proof_and_disabled_account() -> (
    None
):
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        final_step_entered = asyncio.Event()
        resume_delayed_login = asyncio.Event()

        class CoordinatedLogin(Auth[Member]):
            async def login(
                self,
                user: Member,
                *,
                policy: str = "web",
                second_factor: str | None = None,
                **kwargs: Any,
            ) -> Issued:
                if policy == "delayed" and second_factor is not None:
                    final_step_entered.set()
                    await resume_delayed_login.wait()
                result = await super().login(
                    user, policy=policy, second_factor=second_factor, **kwargs
                )
                assert isinstance(result, Issued)
                return result

        clock = Clock()
        auth = CoordinatedLogin(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            clock=clock,
            tokens=TokenSettings(
                policies={"web": Session(), "delayed": Session()}
            ),
            secrets=Secrets(SECRET),
            mfa=MFARealm.required(),
        )
        mfa: MFA[Member] = MFA(auth, issuer="Fixture")
        user = await auth.register(
            identifiers={"email": LOGIN["identifier"]}, password=PASSWORD
        )
        _secret, recovery_codes = await enrolled(mfa, user, clock)

        async with (
            route_client(auth, policies=("web", "delayed")) as delayed,
            route_client(auth, policies=("web", "delayed")) as web,
        ):
            started_delayed = await first_step(delayed, policy="delayed")
            started_web = await first_step(web)
            assert (
                started_delayed.status_code == started_web.status_code == 403
            )
            async with asyncio.timeout(15), asyncio.TaskGroup() as group:
                delayed_reply = group.create_task(
                    delayed.post(
                        "/auth/login/mfa",
                        json={
                            "pending": started_delayed.json()["pending"],
                            "code": recovery_codes[0],
                        },
                    )
                )
                try:
                    await final_step_entered.wait()
                    winner = await web.post(
                        "/auth/login/mfa",
                        json={
                            "pending": started_web.json()["pending"],
                            "code": recovery_codes[1],
                        },
                    )
                    assert winner.status_code == 204
                    assert auth.cookie_name in winner.headers["Set-Cookie"]
                finally:
                    resume_delayed_login.set()

        refused = delayed_reply.result()
        assert refused.status_code == 401
        assert refused.json()["detail"]["code"] == "bad_second_step"
        assert refused.headers["WWW-Authenticate"] == "Bearer"
        assert "Set-Cookie" not in refused.headers
        assert await MemberToken.find_all().count() == 1

        # disabled account after first step is refused at second step
        async with route_client(auth, policies=("web", "api")) as client:
            started = await first_step(client)
            assert started.status_code == 403
            await user.set({Member.is_active: False})
            disabled_reply = await client.post(
                "/auth/login/mfa",
                json={
                    "pending": started.json()["pending"],
                    "code": recovery_codes[2],
                },
            )
        assert disabled_reply.status_code == 401
        assert disabled_reply.json()["detail"]["code"] == "bad_second_step"
        assert "Set-Cookie" not in disabled_reply.headers


async def test_regenerated_recovery_code_and_concurrent_regeneration() -> None:
    async with init(
        Member,
        MemberIdentifier,
        MemberToken,
        MemberSocial,
        Factor,
        RecoveryCode,
    ):
        clock = Clock()
        auth = make_auth(clock)
        auth.backends.append(
            Backend(CookieTransport(auth.cookie_name), SessionStrategy())
        )
        mfa: MFA[Member] = MFA(auth, issuer="Acme")
        ann = await auth.register(
            identifiers={"email": LOGIN["identifier"]}, password=PASSWORD
        )
        _secret, original_codes = await enrolled(mfa, ann, clock)
        new_codes = await mfa.new_recovery_codes(ann, original_codes[0])

        async with route_client(auth, policies=("web", "api")) as client:
            pending = (await first_step(client)).json()["pending"]
            reply = await client.post(
                "/auth/login/mfa",
                json={"pending": pending, "code": new_codes[0]},
            )
        assert reply.status_code == 204
        identified = await auth.identify(
            RequestInfo(
                cookies={auth.cookie_name: reply.cookies[auth.cookie_name]}
            )
        )
        assert identified.principal is not None
        assert identified.principal.user.id == ann.id

        # concurrent regeneration leaves a working set
        results = await asyncio.gather(
            mfa.new_recovery_codes(ann, new_codes[1]),
            mfa.new_recovery_codes(ann, new_codes[2]),
            return_exceptions=True,
        )
        made = [r for r in results if isinstance(r, list)]
        assert made
        assert all(len(r) == 10 for r in made)
        assert all(
            isinstance(r, (list, RecoveryCodesConflictError)) for r in results
        )
        assert (
            await RecoveryCode.find(RecoveryCode.user_id == ann.id).count()
            >= 10
        )
