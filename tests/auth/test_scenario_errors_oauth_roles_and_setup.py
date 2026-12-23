"""End-to-end public-API scenarios for Dimension 4 (Part 2): OAuth link/unlink
errors, callback & open-redirect defenses, provider email changes, RBAC setup
& drift handling, corrupted user rows, setup misconfigurations, and atomic
registration rollback."""

import logging
import subprocess
import sys
from enum import StrEnum
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from beanie.auth import (
    Auth,
    Backend,
    HeaderTransport,
    Hooks,
    Identifier,
    Identifiers,
    JWTConfig,
    LinkPolicy,
    LoginThrottle,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RightsSettings,
    Role,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    StoredRole,
    Token,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.keys import KeyRing, SigningKey
from beanie.auth.oauth import OIDC, OAuthService
from beanie.exceptions import (
    AuthSetupError,
    IdentifierTakenError,
    IdentityConflictError,
    JWTSetupError,
    LastSignInMethodError,
    StoredDataError,
)
from beanie.fastapi import add_beanie_error_handlers
from beanie.queries import OnError
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init
from tests.support.oauth_providers import ISSUER, LocalOIDC, serve_oidc
from tests.support.process import IMPORT_BLOCKER, REPOSITORY

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
SECRET = "e secret of at least 32 bytes, ok!"
BASE_URL = "https://app.example.test"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"


# ---- File-local Document models and Right enums ------------------------------


class OAuthErrUser(User):
    class Settings:
        name = "scenario_err_oauth_users"


class OAuthErrIdentifier(Identifier):
    class Settings:
        name = "scenario_err_oauth_identifiers"
        indexes = Identifier.Settings.indexes


class OAuthErrToken(Token):
    class Settings:
        name = "scenario_err_oauth_tokens"
        indexes = Token.Settings.indexes


class OAuthErrSocial(SocialAccount):
    class Settings:
        name = "scenario_err_oauth_socials"
        indexes = SocialAccount.Settings.indexes


class OAuthErrRole(StoredRole):
    class Settings:
        name = "scenario_err_oauth_roles"
        indexes = StoredRole.Settings.indexes


class AgedUser(User):
    age: int = 0

    class Settings:
        name = "scenario_err_aged_users"


class AgedIdentifier(Identifier):
    class Settings:
        name = "scenario_err_aged_identifiers"
        indexes = Identifier.Settings.indexes


class AgedToken(Token):
    class Settings:
        name = "scenario_err_aged_tokens"
        indexes = Token.Settings.indexes


class PostRight(StrEnum):
    READ = "post.read"
    EDIT = "post.edit"


class ForeignRight(StrEnum):
    RUN = "foreign.run"


# ---- AUTH-51 -----------------------------------------------------------------


async def test_oauth_link_reauth_throttle_last_sign_in_method_and_conflict(
    tmp_path: Path,
) -> None:
    """AUTH-51: POST /oauth/github/link requires recent auth or password
    (403 reauthentication_required, then 429 + Retry-After on wrong passwords);
    passwordless user past 10m gets 403; unlinking last sign-in method raises
    409 LastSignInMethodError; linking another user's subject raises 409."""
    clock = MovableClock(DEFAULT_START)
    mono = [1000.0]

    google_idp = LocalOIDC(client_id="cid", client_secret="csecret")
    github_idp = LocalOIDC(client_id="cid", client_secret="csecret")

    async with (
        serve_oidc(tmp_path, google_idp) as (_, google_transport),
        serve_oidc(tmp_path, github_idp) as (_, github_transport),
    ):
        google = OIDC(
            "google",
            discovery_url=DISCOVERY,
            client_id="cid",
            client_secret="csecret",
            transport=google_transport,
        )
        github = OIDC(
            "github",
            discovery_url=DISCOVERY,
            client_id="cid",
            client_secret="csecret",
            transport=github_transport,
        )
        throttle = LoginThrottle(
            per_user=2, per_address=10, window=60, clock=lambda: mono[0]
        )
        auth = Auth(
            user_model=OAuthErrUser,
            identifier_model=OAuthErrIdentifier,
            token_model=OAuthErrToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET),
            throttle=throttle,
            tokens=TokenSettings(policies={"web": Session()}),
            social=SocialSettings(
                social_model=OAuthErrSocial,
                authenticators=[google, github],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
            clock=clock,
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(fa.router(), prefix="/auth")
        app.include_router(fa.oauth_router(base_url=BASE_URL, prefix="/oauth"))

        async with init(*auth.models):
            ann = await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
            await auth.link_account(
                ann, ProviderIdentity(provider="google", subject="g-ann")
            )
            bob = await auth.register(
                identifiers={"email": "bob@example.com"}, password=None
            )
            await auth.link_account(
                bob, ProviderIdentity(provider="google", subject="g-bob")
            )
            await auth.link_account(
                bob, ProviderIdentity(provider="github", subject="gh-bob")
            )

            # Step 1: ann calls POST /oauth/github/link with missing/wrong password -> 403 then 429.
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=BASE_URL,
            ) as ann_client:
                login_r = await ann_client.post(
                    "/auth/login",
                    json={
                        "identifier": "ann@example.com",
                        "password": PASSWORD,
                    },
                )
                assert login_r.status_code == 204
                csrf = ann_client.cookies["beanie_csrf"]

                r_missing = await ann_client.post(
                    "/oauth/github/link",
                    headers={"x-csrf-token": csrf},
                    json={},
                )
                assert r_missing.status_code == 403
                assert (
                    r_missing.json()["detail"]["code"]
                    == "reauthentication_required"
                )

                r_bad = await ann_client.post(
                    "/oauth/github/link",
                    headers={"x-csrf-token": csrf},
                    json={"password": "wrong password"},
                )
                assert r_bad.status_code == 403

                r_429 = await ann_client.post(
                    "/oauth/github/link",
                    headers={"x-csrf-token": csrf},
                    json={"password": "wrong password"},
                )
                assert r_429.status_code == 429
                assert int(r_429.headers["retry-after"]) >= 1

            # Step 2: passwordless bob logs in via Google OIDC, then waits 11m -> 403 reauthentication_required.
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=BASE_URL,
                follow_redirects=False,
            ) as bob_client:
                g_start = await bob_client.get("/oauth/google/login")
                assert g_start.status_code == 303
                g_q = parse_qs(urlparse(g_start.headers["location"]).query)
                g_code = google_idp.authorize(
                    sub="g-bob",
                    email="bob@example.com",
                    redirect_uri=f"{BASE_URL}/oauth/google/callback",
                    nonce=g_q["nonce"][0],
                    code_challenge=g_q["code_challenge"][0],
                )
                g_cb = await bob_client.get(
                    f"/oauth/google/callback?code={g_code}&state={g_q['state'][0]}"
                )
                assert g_cb.status_code == 303
                bob_csrf = bob_client.cookies["beanie_csrf"]

                clock.advance(minutes=11)
                r_stale = await bob_client.post(
                    "/oauth/github/link",
                    headers={"x-csrf-token": bob_csrf, "origin": BASE_URL},
                    json={},
                )
                assert r_stale.status_code == 403
                assert (
                    r_stale.json()["detail"]["code"]
                    == "reauthentication_required"
                )

            # Step 3: bob unlinks github (ok), logs in fresh via Google OIDC,
            # then tries to unlink his last method -> 409.
            await auth.unlink_account(bob, "github")
            with pytest.raises(LastSignInMethodError) as last_err:
                await auth.unlink_account(bob, "google")
            assert last_err.value.beanie_hint

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=BASE_URL,
                follow_redirects=False,
            ) as bob_fresh_client:
                g2_start = await bob_fresh_client.get("/oauth/google/login")
                assert g2_start.status_code == 303
                g2_q = parse_qs(urlparse(g2_start.headers["location"]).query)
                g2_code = google_idp.authorize(
                    sub="g-bob",
                    email="bob@example.com",
                    redirect_uri=f"{BASE_URL}/oauth/google/callback",
                    nonce=g2_q["nonce"][0],
                    code_challenge=g2_q["code_challenge"][0],
                )
                g2_cb = await bob_fresh_client.get(
                    f"/oauth/google/callback?code={g2_code}&state={g2_q['state'][0]}"
                )
                assert g2_cb.status_code == 303
                bob_csrf2 = bob_fresh_client.cookies["beanie_csrf"]
                r_409 = await bob_fresh_client.post(
                    "/oauth/google/unlink",
                    headers={"x-csrf-token": bob_csrf2, "origin": BASE_URL},
                    json={},
                )
                assert r_409.status_code == 409

            # Step 4: ann tries to link a GitHub subject already linked to bob -> IdentityConflictError.
            await auth.link_account(
                bob, ProviderIdentity(provider="github", subject="gh-bob")
            )
            with pytest.raises(
                IdentityConflictError, match="already linked to another user"
            ) as conf_err:
                await auth.link_account(
                    ann, ProviderIdentity(provider="github", subject="gh-bob")
                )
            assert conf_err.value.beanie_hint


