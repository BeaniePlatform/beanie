"""Red tests for #1354 A (Sensitive[str] password_hash & secret_hash) and
#1334 A (fail-closed can/acan on explicit None when an object rule exists)."""

import asyncio
import json
from dataclasses import dataclass
from typing import Annotated

import httpx2
import pytest
from fastapi import Depends, FastAPI
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request

from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import (
    ADMINISTRATOR,
    Auth,
    AuthResult,
    Backend,
    Bearer,
    BearerTransport,
    Identifier,
    MFARealm,
    PasswordHasher,
    RequestInfo,
    RightsSettings,
    Role,
    Token,
    TokenLimit,
    TokenSettings,
    TokenStrategy,
    User,
)
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, requires
from beanie.auth.starlette import acan as starlette_acan
from beanie.exceptions import (
    BeanieError,
    ReauthenticationRequiredError,
    UsageError,
)
from beanie.fields import Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature

PASSWORD = "a long enough test password"
NEW_PASSWORD = "a brand new test password"
EDITOR = Role(name="editor", rights={Right.READ, Right.EDIT})
VIEWER = Role(name="viewer", rights={Right.READ})


class MemberAccount(User):
    display_name: str = ""

    class Settings:
        name = "sensitive_member_accounts"


class MemberIdentifier(Identifier):
    class Settings:
        name = "sensitive_member_identifiers"


class MemberToken(Token):
    class Settings:
        name = "sensitive_member_tokens"


@dataclass
class DraftArticle:
    author_id: str


def _make_ruled_auth() -> Auth[MemberAccount]:
    return Auth(
        user_model=MemberAccount,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        tokens=TokenSettings(
            policies={"api": Bearer()},
            backends=[Backend(BearerTransport(), TokenStrategy())],
        ),
        rights=RightsSettings(
            roles=[EDITOR, VIEWER],
            rules={
                Right.EDIT: lambda person, article: (
                    article.author_id == str(person.id)
                )
            },
        ),
        mfa=MFARealm.disabled(),
    )


def _assert_none_object_error(error: UsageError) -> None:
    assert isinstance(error, BeanieError)
    message = str(error).lower()
    assert "none" in message
    assert "object" in message or "rule" in message
    hint = (error.beanie_hint or "").lower()
    assert hint
    assert "object" in hint or "omit" in hint


# ---------------------------------------------------------------------------
# #1354 A (U1-062): User.password_hash & Token.secret_hash are Sensitive[str]
# ---------------------------------------------------------------------------


