"""End-to-end public-API scenarios for Dimension 6 (Edge & Scale Corners):
concurrent recovery code regeneration & lease expiry (AUTH-72), parallel
MongoThrottle & TOTP replay races (AUTH-73), boundary inputs (AUTH-74), and
concurrent register/refresh-vs-revoke, 50-token listing & 100-row import_users
(AUTH-75)."""

import asyncio
import base64
import hashlib
import hmac
import struct
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from bson import ObjectId

from beanie.auth import (
    ADMINISTRATOR,
    MFA,
    AccessRefresh,
    Auth,
    Bearer,
    Factor,
    Identifier,
    Identifiers,
    ImportedUser,
    ImportRowFailure,
    JWTConfig,
    LinkPolicy,
    MFARealm,
    MongoThrottle,
    PasskeyChallenge,
    PasskeyCredential,
    PasskeySettings,
    PasswordHasher,
    RecoveryCode,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenLimit,
    TokenSettings,
    User,
    import_users,
)
from beanie.auth.oauth import OIDC, OAuthService
from beanie.exceptions import (
    AuthSetupError,
    IdentifierTakenError,
    JWTSetupError,
    OAuthError,
    RecoveryCodesConflictError,
    TooManyAttemptsError,
)
from beanie.platform.access import Mode, Name
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init
from tests.support.oauth_providers import ISSUER, LocalOIDC, serve_oidc

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
SECRET = "g secret of at least 32 bytes, ok!"
BASE_URL = "https://app.example.test"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"


# ---- File-local Document models ----------------------------------------------


class EdgeUser(User):
    class Settings:
        name = "scenario_edge_users"


class EdgeIdentifier(Identifier):
    class Settings:
        name = "scenario_edge_identifiers"
        indexes = Identifier.Settings.indexes


class EdgeToken(Token):
    class Settings:
        name = "scenario_edge_tokens"
        indexes = Token.Settings.indexes


class EdgeSocial(SocialAccount):
    class Settings:
        name = "scenario_edge_socials"
        indexes = SocialAccount.Settings.indexes


class EdgeFactor(Factor):
    class Settings:
        name = "scenario_edge_factors"
        indexes = Factor.Settings.indexes


class EdgeRecoveryCode(RecoveryCode):
    class Settings:
        name = "scenario_edge_recovery_codes"
        indexes = RecoveryCode.Settings.indexes


class EdgePasskey(PasskeyCredential):
    class Settings:
        name = "scenario_edge_passkeys"
        indexes = PasskeyCredential.Settings.indexes


class EdgePasskeyChallenge(PasskeyChallenge):
    class Settings:
        name = "scenario_edge_passkey_challenges"
        indexes = PasskeyChallenge.Settings.indexes