# ---- AUTH-53 -----------------------------------------------------------------


async def test_oauth_callback_errors_and_open_redirect_next_sanitization(
    tmp_path: Path,
) -> None:
    """AUTH-53: OAuth callbacks with error=access_denied, missing/mismatched
    cookie, and replayed code redirect cleanly to /login?error=... clearing
    beanie_oauth; non-local next values sanitize to /."""
    idp = LocalOIDC(client_id="cid", client_secret="csecret")
    async with serve_oidc(tmp_path, idp) as (_, transport):
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="cid",
            client_secret="csecret",
            transport=transport,
        )
        auth = Auth(
            user_model=OAuthErrUser,
            identifier_model=OAuthErrIdentifier,
            token_model=OAuthErrToken,
            identifiers=[Identifiers.email()],
            secrets=Secrets(current=SECRET),
            tokens=TokenSettings(policies={"web": Session()}),
            social=SocialSettings(
                social_model=OAuthErrSocial,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
        )
        fa = FastAPIAuth(auth)
        app = FastAPI()
        add_beanie_error_handlers(app)
        app.include_router(
            fa.oauth_router(
                base_url=BASE_URL, prefix="/oauth", error_url="/login"
            )
        )

        async with (
            init(*auth.models),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url=BASE_URL,
                follow_redirects=False,
            ) as client,
        ):
            # (1) ?error=access_denied with active flow cookie -> /login?error=cancelled & clears beanie_oauth.
            cancel_start = await client.get(
                "/oauth/fake/login?next=/dashboard"
            )
            assert cancel_start.status_code == 303
            cancel_q = parse_qs(
                urlparse(cancel_start.headers["location"]).query
            )
            r1 = await client.get(
                f"/oauth/fake/callback?error=access_denied&state={cancel_q['state'][0]}",
                headers={
                    "cookie": f"beanie_oauth={cancel_start.cookies['beanie_oauth']}"
                },
            )
            assert r1.status_code == 303
            assert r1.headers["location"] == "/login?error=cancelled"
            assert "beanie_oauth=" in r1.headers.get("set-cookie", "")

            # (2) Missing beanie_oauth cookie -> /login?error=session_expired.
            r2 = await client.get("/oauth/fake/callback?code=abc&state=xyz")
            assert r2.status_code == 303
            assert r2.headers["location"] == "/login?error=session_expired"

            # (3) Replayed authorization code -> /login?error=provider_error.
            start = await client.get("/oauth/fake/login?next=/dashboard")
            assert start.status_code == 303
            query = parse_qs(urlparse(start.headers["location"]).query)
            state = query["state"][0]
            nonce = query["nonce"][0]
            challenge = query["code_challenge"][0]
            code = idp.authorize(
                sub="u-53",
                email="u53@example.com",
                redirect_uri=f"{BASE_URL}/oauth/fake/callback",
                nonce=nonce,
                code_challenge=challenge,
            )
            flow_cookie = start.cookies["beanie_oauth"]

            ok_cb = await client.get(
                f"/oauth/fake/callback?code={code}&state={state}",
                headers={"cookie": f"beanie_oauth={flow_cookie}"},
            )
            assert ok_cb.status_code == 303
            assert ok_cb.headers["location"] == "/dashboard"

            replay_cb = await client.get(
                f"/oauth/fake/callback?code={code}&state={state}",
                headers={"cookie": f"beanie_oauth={flow_cookie}"},
            )
            assert replay_cb.status_code == 303
            assert (
                replay_cb.headers["location"] == "/login?error=provider_error"
            )

            # (4) Non-local next values sanitize to "/".
            for evil_next in (
                "//evil.example",
                "https://evil.example/p",
                "/\\evil",
            ):
                s = await client.get(
                    "/oauth/fake/login", params={"next": evil_next}
                )
                assert s.status_code == 303
                q = parse_qs(urlparse(s.headers["location"]).query)
                c = idp.authorize(
                    sub="u-53",
                    email="u53@example.com",
                    redirect_uri=f"{BASE_URL}/oauth/fake/callback",
                    nonce=q["nonce"][0],
                    code_challenge=q["code_challenge"][0],
                )
                cb = await client.get(
                    f"/oauth/fake/callback?code={c}&state={q['state'][0]}",
                    headers={
                        "cookie": f"beanie_oauth={s.cookies['beanie_oauth']}"
                    },
                )
                assert cb.status_code == 303
                assert cb.headers["location"] == "/"


