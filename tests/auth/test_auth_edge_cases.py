"""Edge cases across Auth core, sessions, JWT revocation boundaries, social login, importing, passwords, and keys."""

import asyncio
import base64
import hashlib
import hmac
import json
from datetime import UTC, timedelta
from typing import Any

import pytest
from bson import ObjectId

from beanie._rights import Right
from beanie.auth import (
    AccessRefresh,
    Auth,
    BasicStrategy,
    Bearer,
    Credential,
    Identifier,
    IdentifierKind,
    Identifiers,
    ImportedUser,
    Issued,
    JWTConfig,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RequestInfo,
    RevokedJWT,
    RightsSettings,
    Role,
    Secrets,
    Session,
    Signer,
    SocialAccount,
    SocialSettings,
    StoredRole,
    Token,
    TokenSettings,
    User,
    import_users,
)
from beanie.auth.keys import KeyRing, SigningKey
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
from tests.support.auth_providers import (
    DEFAULT_ISSUER,
    DEFAULT_SECRET,
    MovableClock,
    b64,
)
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough password"


class EdgeUser(User):
    pass


class EdgeIdentifier(Identifier):
    pass


class EdgeToken(Token):
    pass


class EdgeRole(StoredRole):
    pass


class EdgeSocial(SocialAccount):
    pass


class EdgeRevokedJWT(RevokedJWT):
    pass


class AsyncOnlyAuthorizer:
    def can(self, subject: Any, right: Any, obj: Any = None) -> bool:
        return False

    async def acan(self, subject: Any, right: Any, obj: Any = None) -> bool:
        return right == Right.READ

    def is_administrator(self, subject: Any) -> bool:
        return False


class PlainOnlyAuthorizer:
    def can(self, subject: Any, right: Any, obj: Any = None) -> bool:
        return right == Right.READ

    def is_administrator(self, subject: Any) -> bool:
        return False


class StubProvider:
    name = "google"

    async def identify(self, proof: Any) -> None:
        return None


def make_auth(clock: MovableClock, **extra: Any) -> Auth[EdgeUser]:
    options: dict[str, Any] = {
        "hasher": PasswordHasher(scrypt_n=2**12),
        "rights": RightsSettings(
            roles=[Role(name="viewer", rights={Right.READ})]
        ),
        "tokens": TokenSettings(policies={"web": Session()}),
    }
    options.update(extra)
    options.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=EdgeUser,
        identifier_model=EdgeIdentifier,
        token_model=EdgeToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        clock=clock,
        **options,
    )


async def register_user(
    auth: Auth[EdgeUser],
    email: str = "ann@example.com",
    username: str = "ann",
    **extra: Any,
) -> EdgeUser:
    return await auth.register(
        identifiers={"email": email, "username": username},
        password=PASSWORD,
        **extra,
    )


# -- roles in the database -------------------------------------------------


async def test_delete_role_needs_a_role_model() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeRole):
        auth = make_auth(clock)
        with pytest.raises(
            AuthSetupError, match="delete_role needs a role_model"
        ) as caught:
            await auth.delete_role("viewer")
        assert caught.value.beanie_code == "auth_setup"


async def test_deleting_an_unknown_role_changes_nothing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeRole):
        auth = make_auth(clock, rights=RightsSettings(role_model=EdgeRole))
        await auth.save_role(Role(name="editor", rights={Right.EDIT}))
        await auth.delete_role("ghost")
        assert [row.name async for row in EdgeRole.find_all()] == ["editor"]


# -- signed links ----------------------------------------------------------


async def test_a_link_cannot_bind_to_an_unknown_thing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock, secrets=Secrets(current=DEFAULT_SECRET))
        ann = await register_user(auth)
        with pytest.raises(
            AuthSetupError, match="cannot bind a link to 'moon'"
        ) as caught:
            auth.issue_link(ann, "reset", ttl=timedelta(hours=1), bind="moon")
        assert caught.value.beanie_code == "auth_setup"