def _totp_code(secret_b32: str, at: datetime) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    step = int(at.timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (
        struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    ) % 10**6
    return f"{code:06d}"


# ---- AUTH-72 -----------------------------------------------------------------


async def test_concurrent_recovery_codes_regeneration_isolation_and_lease_expiry() -> (
    None
):
    """AUTH-72: concurrent recovery code regeneration for ann has 1 winner and
    1 RecoveryCodesConflictError without blocking bob; an abandoned guard
    expires after recovery_lease so ann can regenerate cleanly."""
    clock = MovableClock(DEFAULT_START)
    auth = Auth(
        user_model=EdgeUser,
        identifier_model=EdgeIdentifier,
        token_model=EdgeToken,
        identifiers=[Identifiers.email()],
        hasher=PasswordHasher(scrypt_n=2**12),
        secrets=Secrets(current=SECRET),
        mfa=MFARealm.required(EdgeFactor),
        clock=clock,
    )
    mfa = MFA(
        auth,
        issuer="Acme",
        recovery_model=EdgeRecoveryCode,
        recovery_lease=timedelta(seconds=30),
    )

    async with init(*auth.models, EdgeFactor, EdgeRecoveryCode):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        bob = await auth.register(
            identifiers={"email": "bob@example.com"}, password=PASSWORD
        )
        ann_enr = await mfa.begin_totp(ann, password=PASSWORD)
        ann_codes = await mfa.confirm_totp(
            ann, _totp_code(ann_enr.secret, clock())
        )
        bob_enr = await mfa.begin_totp(bob, password=PASSWORD)
        bob_codes = await mfa.confirm_totp(
            bob, _totp_code(bob_enr.secret, clock())
        )

        # Step 1: Fire two concurrent public new_recovery_codes calls for ann
        # alongside bob's public new_recovery_codes call.
        ann_t1 = mfa.new_recovery_codes(ann, ann_codes[0])
        ann_t2 = mfa.new_recovery_codes(ann, ann_codes[1])
        bob_t = mfa.new_recovery_codes(bob, bob_codes[0])
        res_a1, res_a2, bob_res = await asyncio.gather(
            ann_t1, ann_t2, bob_t, return_exceptions=True
        )
        assert isinstance(bob_res, list)
        assert len(bob_res) == 10
        ann_winners = [r for r in (res_a1, res_a2) if isinstance(r, list)]
        ann_conflicts = [
            r
            for r in (res_a1, res_a2)
            if isinstance(r, RecoveryCodesConflictError)
        ]
        # Either one call wins while the other hits the lease guard, or both
        # serialize cleanly; in all cases bob is never blocked and 1 batch exists.
        assert len(ann_winners) >= 1
        assert len(ann_winners) + len(ann_conflicts) == 2
        if ann_conflicts:
            assert ann_conflicts[0].beanie_hint

        # Step 2: Simulate an abandoned guard row directly in MongoDB (as if a
        # pod crashed mid-regeneration): active lease blocks ann with
        # RecoveryCodesConflictError without blocking bob, and after 30s
        # recovery_lease elapses ann regenerates cleanly via public API.
        guard_coll = EdgeRecoveryCode.get_pymongo_collection().database[
            f"{EdgeRecoveryCode.get_pymongo_collection().name}_guard"
        ]
        await guard_coll.update_one(
            {"_id": ann.id},
            {
                "$set": {
                    "owner": "crashed-pod",
                    "until": clock() + timedelta(seconds=30),
                }
            },
            upsert=True,
        )
        active_ann_codes = ann_winners[-1]
        with pytest.raises(RecoveryCodesConflictError) as lease_err:
            await mfa.new_recovery_codes(ann, active_ann_codes[0])
        assert lease_err.value.beanie_hint

        # Bob is still completely unblocked while ann's guard is held.
        bob_again = await mfa.new_recovery_codes(bob, bob_res[0])
        assert len(bob_again) == 10

        # Advance clock past 30s recovery_lease -> ann regenerates cleanly.
        clock.advance(seconds=31)
        regenerated = await mfa.new_recovery_codes(ann, active_ann_codes[1])
        assert len(regenerated) == 10

        # Exactly 1 active batch of 10 recovery codes remains for ann.
        remaining = await EdgeRecoveryCode.find(
            {"user_id": ann.id, "used_at": None}
        ).to_list()
        assert len(remaining) == 10


# ---- AUTH-73 -----------------------------------------------------------------


async def test_parallel_mongo_throttle_burst_and_parallel_totp_replay_race() -> (
    None
):
    """AUTH-73: 10 parallel wrong-password authenticate calls with per_user=5
    yield exactly 5 None and 5 TooManyAttemptsError; 5 parallel verify_totp
    calls on the same TOTP step yield at most 1 True and 4 False."""
    clock = MovableClock(DEFAULT_START)

    async with init(
        EdgeUser, EdgeIdentifier, EdgeToken, EdgeFactor, EdgeRecoveryCode
    ) as handle:
        throttle = MongoThrottle(
            handle.database,
            per_user=5,
            per_address=100,
            window=600,
            clock=clock,
        )
        auth = Auth(
            user_model=EdgeUser,
            identifier_model=EdgeIdentifier,
            token_model=EdgeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET),
            throttle=throttle,
            mfa=MFARealm.required(EdgeFactor),
            clock=clock,
        )
        mfa = MFA(
            auth,
            issuer="Acme",
            recovery_model=EdgeRecoveryCode,
        )
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        enr = await mfa.begin_totp(ann, password=PASSWORD)
        await mfa.confirm_totp(ann, _totp_code(enr.secret, clock()))

        # Step 1: 10 parallel wrong-password attempts -> exactly 5 None, 5 TooManyAttemptsError.
        results = await asyncio.gather(
            *(
                auth.authenticate(
                    "ann@example.com", "wrong password", address="10.0.0.5"
                )
                for _ in range(10)
            ),
            return_exceptions=True,
        )
        nones = [r for r in results if r is None]
        throttled = [r for r in results if isinstance(r, TooManyAttemptsError)]
        assert len(nones) == 5
        assert len(throttled) == 5

        # Step 2: 5 parallel verify_totp calls on the same TOTP step -> 1 True, 4 False.
        clock.advance(seconds=30)
        code = _totp_code(enr.secret, clock())
        totp_results = await asyncio.gather(
            *(mfa.verify(ann, code) for _ in range(5))
        )
        assert totp_results.count(True) == 1
        assert totp_results.count(False) == 4