async def test_user_and_token_hashes_are_sensitive_and_redacted_everywhere() -> (
    None
):
    auth = _make_ruled_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "alice@example.com"},
            password=PASSWORD,
            display_name="Alice",
        )
        assert isinstance(user.password_hash, Sensitive)
        raw_pw_hash = user.password_hash.reveal()
        assert isinstance(raw_pw_hash, str)
        assert len(raw_pw_hash) > 10

        # Reloaded from MongoDB: still Sensitive[str], raw DB stores plain str.
        reloaded = await MemberAccount.get(user.id)
        assert reloaded is not None
        assert isinstance(reloaded.password_hash, Sensitive)
        assert reloaded.password_hash.reveal() == raw_pw_hash

        raw_user_doc = await MemberAccount.get_pymongo_collection().find_one(
            {"_id": user.id}
        )
        assert raw_user_doc is not None
        assert type(raw_user_doc["password_hash"]) is str
        assert raw_user_doc["password_hash"] == raw_pw_hash

        # repr(), str(), model_dump(), and model_dump_json() must never leak password_hash.
        assert raw_pw_hash not in repr(reloaded)
        assert "Sensitive('[redacted]')" in repr(reloaded)
        assert str(reloaded.password_hash) == "[redacted]"
        assert raw_pw_hash not in str(reloaded)
        dumped_user_dict = reloaded.model_dump()
        assert isinstance(dumped_user_dict["password_hash"], Sensitive)
        assert raw_pw_hash not in repr(dumped_user_dict)
        dumped_user = reloaded.model_dump_json()
        assert raw_pw_hash not in dumped_user
        assert json.loads(dumped_user)["password_hash"] == "[redacted]"

        # Login creates a Token whose secret_hash is Sensitive[str].
        issued = await auth.login(reloaded, policy="api")
        token_row = await MemberToken.find_one(
            MemberToken.user_id == reloaded.id
        )
        assert token_row is not None
        assert isinstance(token_row.secret_hash, Sensitive)
        raw_secret_hash = token_row.secret_hash.reveal()
        assert isinstance(raw_secret_hash, str)
        assert len(raw_secret_hash) == 64

        raw_token_doc = await MemberToken.get_pymongo_collection().find_one(
            {"_id": token_row.id}
        )
        assert raw_token_doc is not None
        assert type(raw_token_doc["secret_hash"]) is str
        assert raw_token_doc["secret_hash"] == raw_secret_hash

        # repr(), str(), model_dump(), and model_dump_json() on Token must never leak secret_hash.
        assert raw_secret_hash not in repr(token_row)
        assert "Sensitive('[redacted]')" in repr(token_row)
        assert str(token_row.secret_hash) == "[redacted]"
        assert raw_secret_hash not in str(token_row)
        dumped_token_dict = token_row.model_dump()
        assert isinstance(dumped_token_dict["secret_hash"], Sensitive)
        assert raw_secret_hash not in repr(dumped_token_dict)
        dumped_token = token_row.model_dump_json()
        assert raw_secret_hash not in dumped_token
        assert json.loads(dumped_token)["secret_hash"] == "[redacted]"

        # repr() of Identified and AuthResult (identified.principal) must leak neither hash.
        identified = await auth.identify(
            RequestInfo(headers={"authorization": f"Bearer {issued.token}"})
        )
        assert identified.principal is not None
        assert raw_pw_hash not in repr(identified)
        assert raw_secret_hash not in repr(identified)
        assert raw_pw_hash not in repr(identified.principal)
        assert raw_secret_hash not in repr(identified.principal)


async def test_fastapi_response_model_user_never_leaks_password_hash() -> None:
    auth = _make_ruled_auth()
    async with init(*auth.models):
        user = await auth.register(
            identifiers={"email": "bob@example.com"},
            password=PASSWORD,
            display_name="Bob",
            roles=["editor"],
        )
        assert isinstance(user.password_hash, Sensitive)
        raw_pw_hash = user.password_hash.reveal()
        issued = await auth.login(user, policy="api")

        app = FastAPI()
        fa = FastAPIAuth(auth)

        @app.get("/me-raw", response_model=MemberAccount)
        async def me_raw(
            current: Annotated[MemberAccount, Depends(fa.current_user())],
        ) -> MemberAccount:
            return current

        @app.get("/require-edit", response_model=MemberAccount)
        async def require_edit(
            current: Annotated[MemberAccount, Depends(fa.require(Right.EDIT))],
        ) -> MemberAccount:
            return current

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = {"Authorization": f"Bearer {issued.token}"}
            response = await client.get("/me-raw", headers=headers)
            assert response.status_code == 200
            assert raw_pw_hash not in response.text
            assert response.json()["password_hash"] == "[redacted]"

            # FastAPIAuth.require(Right.EDIT) omits obj and succeeds with an object rule registered.
            req_resp = await client.get("/require-edit", headers=headers)
            assert req_resp.status_code == 200
            assert raw_pw_hash not in req_resp.text
            assert req_resp.json()["password_hash"] == "[redacted]"