# ---- AUTH-54 -----------------------------------------------------------------


async def test_provider_email_change_hook_and_collision_protection(
    tmp_path: Path,
) -> None:
    """AUTH-54: OIDC email change fires on_provider_email_changed and updates
    SocialAccount.email; changing to another local user's email never hijacks
    that user or corrupts their Identifier uniqueness."""
    email_changes: list[tuple[Any, str | None, str | None]] = []

    def on_change(
        user: OAuthErrUser, old: str | None, new: str | None
    ) -> None:
        email_changes.append((user.id, old, new))

    idp = LocalOIDC(client_id="cid", client_secret="csecret")
    async with serve_oidc(tmp_path, idp) as (_, transport):
        provider = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="cid",
            client_secret="csecret",
            transport=transport,
        )
        auth = Auth(
            user_model=OAuthErrUser,
            identifier_model=OAuthErrIdentifier,
            token_model=OAuthErrToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET),
            hooks=Hooks(on_provider_email_changed=on_change),
            social=SocialSettings(
                social_model=OAuthErrSocial,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
        )
        svc = OAuthService(auth, base_url=BASE_URL)

        async def do_oidc_login(email: str) -> Any:
            begun = await svc.begin("fake")
            q = parse_qs(urlparse(begun.url).query)
            code = idp.authorize(
                sub="sub-ann-54",
                email=email,
                redirect_uri=svc.callback_url("fake"),
                nonce=q["nonce"][0],
                code_challenge=q["code_challenge"][0],
            )
            return await svc.finish(
                "fake", {"code": code, "state": q["state"][0]}, begun.cookie
            )

        async with init(*auth.models):
            bob = await auth.register(
                identifiers={"email": "bob@example.com"}, password=PASSWORD
            )
            first = await do_oidc_login("ann@old.example")
            ann = first.user
            assert ann.id != bob.id

            # Step 1: ann's provider email changes to ann@new.example.
            second = await do_oidc_login("ann@new.example")
            assert second.user.id == ann.id
            assert email_changes == [
                (ann.id, "ann@old.example", "ann@new.example")
            ]

            social_row = await OAuthErrSocial.find_one(
                {"provider": "fake", "subject": "sub-ann-54"}
            )
            assert social_row is not None
            assert social_row.email == "ann@new.example"

            # Step 2: ann's provider email changes to bob@example.com -> never hijacks bob.
            third = await do_oidc_login("bob@example.com")
            assert third.user.id == ann.id

            bob_owner = await auth.find_user("email", "bob@example.com")
            assert bob_owner is not None
            assert bob_owner.id == bob.id