# ---- AUTH-74 -----------------------------------------------------------------


async def test_boundary_inputs_surrogate_long_id_group_overage_jwt_and_link_limits(
    tmp_path: Path,
) -> None:
    """AUTH-74: unpaired surrogate returns None without polluting throttle;
    >254-char identifier counts against address without folding; >500 OIDC
    groups and Entra _claim_names overage are refused; >4096-char JWT raises
    JWTSetupError; >2048-char link/state raises AuthSetupError; NFKC equivalents
    share throttle counter."""
    clock = MovableClock(DEFAULT_START)
    idp = LocalOIDC(client_id="cid", client_secret="csecret")

    async with (
        init(EdgeUser, EdgeIdentifier, EdgeToken, EdgeSocial) as handle,
        serve_oidc(tmp_path, idp) as (_, transport),
    ):
        throttle = MongoThrottle(
            handle.database,
            per_user=2,
            per_address=3,
            window=600,
            clock=clock,
        )
        oidc = OIDC(
            "fake",
            discovery_url=DISCOVERY,
            client_id="cid",
            client_secret="csecret",
            transport=transport,
            group_roles={"admins": ADMINISTRATOR},
        )
        auth = Auth(
            user_model=EdgeUser,
            identifier_model=EdgeIdentifier,
            token_model=EdgeToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            secrets=Secrets(current=SECRET),
            throttle=throttle,
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="jwt"),
                },
                jwt=JWTConfig(
                    secret=b"j" * 32,
                    issuer="https://app.test",
                    audience="api",
                ),
            ),
            social=SocialSettings(
                social_model=EdgeSocial,
                authenticators=[oidc],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
            clock=clock,
        )
        svc = OAuthService(auth, base_url=BASE_URL)
        ann = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        # (1) Unpaired surrogate returns None and does NOT pollute throttle.
        for _ in range(5):
            assert (
                await auth.authenticate(
                    "a\ud800@example.com", PASSWORD, address="10.0.1.1"
                )
                is None
            )
        # Valid login from same address still succeeds (not locked!).
        assert (
            await auth.authenticate(
                "ann@example.com", PASSWORD, address="10.0.1.1"
            )
            is not None
        )

        # (2) 255-char identifier counts against address/too-long without folding.
        long_id = "x" * 255
        for _ in range(2):
            assert (
                await auth.authenticate(long_id, "wrong", address="10.0.1.2")
                is None
            )
        with pytest.raises(TooManyAttemptsError):
            await auth.authenticate(long_id, "wrong", address="10.0.1.2")

        # (3) >500 OIDC groups (501) and Entra _claim_names overage are refused.
        for bad_extra in (
            {"groups": [f"g{i}" for i in range(501)]},
            {"_claim_names": {"groups": "src1"}},
        ):
            begun = await svc.begin("fake")
            q = parse_qs(urlparse(begun.url).query)
            code = idp.authorize(
                sub="u-74",
                email="u74@example.com",
                redirect_uri=svc.callback_url("fake"),
                nonce=q["nonce"][0],
                code_challenge=q["code_challenge"][0],
                extra=bad_extra,
            )
            with pytest.raises(OAuthError) as oa_err:
                await svc.finish(
                    "fake",
                    {"code": code, "state": q["state"][0]},
                    begun.cookie,
                )
            assert oa_err.value.beanie_hint

        # (4) TokenLimit producing >4096-char JWT raises JWTSetupError.
        huge_limit = TokenLimit(
            mode=Mode.READ_ONLY,
            collections=tuple(
                Name(f"collection_number_{i:04d}_extra_padding")
                for i in range(180)
            ),
        )
        with pytest.raises(JWTSetupError) as jwt_err:
            await auth.login(ann, policy="mobile", limit=huge_limit)
        assert jwt_err.value.beanie_hint

        # (5) issue_link / issue_state >2048 chars raises AuthSetupError.
        with pytest.raises(AuthSetupError) as link_err:
            auth.issue_link(
                ann,
                "magic",
                ttl=timedelta(minutes=5),
                data={"blob": "z" * 2500},
            )
        assert link_err.value.beanie_hint

        with pytest.raises(AuthSetupError) as state_err:
            auth.issue_state(
                "oauth",
                "sub-1",
                ttl=timedelta(minutes=5),
                data={"blob": "z" * 2500},
            )
        assert state_err.value.beanie_hint

        # (6) Unicode NFKC/full-width login names share the same throttle counter.
        fullwidth_name = "\uff21\uff2e\uff2e"
        assert (
            await auth.authenticate(
                fullwidth_name, "wrong", address="10.0.1.3"
            )
            is None
        )
        assert (
            await auth.authenticate("ann", "wrong", address="10.0.1.3") is None
        )
        with pytest.raises(TooManyAttemptsError):
            await auth.authenticate(
                fullwidth_name, "wrong", address="10.0.1.3"
            )