async def test_passwordless_user_and_password_change_keep_sensitive_hash() -> (
    None
):
    auth = _make_ruled_auth()
    async with init(*auth.models):
        # Passwordless user has password_hash = None.
        social_only = await auth.register(
            identifiers={"email": "social@example.com"}, password=None
        )
        assert social_only.password_hash is None
        reloaded_social = await MemberAccount.get(social_only.id)
        assert reloaded_social is not None
        assert reloaded_social.password_hash is None

        # Password login + password change keep Sensitive[str].
        user = await auth.register(
            identifiers={"email": "carol@example.com"}, password=PASSWORD
        )
        assert isinstance(user.password_hash, Sensitive)
        old_hash = user.password_hash.reveal()

        authed = await auth.authenticate("carol@example.com", PASSWORD)
        assert authed is not None
        assert isinstance(authed.password_hash, Sensitive)

        await auth.set_password(authed, NEW_PASSWORD)
        updated = await MemberAccount.get(user.id)
        assert updated is not None
        assert isinstance(updated.password_hash, Sensitive)
        new_hash = updated.password_hash.reveal()
        assert new_hash != old_hash
        assert new_hash not in repr(updated)
        assert new_hash not in str(updated)
        assert new_hash not in updated.model_dump_json()

        assert (
            await auth.authenticate("carol@example.com", NEW_PASSWORD)
            is not None
        )
        assert await auth.authenticate("carol@example.com", PASSWORD) is None

        # confirm_presence verifies revealed password_hash cleanly.
        await auth.confirm_presence(updated, NEW_PASSWORD)
        with pytest.raises(ReauthenticationRequiredError):
            await auth.confirm_presence(updated, PASSWORD)


# ---------------------------------------------------------------------------
# #1334 A (U1-064, row 352 A): can(..., None) / acan(..., None) fail-closed
# ---------------------------------------------------------------------------


async def test_can_and_acan_raise_on_explicit_none_when_object_rule_exists() -> (
    None
):
    auth = _make_ruled_auth()
    editor = MemberAccount(roles=["editor"])
    editor.id = "editor-1"
    admin = MemberAccount(roles=[ADMINISTRATOR.name])
    admin.id = "admin-1"
    viewer = MemberAccount(roles=["viewer"])
    viewer.id = "viewer-1"

    # Real objects still evaluate the sync rule (True / False).
    assert auth.can(editor, Right.EDIT, DraftArticle("editor-1")) is True
    assert auth.can(editor, Right.EDIT, DraftArticle("other")) is False

    # Omitting obj keeps two-level role-only check.
    assert auth.can(editor, Right.EDIT) is True
    assert await auth.acan(editor, Right.EDIT) is True

    # Explicit None positional and keyword MUST raise UsageError with message and hint.
    with pytest.raises(UsageError) as sync_pos:
        auth.can(editor, Right.EDIT, None)
    _assert_none_object_error(sync_pos.value)

    with pytest.raises(UsageError) as sync_kw:
        auth.can(editor, Right.EDIT, obj=None)
    _assert_none_object_error(sync_kw.value)

    with pytest.raises(UsageError) as async_pos:
        await auth.acan(editor, Right.EDIT, None)
    _assert_none_object_error(async_pos.value)

    with pytest.raises(UsageError) as async_kw:
        await auth.acan(editor, Right.EDIT, obj=None)
    _assert_none_object_error(async_kw.value)

    # Also applies to AuthResult principals and administrators.
    with pytest.raises(UsageError) as principal_err:
        auth.can(AuthResult(user=editor), Right.EDIT, None)
    _assert_none_object_error(principal_err.value)

    with pytest.raises(UsageError) as admin_err:
        auth.can(admin, Right.EDIT, None)
    _assert_none_object_error(admin_err.value)

    with pytest.raises(UsageError) as admin_async_err:
        await auth.acan(admin, Right.EDIT, None)
    _assert_none_object_error(admin_async_err.value)

    # Rights without an object rule still allow explicit None.
    assert auth.can(editor, Right.READ, None) is True
    assert await auth.acan(editor, Right.READ, None) is True

    # Users without the right (or narrowed by TokenLimit) are refused before the object rule.
    assert auth.can(viewer, Right.EDIT, None) is False
    assert await auth.acan(viewer, Right.EDIT, None) is False
    limited = AuthResult(
        user=editor,
        limit=TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ}),
    )
    assert auth.can(limited, Right.EDIT, None) is False
    assert await auth.acan(limited, Right.EDIT, None) is False