async def test_a_link_bound_to_the_last_login_ends_at_the_next_login() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock, secrets=Secrets(current=DEFAULT_SECRET))
        ann = await register_user(auth)
        link = auth.issue_link(
            ann, "magic", ttl=timedelta(hours=1), bind="last_login"
        )
        assert await auth.user_for_link(link, "magic") is not None
        clock.advance(minutes=5)
        await auth.login(ann)
        assert await auth.user_for_link(link, "magic") is None


async def test_reading_a_link_without_a_secret_gives_nothing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock)
        assert await auth.read_link("bnl_whatever.value", "reset") is None


async def test_a_link_of_a_subject_that_is_no_user_id_gives_nothing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        secrets = Secrets(current=DEFAULT_SECRET)
        auth = make_auth(clock, secrets=secrets)
        token = Signer(secrets).sign(
            "reset", "not-an-object-id", now=clock.now, ttl=timedelta(hours=1)
        )
        assert await auth.read_link(token, "reset") is None


async def test_no_verify_hook_runs_for_a_missing_identifier() -> None:
    clock = MovableClock()
    sent: list[str] = []

    async def on_verify(user: Any, row: Any, link: str) -> None:
        await asyncio.sleep(0)
        sent.append(link)

    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock,
            secrets=Secrets(current=DEFAULT_SECRET),
            links=LinkSettings(on_verify_requested=on_verify),
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        await auth.request_verification(ann, "username")
        assert sent == []
        await auth.request_verification(ann, "email")
        assert len(sent) == 1


async def test_a_bad_verify_link_verifies_nothing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock, secrets=Secrets(current=DEFAULT_SECRET))
        ann = await register_user(auth)
        assert await auth.verify_identifier("bnl_broken.link") is None
        link = auth.issue_verify_link(ann, "email", "other@example.com")
        assert await auth.verify_identifier(link) is None


# -- registration rollback and concurrency ---------------------------------


async def test_a_taken_identifier_rolls_back_the_ones_made_before() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock)
        await register_user(auth)
        with pytest.raises(
            IdentifierTakenError, match="already in use"
        ) as caught:
            await register_user(auth, email="new@example.com", username="ann")
        assert caught.value.beanie_code == "identifier_taken"
        assert (
            await EdgeIdentifier.find_one({"value": "new@example.com"}) is None
        )
        assert await EdgeUser.find_all().count() == 1


async def test_concurrent_registration_with_same_username_rolls_back_loser() -> (
    None
):
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock)
        results = await asyncio.gather(
            register_user(auth, email="one@example.com", username="shared"),
            register_user(auth, email="two@example.com", username="shared"),
            return_exceptions=True,
        )
        winners = [r for r in results if isinstance(r, EdgeUser)]
        conflicts = [r for r in results if isinstance(r, IdentifierTakenError)]
        assert len(winners) == 1
        assert len(conflicts) == 1
        assert await EdgeUser.find_all().count() == 1
        assert await EdgeIdentifier.find_all().count() == 2


# -- custom authorizers ----------------------------------------------------


async def test_custom_authorizers_acan_fallback() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        async_auth = make_auth(
            clock, rights=RightsSettings(), authorizer=AsyncOnlyAuthorizer()
        )
        ann = await register_user(async_auth)
        assert await async_auth.acan(ann, Right.READ) is True
        assert await async_auth.acan(ann, Right.EDIT) is False
        assert async_auth.can(ann, Right.READ) is False

        plain_auth = make_auth(
            clock, rights=RightsSettings(), authorizer=PlainOnlyAuthorizer()
        )
        assert await plain_auth.acan(ann, Right.READ) is True
        assert await plain_auth.acan(ann, Right.EDIT) is False


# -- sessions, tokens, and JWT revocation boundary -------------------------


async def test_an_unsaved_user_cannot_log_in() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock)
        with pytest.raises(AuthError, match="not saved") as caught:
            await auth.login(EdgeUser())
        assert caught.value.beanie_code == "auth"


@pytest.mark.parametrize("access_format", ["xml", []])
def test_access_format_is_validated_when_the_policy_is_built(
    access_format: Any,
) -> None:
    with pytest.raises(AuthSetupError, match="access_format") as caught:
        AccessRefresh(access_format=access_format)
    assert caught.value.beanie_hint
    assert AccessRefresh().access_format == "opaque"
    assert AccessRefresh(access_format="jwt").access_format == "jwt"