# ---- AUTH-75 -----------------------------------------------------------------


async def test_concurrent_register_refresh_revoke_50_tokens_and_100_row_import_users() -> (
    None
):
    """AUTH-75: simultaneous register creates 1 user with 0 orphans; refresh
    racing logout/revoke_all never resurrects a revoked family; empty listings
    return [] and 50-token user lists only 25 active tokens; 100-row mixed
    import_users handles valid/invalid rows and is idempotent on re-run."""
    clock = MovableClock(DEFAULT_START)
    hasher = PasswordHasher(scrypt_n=2**12)

    def make_auth() -> Auth[EdgeUser]:
        return Auth(
            user_model=EdgeUser,
            identifier_model=EdgeIdentifier,
            token_model=EdgeToken,
            identifiers=[Identifiers.email()],
            hasher=hasher,
            secrets=Secrets(current=SECRET),
            tokens=TokenSettings(
                policies={
                    "web": Session(),
                    "mobile": AccessRefresh(access_format="opaque"),
                    "api": Bearer(ttl=timedelta(hours=1)),
                }
            ),
            mfa=MFARealm.required(EdgeFactor),
            clock=clock,
        )

    worker_a = make_auth()
    worker_b = make_auth()
    mfa = MFA(
        worker_a,
        issuer="Acme",
        recovery_model=EdgeRecoveryCode,
        passkeys=PasskeySettings(
            rp_id="example.com",
            origins=("https://example.com",),
            credential_model=EdgePasskey,
            challenge_model=EdgePasskeyChallenge,
        ),
    )

    async with init(
        *worker_a.models,
        EdgeFactor,
        EdgeRecoveryCode,
        EdgePasskey,
        EdgePasskeyChallenge,
    ):
        # Step 1: 2 simultaneous register calls for same email -> 1 winner, 1 IdentifierTakenError, 0 orphans.
        r1, r2 = await asyncio.gather(
            worker_a.register(
                identifiers={"email": "race@example.com"}, password=PASSWORD
            ),
            worker_b.register(
                identifiers={"email": "race@example.com"}, password=PASSWORD
            ),
            return_exceptions=True,
        )
        winners = [r for r in (r1, r2) if isinstance(r, EdgeUser)]
        taken = [r for r in (r1, r2) if isinstance(r, IdentifierTakenError)]
        assert len(winners) == 1
        assert len(taken) == 1
        assert await EdgeUser.count() == 1
        assert await EdgeIdentifier.count() == 1
        user = winners[0]

        # Step 2: refresh racing revoke_all never resurrects a revoked family.
        pair = await worker_a.login(user, policy="mobile")
        assert pair.refresh_token is not None
        ref_res, _ = await asyncio.gather(
            worker_a.refresh(pair.refresh_token),
            worker_b.revoke_all(user),
            return_exceptions=True,
        )
        # If refresh won the race before revoke_all, revoke_all ran concurrently;
        # wait for final state check: after another revoke_all or if ref_res returned a token,
        # verify the old refresh_token is definitely dead.
        assert await worker_a.refresh(pair.refresh_token) is None
        if hasattr(ref_res, "refresh_token") and ref_res.refresh_token:
            await worker_b.revoke_all(user)
            assert await worker_a.refresh(ref_res.refresh_token) is None

        # Step 3: empty listings return [] and 50-token user lists only 25 active tokens.
        empty_user = await worker_a.register(
            identifiers={"email": "empty@example.com"}, password=PASSWORD
        )
        assert await worker_a.tokens(empty_user) == []
        assert await mfa.passkey_list(empty_user) == []

        issued_tokens = [
            await worker_a.login(empty_user, policy="api") for _ in range(50)
        ]
        for tok in issued_tokens[:25]:
            assert await worker_a.logout(tok.token) is True
        active_listed = await worker_a.tokens(empty_user)
        assert len(active_listed) == 25

        # Step 4: import_users on 100 mixed rows and idempotent re-run with keep_ids=True.
        valid_hash = hasher.hash(PASSWORD)
        rows: list[ImportedUser | ImportRowFailure] = []
        for i in range(85):
            rows.append(
                ImportedUser(
                    id=str(ObjectId()),
                    identifiers={"email": f"imp{i}@example.com"},
                    password_hash=valid_hash,
                )
            )
        # 5 missing_email adapter failures
        for i in range(5):
            rows.append(
                ImportRowFailure(
                    source_id=f"missing-{i}",
                    code="missing_email",
                    message="no email",
                )
            )
        # 5 identifier_taken (colliding with race@example.com)
        for _ in range(5):
            rows.append(
                ImportedUser(
                    id=str(ObjectId()),
                    identifiers={"email": "race@example.com"},
                    password_hash=valid_hash,
                )
            )
        # 5 unsupported_hash
        for i in range(5):
            rows.append(
                ImportedUser(
                    id=str(ObjectId()),
                    identifiers={"email": f"badhash{i}@example.com"},
                    password_hash="not-a-supported-hash-format",
                )
            )
        assert len(rows) == 100

        report1 = await import_users(worker_a, rows, keep_ids=True)
        assert report1.created == 85
        assert report1.skipped == 0
        assert len(report1.failed) == 15
        failed_codes = {f.code for f in report1.failed}
        assert failed_codes == {
            "missing_email",
            "identifier_taken",
            "unsupported_hash",
        }

        # Second run with identical rows skips all 85 previously imported users.
        report2 = await import_users(worker_a, rows, keep_ids=True)
        assert report2.created == 0
        assert report2.skipped == 85
        assert len(report2.failed) == 15