# ---- AUTH-55 -----------------------------------------------------------------


async def test_rbac_string_and_unknown_enum_refusal_admin_protection_and_drifted_roles(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AUTH-55: raw string right, unregistered enum, and 'admin' role writes
    raise AuthSetupError with hints; load_roles logs warning for drifted DB
    role, skips only the drifted role, and keeps valid roles functional."""
    auth = Auth(
        user_model=OAuthErrUser,
        identifier_model=OAuthErrIdentifier,
        token_model=OAuthErrToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        right_types=[PostRight],
        rights=RightsSettings(
            role_model=OAuthErrRole,
        ),
        mfa=MFARealm.disabled(),
    )

    async with init(*auth.models):
        await auth.create_role(
            Role(name="editor", rights={PostRight.READ, PostRight.EDIT})
        )
        # Insert a drifted role raw in MongoDB with a typo and wildcard pattern.
        await OAuthErrRole.get_pymongo_collection().insert_one(
            {"name": "legacy", "rights": ["post.raed", "orders*:read"]}
        )

        editor = await auth.register(
            identifiers={"email": "ed@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        legacy_user = await auth.register(
            identifiers={"email": "leg@example.com"},
            password=PASSWORD,
            roles=["legacy"],
        )

        # Step 1: raw string and unregistered enum raise AuthSetupError with hints.
        with pytest.raises(AuthSetupError) as str_err:
            auth.can(editor, cast(Any, "post.read"))
        assert str_err.value.beanie_hint

        with pytest.raises(AuthSetupError) as foreign_err:
            auth.can(editor, ForeignRight.RUN)
        assert foreign_err.value.beanie_hint

        # Step 2: create_role / save_role / delete_role on "admin" raise AuthSetupError.
        with pytest.raises(AuthSetupError) as c_err:
            await auth.create_role(Role(name="admin", rights={PostRight.READ}))
        assert c_err.value.beanie_hint

        with pytest.raises(AuthSetupError) as s_err:
            await auth.save_role(Role(name="admin", rights={PostRight.READ}))
        assert s_err.value.beanie_hint

        with pytest.raises(AuthSetupError) as d_err:
            await auth.delete_role("admin")
        assert d_err.value.beanie_hint

        # Step 3: load_roles() logs warning naming "legacy" + "post.raed", skips legacy, keeps editor.
        with caplog.at_level(logging.WARNING, logger="beanie.auth"):
            await auth.load_roles()
        warnings_text = " ".join(r.getMessage() for r in caplog.records)
        assert "legacy" in warnings_text
        assert "post.raed" in warnings_text

        assert auth.can(editor, PostRight.EDIT) is True
        assert auth.can(legacy_user, PostRight.READ) is False


# ---- AUTH-56 -----------------------------------------------------------------


async def test_corrupted_user_row_collect_raw_and_loud_authenticate_failure() -> (
    None
):
    """AUTH-56: OnError.COLLECT collects malformed user row without aborting,
    .raw() returns raw dict for repair, and auth.authenticate fails loudly."""
    hasher = PasswordHasher(scrypt_n=2**12)
    auth = Auth(
        user_model=AgedUser,
        identifier_model=AgedIdentifier,
        token_model=AgedToken,
        identifiers=[Identifiers.email()],
        hasher=hasher,
        mfa=MFARealm.disabled(),
    )

    async with init(*auth.models):
        good = await auth.register(
            identifiers={"email": "good@example.com"},
            password=PASSWORD,
            age=30,
        )
        raw_res = await AgedUser.get_pymongo_collection().insert_one(
            {
                "age": "not-an-int",
                "roles": 123,
                "is_active": True,
                "password_hash": hasher.hash(PASSWORD),
            }
        )
        bad_id = raw_res.inserted_id
        await AgedIdentifier(
            user_id=bad_id, kind="email", value="bad@example.com"
        ).insert()

        # Step 1: OnError.COLLECT collects bad row without aborting; .raw() returns raw dicts.
        collected = await AgedUser.find_all(on_error=OnError.COLLECT).to_list()
        assert len(collected.documents) == 1
        assert collected.documents[0].id == good.id
        assert len(collected.errors) == 1

        raw_rows = await AgedUser.find_all().raw().to_list()
        raw_by_id = {r["_id"]: r for r in raw_rows}
        assert raw_by_id[bad_id]["age"] == "not-an-int"
        assert raw_by_id[bad_id]["roles"] == 123

        # Step 2: authenticate on corrupted user fails loudly (StoredDataError), never silently grants access.
        with pytest.raises(StoredDataError) as bad_err:
            await auth.authenticate("bad@example.com", PASSWORD)
        assert isinstance(bad_err.value.__cause__, ValidationError)
        assert bad_err.value.beanie_hint


# ---- AUTH-57 -----------------------------------------------------------------


async def test_auth_misconfigurations_and_missing_optional_extras_fail_with_hints() -> (
    None
):
    """AUTH-57: invalid Auth/Secrets/Backend/JWTConfig/register/create_role
    calls and missing webauthn/joserfc extras all fail loudly with hints."""
    # Missing mfa=
    with pytest.raises(AuthSetupError) as e_mfa:
        cast(Any, Auth)(user_model=OAuthErrUser)
    assert e_mfa.value.beanie_hint

    # Short secret (relies on Pydantic ValidationError directly)
    with pytest.raises(ValidationError, match="at least 32 bytes"):
        Secrets(current="short")

    # HeaderTransport without credential_source
    with pytest.raises(AuthSetupError) as e_hdr:
        Backend(HeaderTransport("X-User"), TokenStrategy())
    assert e_hdr.value.beanie_hint

    # JWTConfig with both secret and keys
    with pytest.raises(JWTSetupError) as e_jwt:
        JWTConfig(
            secret=b"a" * 32,
            keys=KeyRing(SigningKey.generate("ES256", kid="k1")),
            issuer="https://app.test",
            audience="api",
        )
    assert e_jwt.value.beanie_hint

    auth = Auth(
        user_model=OAuthErrUser,
        identifier_model=OAuthErrIdentifier,
        token_model=OAuthErrToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        mfa=MFARealm.disabled(),
    )
    async with init(*auth.models):
        # register(..., password_hash="x")
        with pytest.raises(AuthSetupError) as e_pw:
            await auth.register(
                identifiers={"email": "x@example.com"}, password_hash="x"
            )
        assert e_pw.value.beanie_hint

        # create_role without role_model
        with pytest.raises(AuthSetupError) as e_role:
            await auth.create_role(Role(name="editor", rights=set()))
        assert e_role.value.beanie_hint

    # Subprocess with webauthn blocked -> MissingDependencyError + pip install hint.
    proc_webauthn = subprocess.run(
        [
            sys.executable,
            "-c",
            "BLOCKED = ('webauthn',)\n"
            + IMPORT_BLOCKER
            + "\nimport asyncio\n"
            + "from beanie.auth import Auth, MFA, MFARealm, PasskeySettings, Secrets, User\n"
            + "a = Auth(user_model=User, secrets=Secrets(current='s'*32), mfa=MFARealm.required())\n"
            + "m = MFA(a, issuer='Acme', passkeys=PasskeySettings(rp_id='example.com', origins=('https://example.com',)))\n"
            + "asyncio.run(m.passkey_authentication_begin())\n",
        ],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_webauthn.returncode != 0
    assert "MissingDependencyError" in proc_webauthn.stderr
    assert "pip install" in proc_webauthn.stderr

    # Subprocess with joserfc blocked -> MissingDependencyError + pip install hint.
    proc_jose = subprocess.run(
        [
            sys.executable,
            "-c",
            "BLOCKED = ('joserfc',)\n"
            + IMPORT_BLOCKER
            + "\nfrom beanie.auth.keys import SigningKey\n"
            + "SigningKey.generate('ES256', kid='k1')\n",
        ],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_jose.returncode != 0
    assert "MissingDependencyError" in proc_jose.stderr
    assert "pip install" in proc_jose.stderr


# ---- AUTH-60 -----------------------------------------------------------------


async def test_register_duplicate_identifier_cleans_up_orphans_atomically() -> (
    None
):
    """AUTH-60: registering with a free email and a taken username raises
    IdentifierTakenError and leaves 0 orphan User or Identifier rows for the
    free email, so a subsequent registration succeeds cleanly."""
    auth = Auth(
        user_model=OAuthErrUser,
        identifier_model=OAuthErrIdentifier,
        token_model=OAuthErrToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        hasher=PasswordHasher(scrypt_n=2**12),
        mfa=MFARealm.disabled(),
    )

    async with init(*auth.models):
        existing = await auth.register(
            identifiers={"email": "owner@example.com", "username": "taken"},
            password=PASSWORD,
        )

        with pytest.raises(IdentifierTakenError) as taken_err:
            await auth.register(
                identifiers={"email": "free@example.com", "username": "taken"},
                password=PASSWORD,
            )
        assert taken_err.value.beanie_hint

        # 0 orphan User rows and 0 orphan Identifier rows for free@example.com.
        assert await OAuthErrUser.count() == 1
        assert await auth.find_user("email", "free@example.com") is None
        assert (
            await OAuthErrIdentifier.find_one(
                {"kind": "email", "value": "free@example.com"}
            )
            is None
        )

        # Subsequent registration with free@example.com + free_user succeeds.
        created = await auth.register(
            identifiers={"email": "free@example.com", "username": "free_user"},
            password=PASSWORD,
        )
        assert created.id != existing.id
        assert await OAuthErrUser.count() == 2