async def test_a_jwt_policy_without_jwt_settings_cannot_log_in() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock,
            tokens=TokenSettings(
                policies={"api": AccessRefresh(access_format="jwt")}
            ),
        )
        ann = await register_user(auth)
        with pytest.raises(
            AuthSetupError, match="needs the jwt setting"
        ) as caught:
            await auth.login(ann, policy="api")
        assert caught.value.beanie_code == "auth_setup"


async def test_session_sliding_and_absolute_limits() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock,
            tokens=TokenSettings(
                policies={
                    "web": Session(
                        idle=timedelta(minutes=45), absolute=timedelta(hours=1)
                    )
                }
            ),
        )
        ann = await register_user(auth)
        issued = await auth.login(ann)
        assert isinstance(issued, Issued)
        clock.advance(minutes=30)
        principal = await auth.principal_for_token(
            issued.token, kinds=("session",)
        )
        assert principal is not None
        assert principal.user.id == ann.id
        clock.advance(minutes=29)
        assert await auth.lookup(issued.token, kinds=("session",)) is not None
        clock.advance(minutes=2)
        assert await auth.lookup(issued.token, kinds=("session",)) is None


async def test_a_row_past_its_absolute_time_or_without_one() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock,
            tokens=TokenSettings(
                policies={"web": Session(idle=timedelta(hours=1))}
            ),
        )
        ann = await register_user(auth)
        issued = await auth.login(ann)
        assert isinstance(issued, Issued)
        row = await EdgeToken.find_one({"kind": "session"})
        assert row is not None

        # without absolute_at, session slides freely with use
        await row.set({EdgeToken.absolute_at: None})
        clock.advance(minutes=30)
        principal = await auth.principal_for_token(
            issued.token, kinds=("session",)
        )
        assert principal is not None
        assert principal.user.id == ann.id
        reloaded = await EdgeToken.find_one({"kind": "session"})
        assert reloaded is not None
        assert reloaded.expires_at is not None
        assert reloaded.expires_at.replace(tzinfo=UTC) == (
            clock.now + timedelta(hours=1)
        )

        # once absolute_at is in the past, lookup refuses even if expires_at is future
        await reloaded.set(
            {
                EdgeToken.expires_at: clock.now + timedelta(days=1),
                EdgeToken.absolute_at: clock.now - timedelta(seconds=1),
            }
        )
        assert await auth.lookup(issued.token, kinds=("session",)) is None


async def test_tokens_can_be_listed_by_kind() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock,
            tokens=TokenSettings(policies={"web": Session(), "key": Bearer()}),
        )
        ann = await register_user(auth)
        await auth.login(ann, policy="web")
        await auth.login(ann, policy="key", name="ci")
        assert {t.kind for t in await auth.tokens(ann)} == {"session", "api"}
        only_keys = await auth.tokens(ann, kinds=("api",))
        assert [t.name for t in only_keys] == ["ci"]


async def test_refresh_returns_none_for_deleted_user_or_removed_policy() -> (
    None
):
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(
            clock, tokens=TokenSettings(policies={"api": AccessRefresh()})
        )
        ann = await register_user(auth)
        bob = await register_user(
            auth, email="bob@example.com", username="bob"
        )
        ann_issued = await auth.login(ann, policy="api")
        bob_issued = await auth.login(bob, policy="api")
        assert isinstance(ann_issued, Issued)
        assert ann_issued.refresh_token is not None
        assert isinstance(bob_issued, Issued)
        assert bob_issued.refresh_token is not None

        await ann.delete()
        assert await auth.refresh(ann_issued.refresh_token) is None

        del auth.policies["api"]
        assert await auth.refresh(bob_issued.refresh_token) is None


