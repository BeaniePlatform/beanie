"""End-to-end public-API scenarios for identifier verification (AUTH-15) and
polymorphic User hierarchies (AUTH-26)."""

import asyncio
from datetime import UTC
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI

from beanie.auth import (
    Auth,
    Identifier,
    Identifiers,
    LinkPolicy,
    LinkSettings,
    MFARealm,
    PasswordHasher,
    ProviderIdentity,
    RequestInfo,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.exceptions import IdentityConflictError
from beanie.fastapi import add_beanie_error_handlers
from tests.support.auth_providers import DEFAULT_START, MovableClock
from tests.support.database import init

pytestmark = pytest.mark.scenario

PASSWORD = "a long enough password"
NEW_PASSWORD = "a brand new long enough password"
SECRET = "c secret of at least 32 bytes, ok!"


# ---- Models for AUTH-15 (email verification single-use & pre-hijack guard) ---


class VerifyUser(User):
    class Settings:
        name = "scenario_verify_users"


class VerifyIdentifier(Identifier):
    class Settings:
        name = "scenario_verify_identifiers"
        indexes = Identifier.Settings.indexes


class VerifyToken(Token):
    class Settings:
        name = "scenario_verify_tokens"
        indexes = Token.Settings.indexes


class VerifySocial(SocialAccount):
    class Settings:
        name = "scenario_verify_socials"
        indexes = SocialAccount.Settings.indexes


class StubEmailProvider:
    """Minimal public-protocol provider returning a verified email identity."""

    name = "stub-oidc"

    def __init__(self, identities: dict[str, ProviderIdentity]) -> None:
        self._identities = identities

    async def identify(self, proof: Any) -> ProviderIdentity | None:
        return self._identities.get(str(proof))


# ---- Models for AUTH-26 (3-level polymorphic User hierarchy) -----------------


class Account(User):
    class Settings:
        name = "scenario_poly_accounts"
        is_root = True


class StaffAccount(Account):
    department: str = ""


class AdminStaffAccount(StaffAccount):
    clearance: int = 0


class PolyIdentifier(Identifier):
    class Settings:
        name = "scenario_poly_identifiers"
        indexes = Identifier.Settings.indexes


class PolyToken(Token):
    class Settings:
        name = "scenario_poly_tokens"
        indexes = Token.Settings.indexes


# ---- AUTH-15 -----------------------------------------------------------------


async def test_verify_identifier_single_use_replay_blocks_prehijack_and_handles_deletes() -> (
    None
):
    """AUTH-15: unverified local email blocks OAuth auto-link; verify_identifier
    is single-use (replay and concurrent replay return None without overwriting
    verified_at); deleted identifier or deleted user returns None."""
    clock = MovableClock(DEFAULT_START)
    issued_links: list[str] = []

    def capture_verify(_user: VerifyUser, _row: Identifier, link: str) -> None:
        issued_links.append(link)

    provider = StubEmailProvider(
        {
            "ann-proof": ProviderIdentity(
                provider="stub-oidc",
                subject="sub-ann-1",
                email="ann@example.com",
                email_verified=True,
            ),
        }
    )

    def make_auth() -> Auth[VerifyUser]:
        return Auth(
            user_model=VerifyUser,
            identifier_model=VerifyIdentifier,
            token_model=VerifyToken,
            identifiers=[Identifiers.email()],
            hasher=PasswordHasher(scrypt_n=2**12),
            tokens=TokenSettings(policies={"web": Session()}),
            secrets=Secrets(current=SECRET),
            links=LinkSettings(on_verify_requested=capture_verify),
            social=SocialSettings(
                social_model=VerifySocial,
                authenticators=[provider],
                link_policy=LinkPolicy(create=True, link_by_email=True),
            ),
            mfa=MFARealm.disabled(),
            clock=clock,
        )

    auth = make_auth()
    auth_pod_b = make_auth()

    async with init(*auth.models):
        ann = await auth.register(
            identifiers={"email": "ann@example.com"},
            password=PASSWORD,
        )
        # Step 1: OAuth login_with verified email must NOT auto-link to an
        # unverified local account (prevents account pre-hijacking).
        with pytest.raises(
            IdentityConflictError,
            match=(
                "an account with this e-mail exists but its e-mail "
                "is not verified"
            ),
        ) as conflict:
            await auth.login_with("stub-oidc", "ann-proof", policy="web")
        assert "verify its e-mail before linking" in conflict.value.beanie_hint

        # Step 2: issue two distinct verification links for the same unverified
        # email and redeem the first link once.
        await auth.request_verification(ann, "email")
        clock.advance(seconds=1)
        await auth.request_verification(ann, "email")
        assert len(issued_links) == 2
        ann_link_first, ann_link_second = issued_links[-2], issued_links[-1]
        assert ann_link_first != ann_link_second

        t1 = clock()
        verified = await auth.verify_identifier(ann_link_first)
        assert verified is not None
        assert verified.user_id == ann.id
        assert verified.kind == "email"
        assert verified.value == "ann@example.com"
        assert verified.verified_at is not None
        assert verified.verified_at.replace(tzinfo=UTC) == t1

        stored = await VerifyIdentifier.find_one(
            {"user_id": ann.id, "kind": "email"}
        )
        assert stored is not None
        assert stored.verified_at is not None
        assert stored.verified_at.replace(tzinfo=UTC) == t1

        # Step 3: advance clock and replay the redeemed link (same pod AND
        # second pod) plus the second distinct link -> all must return None
        # and must NOT overwrite verified_at in MongoDB.
        clock.advance(minutes=5)
        assert await auth.verify_identifier(ann_link_first) is None
        assert await auth_pod_b.verify_identifier(ann_link_first) is None
        assert await auth_pod_b.verify_identifier(ann_link_second) is None

        stored_after_replay = await VerifyIdentifier.find_one(
            {"user_id": ann.id, "kind": "email"}
        )
        assert stored_after_replay is not None
        assert stored_after_replay.verified_at is not None
        assert stored_after_replay.verified_at.replace(tzinfo=UTC) == t1

        # Once verified, OAuth login_with verified email links to ann cleanly.
        linked = await auth.login_with("stub-oidc", "ann-proof", policy="web")
        assert linked is not None
        linked_identified = await auth.identify(
            RequestInfo(cookies={"beanie_session": linked.token})
        )
        assert linked_identified.principal is not None
        assert linked_identified.principal.user.id == ann.id

        # Concurrent replay across two Auth instances sharing MongoDB:
        # two simultaneous verify_identifier calls on one fresh unverified user
        # -> exactly 1 succeeds and 1 returns None (rules out in-memory sets).
        bob = await auth.register(
            identifiers={"email": "bob@example.com"},
            password=PASSWORD,
        )
        t_bob = clock()
        await auth.request_verification(bob, "email")
        bob_link = issued_links[-1]

        first_res, second_res = await asyncio.gather(
            auth.verify_identifier(bob_link),
            auth_pod_b.verify_identifier(bob_link),
        )
        winners = [r for r in (first_res, second_res) if r is not None]
        losers = [r for r in (first_res, second_res) if r is None]
        assert len(winners) == 1
        assert len(losers) == 1
        assert winners[0].user_id == bob.id
        assert winners[0].verified_at is not None
        assert winners[0].verified_at.replace(tzinfo=UTC) == t_bob

        # Step 4a: delete the email identifier before redeeming -> None.
        cara = await auth.register(
            identifiers={"email": "cara@example.com"},
            password=PASSWORD,
        )
        await auth.request_verification(cara, "email")
        cara_link = issued_links[-1]
        cara_ident = await VerifyIdentifier.find_one(
            {"user_id": cara.id, "kind": "email"}
        )
        assert cara_ident is not None
        await cara_ident.delete()
        assert await auth.verify_identifier(cara_link) is None

        # Step 4b: delete the user before redeeming -> None.
        dan = await auth.register(
            identifiers={"email": "dan@example.com"},
            password=PASSWORD,
        )
        await auth.request_verification(dan, "email")
        dan_link = issued_links[-1]
        await dan.delete()
        assert await auth.verify_identifier(dan_link) is None


# ---- AUTH-26 -----------------------------------------------------------------


async def test_polymorphic_user_hierarchy_preserves_concrete_leaf_across_auth_flows() -> (
    None
):
    """AUTH-26: 3-level polymorphic User hierarchy (Account -> StaffAccount ->
    AdminStaffAccount) loads the concrete leaf subclass across find_user,
    authenticate, login, identify, set_password, and FastAPI current_user()."""
    hasher = PasswordHasher(scrypt_n=2**12)
    auth = Auth(
        user_model=Account,
        identifier_model=PolyIdentifier,
        token_model=PolyToken,
        identifiers=[Identifiers.email()],
        hasher=hasher,
        tokens=TokenSettings(
            policies={"web": Session()},
            cookie_name="poly_session",
        ),
        mfa=MFARealm.disabled(),
    )
    fa = FastAPIAuth(auth)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router())

    @app.get("/whoami")
    async def whoami(
        user: Annotated[Account, Depends(fa.current_user())],
    ) -> dict[str, Any]:
        return {
            "type": type(user).__name__,
            "id": str(user.id),
            "department": getattr(user, "department", None),
            "clearance": getattr(user, "clearance", None),
        }

    async with init(*auth.models, StaffAccount, AdminStaffAccount):
        admin_leaf = AdminStaffAccount(
            password_hash=hasher.hash(PASSWORD),
            department="security",
            clearance=5,
        )
        await admin_leaf.insert()
        await PolyIdentifier(
            user_id=admin_leaf.id,
            kind="email",
            value="boss@example.com",
        ).insert()

        staff_mid = StaffAccount(
            password_hash=hasher.hash(PASSWORD),
            department="ops",
        )
        await staff_mid.insert()
        await PolyIdentifier(
            user_id=staff_mid.id,
            kind="email",
            value="ops@example.com",
        ).insert()

        # find_user returns concrete leaf and mid-level subclasses.
        found_admin = await auth.find_user("email", "boss@example.com")
        assert type(found_admin) is AdminStaffAccount
        assert found_admin.id == admin_leaf.id
        assert found_admin.department == "security"
        assert found_admin.clearance == 5

        found_staff = await auth.find_user("email", "ops@example.com")
        assert type(found_staff) is StaffAccount
        assert found_staff.id == staff_mid.id
        assert found_staff.department == "ops"

        # authenticate returns concrete AdminStaffAccount.
        authed = await auth.authenticate("boss@example.com", PASSWORD)
        assert type(authed) is AdminStaffAccount
        assert authed.department == "security"
        assert authed.clearance == 5

        # login + identify preserve concrete AdminStaffAccount.
        issued = await auth.login(authed, policy="web")
        assert issued.token

        identified = await auth.identify(
            RequestInfo(cookies={"poly_session": issued.token})
        )
        assert identified.principal is not None
        assert type(identified.principal.user) is AdminStaffAccount
        assert identified.principal.user.department == "security"
        assert identified.principal.user.clearance == 5

        # FastAPI current_user() dependency yields concrete AdminStaffAccount.
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://example.test",
            cookies={"poly_session": issued.token},
        ) as client:
            resp = await client.get("/whoami")
            assert resp.status_code == 200
            assert resp.json() == {
                "type": "AdminStaffAccount",
                "id": str(admin_leaf.id),
                "department": "security",
                "clearance": 5,
            }

        # set_password keeps subclass type, fields, and _class_id intact.
        await auth.set_password(authed, NEW_PASSWORD)
        reauthed = await auth.authenticate("boss@example.com", NEW_PASSWORD)
        assert type(reauthed) is AdminStaffAccount
        assert reauthed.department == "security"
        assert reauthed.clearance == 5

        raw_doc = await Account.get_pymongo_collection().find_one(
            {"_id": admin_leaf.id}
        )
        assert raw_doc is not None
        assert raw_doc["_class_id"] == "Account.StaffAccount.AdminStaffAccount"
        assert raw_doc["department"] == "security"
        assert raw_doc["clearance"] == 5