async def test_acan_raises_on_explicit_none_for_async_object_rule() -> None:
    async def is_owner(person: MemberAccount, article: DraftArticle) -> bool:
        await asyncio.sleep(0)
        return article.author_id == str(person.id)

    auth = Auth(
        user_model=MemberAccount,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        hasher=PasswordHasher(scrypt_n=2**12),
        tokens=TokenSettings(
            policies={"api": Bearer()},
            backends=[Backend(BearerTransport(), TokenStrategy())],
        ),
        rights=RightsSettings(
            roles=[EDITOR],
            rules={Right.EDIT: is_owner},
        ),
        mfa=MFARealm.disabled(),
    )
    editor = MemberAccount(roles=["editor"])
    editor.id = "editor-2"

    assert await auth.acan(editor, Right.EDIT) is True
    assert (
        await auth.acan(editor, Right.EDIT, DraftArticle("editor-2")) is True
    )
    assert await auth.acan(editor, Right.EDIT, DraftArticle("other")) is False

    with pytest.raises(UsageError) as exc_info:
        await auth.acan(editor, Right.EDIT, None)
    _assert_none_object_error(exc_info.value)


async def test_starlette_acan_and_requires_with_object_rule() -> None:
    auth = _make_ruled_auth()
    async with init(*auth.models):
        editor = await auth.register(
            identifiers={"email": "starlette-editor@example.com"},
            password=PASSWORD,
            roles=["editor"],
        )
        issued = await auth.login(editor, policy="api")

        app = FastAPI()
        app.add_middleware(
            AuthenticationMiddleware,
            backend=StarletteBackend(auth),
        )

        @app.get("/role-only")
        async def role_only(request: Request) -> dict[str, bool]:
            return {"allowed": await starlette_acan(request, Right.EDIT)}

        @app.get("/requires-edit")
        @requires(Right.EDIT)
        async def requires_edit(request: Request) -> dict[str, bool]:
            return {"ok": True}

        @app.get("/explicit-none")
        async def explicit_none(request: Request) -> dict[str, str]:
            try:
                await starlette_acan(request, Right.EDIT, None)
            except UsageError as error:
                return {
                    "error": type(error).__name__,
                    "message": str(error),
                    "hint": error.beanie_hint or "",
                }
            return {"error": "none", "message": "", "hint": ""}

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = {"Authorization": f"Bearer {issued.token}"}
            r_role = await client.get("/role-only", headers=headers)
            assert r_role.status_code == 200
            assert r_role.json() == {"allowed": True}

            r_req = await client.get("/requires-edit", headers=headers)
            assert r_req.status_code == 200
            assert r_req.json() == {"ok": True}

            r_none = await client.get("/explicit-none", headers=headers)
            assert r_none.status_code == 200
            body = r_none.json()
            assert body["error"] == "UsageError"
            assert "none" in body["message"].lower()
            assert (
                "object" in body["message"].lower()
                or "rule" in body["message"].lower()
            )
            assert body["hint"]
            assert (
                "object" in body["hint"].lower()
                or "omit" in body["hint"].lower()
            )


async def test_acan_falls_back_to_sync_only_custom_authorizer() -> None:
    calls: list[tuple[object, object, object]] = []

    class SyncOnlyAuthorizer:
        def can(
            self, subject: object, right: object, obj: object = None
        ) -> bool:
            calls.append((subject, right, obj))
            return right is Right.READ or obj is not None

        def is_administrator(self, subject: object) -> bool:
            return False

    auth = Auth(
        user_model=MemberAccount,
        authorizer=SyncOnlyAuthorizer(),
        mfa=MFARealm.disabled(),
    )
    editor = MemberAccount(roles=["editor"])
    article = DraftArticle("editor-1")

    assert await auth.acan(editor, Right.READ) is True
    assert await auth.acan(editor, Right.EDIT) is False
    assert await auth.acan(editor, Right.EDIT, article) is True
    assert calls == [
        (editor, Right.READ, None),
        (editor, Right.EDIT, None),
        (editor, Right.EDIT, article),
    ]