async def test_jwt_revocation_without_config_and_at_exact_exp_plus_leeway() -> (
    None
):
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeRevokedJWT):
        no_jwt_auth = make_auth(
            clock, tokens=TokenSettings(jwt_revoked_model=EdgeRevokedJWT)
        )
        assert await no_jwt_auth.revoke_jwt("a.b.c") is False

        jwt_auth = make_auth(
            clock,
            tokens=TokenSettings(
                jwt=JWTConfig(
                    keys=KeyRing(SigningKey.generate(kid="k1")),
                    issuer=DEFAULT_ISSUER,
                    audience="api",
                ),
                jwt_revoked_model=EdgeRevokedJWT,
                policies={"mobile": AccessRefresh(access_format="jwt")},
            ),
        )
        ann = await register_user(jwt_auth)
        issued = await jwt_auth.login(ann, policy="mobile")
        assert isinstance(issued, Issued)
        assert issued.expires_at is not None
        assert jwt_auth.jwt is not None

        clock.now = (
            issued.expires_at + jwt_auth.jwt.leeway - timedelta(seconds=1)
        )
        assert await jwt_auth.principal_for_jwt(issued.token) is not None

        clock.now = issued.expires_at + jwt_auth.jwt.leeway
        assert await jwt_auth.principal_for_jwt(issued.token) is None
        assert await jwt_auth.revoke_jwt(issued.token) is False
        assert await EdgeRevokedJWT.find_all().count() == 0


# -- social login edge cases -----------------------------------------------


