"""Social provider login, account linking/unlinking, LinkPolicy, email hooks, signed state, and profile sync."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from beanie.auth import (
    Auth,
    Hooks,
    Identifier,
    Identifiers,
    LinkPolicy,
    LoginRefused,
    MFARealm,
    ProviderIdentity,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.exceptions import AuthError, AuthSetupError, IdentityConflictError
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"
START = datetime(2090, 1, 1, 12, 0, tzinfo=UTC)


class Member(User):
    company: str = ""

    class Settings:
        name = "social_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "social_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "social_tokens"
        indexes = Token.Settings.indexes


class MemberSocial(SocialAccount):
    class Settings:
        name = "social_accounts"
        indexes = SocialAccount.Settings.indexes


class FakeProvider:
    def __init__(self, name: str = "google") -> None:
        self.name = name
        self.known: dict[str, ProviderIdentity] = {}

    def add(self, code: str, **fields: Any) -> None:
        values: dict[str, Any] = {"provider": self.name, "subject": code}
        self.known[code] = ProviderIdentity(**{**values, **fields})

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        await asyncio.sleep(0)
        return self.known.get(proof)


def make_auth(provider: FakeProvider, **extra: Any) -> Auth[Member]:
    social_opts: dict[str, Any] = {
        "social_model": MemberSocial,
        "authenticators": [provider],
        "link_policy": LinkPolicy(create=True, link_by_email=True),
    }
    if "social" in extra:
        given = extra.pop("social")
        social_opts.update(
            {
                k: v
                for k, v in vars(given).items()
                if v is not None and not k.startswith("_")
            }
        )
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email()],
        social=SocialSettings(**social_opts),
        tokens=TokenSettings(policies={"web": Session()}),
        **extra,
    )


async def register_user(auth: Auth[Member], *, verified: bool) -> Member:
    user = await auth.register(
        identifiers={"email": "ann@example.com"}, password=PASSWORD
    )
    if verified:
        row = await MemberIdentifier.find_one()
        assert row is not None
        await row.set({MemberIdentifier.verified_at: START})
    return user


# -- login_with, user creation, concurrency, and lifecycle -------------------


async def test_social_models_unknown_provider_refused_proof_and_refusing_login() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        auth = make_auth(google)
        assert MemberSocial in auth.models

        with pytest.raises(AuthSetupError, match="github"):
            await auth.login_with("github", "code")

        assert await auth.login_with("google", "unknown-code") is None
        assert await Member.find_all().count() == 0

        class RefusingAuth(Auth[Member]):
            async def login(self, user: Member, **kwargs: Any) -> LoginRefused:
                return LoginRefused()

        google.add("g-1", email="ann@example.com", email_verified=True)
        refusing = RefusingAuth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            social=SocialSettings(
                social_model=MemberSocial, authenticators=[google]
            ),
            identifiers=[Identifiers.email()],
            mfa=MFARealm.disabled(),
            tokens=TokenSettings(policies={"web": Session()}),
        )
        assert await refusing.login_with("google", "g-1") is None


async def test_first_and_subsequent_social_logins_create_and_update_user() -> (
    None
):
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        seen: list[Member] = []
        google.add(
            "g-1",
            email="Ann@Example.com",
            email_verified=True,
            name="Ann",
            profile={"locale": "pt"},
        )
        auth = make_auth(
            google,
            hooks=Hooks(on_registered=seen.append),
            social=SocialSettings(
                social_model=MemberSocial,
                authenticators=[google],
                social_fields=lambda identity: {
                    "company": identity.name or ""
                },
            ),
        )
        issued = await auth.login_with("google", "g-1")
        assert issued is not None
        assert issued.kind == "session"
        user = await Member.find_one()
        assert user is not None
        assert user.password_hash is None
        assert user.company == "Ann"
        assert [u.id for u in seen] == [user.id]

        social = await MemberSocial.find_one()
        assert social is not None
        assert (social.provider, social.subject) == ("google", "g-1")
        assert social.user_id == user.id
        assert social.name == "Ann"
        assert social.profile == {"locale": "pt"}

        row = await MemberIdentifier.find_one()
        assert row is not None
        assert (row.kind, row.value) == ("email", "ann@example.com")
        assert row.verified_at is not None

        # second login updates social profile and keeps same user
        google.add("g-1", name="Ann B.")
        await auth.login_with("google", "g-1")
        assert await Member.find_all().count() == 1
        assert await MemberSocial.find_all().count() == 1
        updated = await MemberSocial.find_one()
        assert updated is not None
        assert updated.name == "Ann B."

        # inactive user cannot log in; deleted user restarts cleanly
        await user.set({Member.is_active: False})
        assert await auth.login_with("google", "g-1") is None
        await user.delete()
        assert await auth.login_with("google", "g-1") is not None
        assert await Member.find_all().count() == 1
        assert await MemberSocial.find_all().count() == 1


async def test_unverified_email_no_email_and_concurrent_first_logins() -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        auth = make_auth(google)

        google.add("g-unv", email="ann@example.com", email_verified=False)
        await auth.login_with("google", "g-unv")
        assert await MemberIdentifier.find_all().count() == 0
        assert await Member.find_all().count() == 1

        google.add("g-bare")
        assert await auth.login_with("google", "g-bare") is not None
        assert await Member.find_all().count() == 2

    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-race", email="race@example.com", email_verified=True)
        auth = make_auth(google)
        results = await asyncio.gather(
            auth.login_with("google", "g-race"),
            auth.login_with("google", "g-race"),
        )
        assert all(r is not None for r in results)
        assert await Member.find_all().count() == 1
        assert await MemberSocial.find_all().count() == 1


# -- LinkPolicy email linking rules ------------------------------------------


async def test_link_policy_verified_unverified_and_forbidden_modes() -> None:
    # verified local + verified provider -> links
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(google)
        user = await register_user(auth, verified=True)
        assert await auth.login_with("google", "g-1") is not None
        assert await Member.find_all().count() == 1
        social = await MemberSocial.find_one()
        assert social is not None
        assert social.user_id == user.id
        assert await auth.authenticate("ann@example.com", PASSWORD) is not None

    # unverified local -> always conflict when linking by email (no opt-out switch)
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(google)
        await register_user(auth, verified=False)
        with pytest.raises(IdentityConflictError):
            await auth.login_with("google", "g-1")
        assert await MemberSocial.find_all().count() == 0

    # unverified provider email or link_by_email=False creates separate user
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-unv", email="ann@example.com", email_verified=False)
        auth = make_auth(google)
        await register_user(auth, verified=True)
        assert await auth.login_with("google", "g-unv") is not None
        assert await Member.find_all().count() == 2

    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-1", email="ann@example.com", email_verified=True)
        auth = make_auth(
            google,
            social=SocialSettings(
                social_model=MemberSocial,
                authenticators=[google],
                link_policy=LinkPolicy(create=True, link_by_email=False),
            ),
        )
        await register_user(auth, verified=True)
        assert await auth.login_with("google", "g-1") is not None
        assert await Member.find_all().count() == 2

    # create=False returns None for unknown user
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-1")
        auth = make_auth(
            google,
            social=SocialSettings(
                social_model=MemberSocial,
                authenticators=[google],
                link_policy=LinkPolicy(create=False),
            ),
        )
        assert await auth.login_with("google", "g-1") is None
        assert await Member.find_all().count() == 0


# -- manual link/unlink, find_user_by_social, and resolve_identity -----------


async def test_manual_link_unlink_last_method_guard_and_lookup() -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        google.add("g-1")
        auth = make_auth(google)

        assert await auth.find_user_by_social("google", "new") is None
        assert await Member.count() == 0

        await auth.login_with("google", "g-1")
        social_only = await Member.find_one()
        assert social_only is not None

        found = await auth.find_user_by_social("google", "g-1")
        assert found is not None
        assert found.id == social_only.id
        assert await auth.find_user_by_social("google", "nobody") is None
        assert await auth.find_user_by_social("github", "g-1") is None

        # cannot unlink last sign-in method
        with pytest.raises(AuthError, match="only way"):
            await auth.unlink_account(social_only, "google")
        assert len(await auth.social_accounts(social_only)) == 1

        # link a second provider, then unlinking first succeeds
        gh = ProviderIdentity(provider="github", subject="gh-1")
        await auth.link_account(social_only, gh)
        await auth.link_account(social_only, gh)  # idempotent
        assert len(await auth.social_accounts(social_only)) == 2
        assert await auth.unlink_account(social_only, "google") is True
        assert await auth.unlink_account(social_only, "google") is False

        # another user cannot steal linked account
        other = await register_user(auth, verified=True)
        with pytest.raises(IdentityConflictError):
            await auth.link_account(other, gh)

        # resolve_identity honors per-call LinkPolicy
        extra_id = ProviderIdentity(provider="google", subject="g-9")
        assert (
            await auth.resolve_identity(
                extra_id, policy=LinkPolicy(create=False)
            )
            is None
        )
        assert await auth.resolve_identity(extra_id) is not None


# -- provider email change hook and profile merge / last_login throttling ----


async def test_provider_email_changed_hook_and_profile_merging() -> None:
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        google = FakeProvider("google")
        sync_calls: list[tuple[Any, str | None, str | None]] = []
        async_calls: list[tuple[str | None, str | None]] = []

        async def async_hook(
            user: Member, old: str | None, new: str | None
        ) -> None:
            await asyncio.sleep(0)
            async_calls.append((old, new))

        google.add("g-1", email="old@example.com", email_verified=True)
        auth = make_auth(
            google,
            hooks=Hooks(
                on_provider_email_changed=lambda u, o, n: sync_calls.append(
                    (u.id, o, n)
                )
            ),
        )
        await auth.login_with("google", "g-1")
        await auth.login_with("google", "g-1")
        assert sync_calls == []

        google.add("g-1", email="new@example.com", email_verified=True)
        await auth.login_with("google", "g-1")
        user = await Member.find_one()
        assert user is not None
        assert sync_calls == [(user.id, "old@example.com", "new@example.com")]
        # local identifier does not change with provider email
        found_old = await auth.find_user("email", "old@example.com")
        assert found_old is not None
        assert found_old.id == user.id
        assert await auth.find_user("email", "new@example.com") is None

        # async hook and link_account change
        async_auth = make_auth(
            google, hooks=Hooks(on_provider_email_changed=async_hook)
        )
        await async_auth.link_account(
            user,
            ProviderIdentity(
                provider="github", subject="gh-1", email="a@example.com"
            ),
        )
        await async_auth.link_account(
            user,
            ProviderIdentity(
                provider="github", subject="gh-1", email="b@example.com"
            ),
        )
        assert async_calls == [("a@example.com", "b@example.com")]

    # profile merge, bare identity preservation, and 1-minute last_login throttle
    async with init(Member, MemberIdentifier, MemberToken, MemberSocial):
        clock = {"now": START}
        google = FakeProvider("google")
        auth = make_auth(google, clock=lambda: clock["now"])

        first = ProviderIdentity(
            provider="google",
            subject="g-1",
            email="a@example.com",
            email_verified=True,
            name="Ann",
            profile={"locale": "pt", "picture": "p.png"},
        )
        await auth.resolve_identity(first)
        before_doc = await MemberSocial.get_pymongo_collection().find_one({})
        for _ in range(3):
            await auth.resolve_identity(first)
        after_doc = await MemberSocial.get_pymongo_collection().find_one({})
        assert after_doc == before_doc

        # bare identity keeps stored fields
        await auth.resolve_identity(
            ProviderIdentity(provider="google", subject="g-1")
        )
        row = await MemberSocial.find_one()
        assert row is not None
        assert row.email == "a@example.com"
        assert row.email_verified is True
        assert row.name == "Ann"
        assert row.profile == {"locale": "pt", "picture": "p.png"}

        # profile merges non-empty keys and updates changed name/verified/last_login
        clock["now"] = START + timedelta(minutes=2)
        await auth.resolve_identity(
            ProviderIdentity(
                provider="google",
                subject="g-1",
                email="a@example.com",
                email_verified=False,
                name="Ann B",
                profile={"locale": "de", "empty": None, "blank": ""},
            )
        )
        updated = await MemberSocial.find_one()
        assert updated is not None
        assert updated.name == "Ann B"
        assert updated.email_verified is False
        assert updated.profile == {"locale": "de", "picture": "p.png"}
        stored_login = updated.last_login
        assert stored_login is not None
        if stored_login.tzinfo is None:
            stored_login = stored_login.replace(tzinfo=UTC)
        assert stored_login == START + timedelta(minutes=2)


# -- signed OAuth flow state -------------------------------------------------


def test_signed_state_round_trip_purpose_expiry_secret_and_forgery() -> None:
    google = FakeProvider("google")
    clock = [START]
    auth = make_auth(
        google, clock=lambda: clock[0], secrets=Secrets(current="s" * 40)
    )
    token = auth.issue_state(
        "oauth", "google", ttl=timedelta(minutes=10), data={"n": "x"}
    )
    assert auth.read_state(token, "oauth") == ("google", {"n": "x"})
    assert auth.read_state(token, "reset") is None

    other = make_auth(google, secrets=Secrets(current="t" * 40))
    assert other.read_state(token, "oauth") is None

    clock[0] = START + timedelta(minutes=11)
    assert auth.read_state(token, "oauth") is None

    no_secret = make_auth(google)
    with pytest.raises(AuthSetupError, match="secret"):
        no_secret.issue_state("oauth", "google", ttl=timedelta(minutes=10))
    assert no_secret.read_state("bnl_x.y", "oauth") is None