async def test_social_unsaved_user_bad_email_inactive_user_and_link_conflict() -> (
    None
):
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeSocial):
        auth = make_auth(
            clock,
            social=SocialSettings(
                social_model=EdgeSocial,
                authenticators=[StubProvider()],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
        )
        ident = ProviderIdentity(provider="google", subject="g-1")
        with pytest.raises(AuthError, match="not saved") as caught:
            await auth.link_account(EdgeUser(), ident)
        assert caught.value.beanie_code == "auth"
        assert await EdgeSocial.find_all().count() == 0

        created = await auth.resolve_identity(
            ProviderIdentity(
                provider="google",
                subject="g-bad-email",
                email="not an email",
                email_verified=True,
            )
        )
        assert created is not None
        assert await EdgeIdentifier.find_all().count() == 0
        assert await EdgeSocial.find_all().count() == 1

        ann = await register_user(auth)
        row = await EdgeIdentifier.find_one({"value": "ann@example.com"})
        assert row is not None
        await row.set({EdgeIdentifier.verified_at: clock.now})
        await ann.set({EdgeUser.is_active: False})
        assert (
            await auth.resolve_identity(
                ProviderIdentity(
                    provider="google",
                    subject="g-inactive",
                    email="ann@example.com",
                    email_verified=True,
                )
            )
            is None
        )

        bob = await register_user(
            auth, email="bob@example.com", username="bob"
        )
        await auth.link_account(bob, ident)
        with pytest.raises(
            IdentityConflictError, match="another user"
        ) as caught:
            await auth.link_account(ann, ident)
        assert caught.value.beanie_code == "identity_conflict"


# -- importing edge cases --------------------------------------------------


async def test_import_skips_existing_id_rolls_back_taken_social_and_reads_async_source() -> (
    None
):
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeSocial):
        auth = make_auth(
            clock,
            social=SocialSettings(social_model=EdgeSocial),
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        duplicate_id = ImportedUser(
            identifiers={"email": "other@example.com"}, id=ann.id
        )
        report = await import_users(auth, [duplicate_id])
        assert (report.created, report.skipped, report.failed) == (0, 1, [])
        assert (
            await EdgeIdentifier.find_one({"value": "other@example.com"})
            is None
        )

        await auth.link_account(
            ann, ProviderIdentity(provider="google", subject="g-1")
        )
        taken_social = ImportedUser(
            identifiers={"email": "bob@example.com"},
            social=(ProviderIdentity(provider="google", subject="g-1"),),
            id=ObjectId(),
        )
        social_report = await import_users(auth, [taken_social])
        assert (social_report.created, social_report.skipped) == (0, 0)
        [failure] = social_report.failed
        assert failure.source_id == taken_social.id
        assert failure.code == "import_failed"
        assert (
            await EdgeIdentifier.find_one({"value": "bob@example.com"}) is None
        )

        async def async_source():
            await asyncio.sleep(0)
            yield ImportedUser(identifiers={"email": "first@example.com"})
            yield ImportedUser(identifiers={"email": "second@example.com"})

        async_report = await import_users(auth, async_source(), keep_ids=False)
        assert async_report.created == 2


# -- password hashes, identifiers, JWT config, KeyRing, OAuthError, Basic --


def scrypt_hash(n: int, r: int, p: int) -> str:
    salt = base64.urlsafe_b64encode(b"salt-salt-salt-ab").decode().rstrip("=")
    digest = base64.urlsafe_b64encode(b"d" * 32).decode().rstrip("=")
    return f"beanie_scrypt${n}${r}${p}${salt}${digest}"


@pytest.mark.parametrize(
    "stored",
    [
        scrypt_hash(1, 8, 1),
        scrypt_hash(3, 8, 1),
        scrypt_hash(16, 0, 1),
        scrypt_hash(16, 8, 0),
        scrypt_hash(2**18, 8, 1),
        scrypt_hash(16, 17, 1),
        scrypt_hash(16, 8, 5),
        "pbkdf2_sha256$0$salt$aGFzaA==",
        "pbkdf2_sha256$5000001$salt$aGFzaA==",
        "pbkdf2_sha256$-1$salt$aGFzaA==",
        "pbkdf2_sha256$1000$",
        "pbkdf2_sha256$many$salt$x",
    ],
)
def test_out_of_range_or_malformed_hashes_never_match(stored: str) -> None:
    assert PasswordHasher(scrypt_n=16).verify(PASSWORD, stored).ok is False


def test_a_broken_bcrypt_hash_never_matches() -> None:
    pytest.importorskip("bcrypt")
    assert PasswordHasher().verify(PASSWORD, "$2b$12$short").ok is False


def test_identifier_kind_defaults_and_type_check() -> None:
    kind = IdentifierKind(name="nick")
    assert kind.prepare("  Ann  ") == "Ann"
    not_text: Any = 12345
    with pytest.raises(IdentifierError, match="must be text") as caught:
        Identifiers.email().prepare(not_text)
    assert caught.value.beanie_code == "identifier"


async def test_malformed_jwt_header_and_non_object_claims_are_refused() -> (
    None
):
    clock = MovableClock()
    config = JWTConfig(
        secret=DEFAULT_SECRET, issuer=DEFAULT_ISSUER, audience="api"
    )
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock, tokens=TokenSettings(jwt=config))

        def forge(header: bytes, claims: bytes) -> str:
            signing = f"{b64(header)}.{b64(claims)}"
            sig = hmac.new(
                config.key, signing.encode(), hashlib.sha256
            ).digest()
            return f"{signing}.{b64(sig)}"

        header = json.dumps({"alg": "HS256", "typ": "at+jwt"}).encode()
        for bad in (
            f"{b64(b'not json')}.{b64(b'{}')}.{b64(b'x')}",
            f"{b64(b'[255')}.{b64(b'{}')}.{b64(b'x')}",
            forge(header, b"[1, 2]"),
            forge(header, b"\xff\xfe"),
        ):
            assert await auth.principal_for_jwt(bad) is None


def test_jwt_config_with_keys_keyring_iteration_and_oauth_error_code() -> None:
    first = SigningKey.generate(kid="k1")
    second = SigningKey.generate(kid="k2")
    ring = KeyRing(first, second)
    assert [key.kid for key in ring] == ["k1", "k2"]

    config = JWTConfig(keys=ring, issuer=DEFAULT_ISSUER, audience="api")
    with pytest.raises(JWTSetupError, match="keys, not a secret") as caught:
        _ = config.key
    assert caught.value.beanie_code == "jwt_setup"

    with pytest.raises(
        OAuthSetupError, match="the code must be one of"
    ) as caught:
        OAuthError("because", "why")
    assert caught.value.beanie_code == "o_auth_setup"
    assert OAuthError("cancelled").beanie_code == "cancelled"


async def test_basic_credentials_without_a_username_give_nothing() -> None:
    clock = MovableClock()
    async with init(EdgeUser, EdgeIdentifier, EdgeToken):
        auth = make_auth(clock)
        found = (
            await BasicStrategy().identify(
                auth,
                Credential(value="a password", transport="basic"),
                RequestInfo(),
            )
        ).principal
        assert found is None
