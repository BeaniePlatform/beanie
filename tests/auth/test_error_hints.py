"""Auth errors raised at runtime carry actionable sentence hints and Starlette CSRF error is exported."""

from __future__ import annotations

import asyncio
import builtins
import importlib.util
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.authentication import AuthenticationError
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

import beanie.exceptions as exceptions
from beanie._modes import Mode
from beanie._rights import Right
from beanie.actions import Insert, after_event
from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Credential,
    Identifier,
    Identifiers,
    ImportedUser,
    JWTConfig,
    MFARealm,
    Role,
    Secrets,
    Session,
    SocialAccount,
    SocialSettings,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._importing import _import_one
from beanie.auth._jwt import decode as decode_jwt
from beanie.auth._passwords import PasswordHasher
from beanie.auth._permissions import RoleBased
from beanie.auth._result import Identified, IdentifyReason
from beanie.auth._right_names import RightRegistry
from beanie.auth._token_limit import TokenLimit
from beanie.auth._web import refusal_of
from beanie.auth.external import _parse_keys
from beanie.auth.oauth import GitHub, OAuthService
from beanie.auth.oauth._logout import read_claims as read_logout_claims
from beanie.auth.starlette import StarletteBackend, on_error
from beanie.exceptions import (
    AuthError,
    AuthServiceUnavailableError,
    AuthSetupError,
    CSRFError,
    IdentifierTakenError,
    JWKSUnavailableError,
    LogoutTokenError,
    MissingDependencyError,
    RoleDefinitionError,
    TokenError,
    TooManyAttemptsError,
    UnknownProviderError,
    WeakPasswordError,
)
from tests.support.database import init

pytestmark = pytest.mark.unit

SECRET = "k" * 40
PASSWORD = "correct horse battery staple"


class HintUser(User):
    class Settings:
        name = "error_hints_users"


class HintIdentifier(Identifier):
    class Settings:
        name = "error_hints_identifiers"
        indexes = Identifier.Settings.indexes


class HintToken(Token):
    class Settings:
        name = "error_hints_tokens"
        indexes = Token.Settings.indexes


class HintSocial(SocialAccount):
    class Settings:
        name = "error_hints_social"
        indexes = SocialAccount.Settings.indexes


class DocRight(StrEnum):
    EDIT = "doc:edit"


def _assert_hint(error: Any, *expected: str) -> str:
    assert expected, "_assert_hint requires at least one expected keyword"
    hint = error.beanie_hint
    assert isinstance(hint, str), (
        f"expected actionable beanie_hint on {type(error).__name__}({error!r}), "
        f"got {hint!r}"
    )
    assert hint[:1].isupper(), f"hint must start with capital letter: {hint!r}"
    assert hint.rstrip().endswith((".", "?", "!")), (
        f"hint must end with sentence punctuation: {hint!r}"
    )
    lowered = hint.lower()
    for term in expected:
        assert term.lower() in lowered, (
            f"expected {term!r} in beanie_hint={hint!r} "
            f"for {type(error).__name__}({error!r})"
        )
    return hint


def test_password_hasher_errors_carry_actionable_hints() -> None:
    with pytest.raises(AuthSetupError, match="scrypt") as scrypt_err:
        PasswordHasher(scrypt_n=3)
    _assert_hint(scrypt_err.value, "scrypt")

    hasher = PasswordHasher(min_length=8, max_length=12)
    with pytest.raises(WeakPasswordError, match="blank") as blank_err:
        hasher.check_policy("   ")
    _assert_hint(blank_err.value, "password")

    with pytest.raises(WeakPasswordError, match="at least 8") as short_err:
        hasher.check_policy("short")
    _assert_hint(short_err.value, "8")

    with pytest.raises(WeakPasswordError, match="at most 12") as long_err:
        hasher.check_policy("x" * 13)
    _assert_hint(long_err.value, "12")


def test_token_limit_notebook_refusal_validator_error_carries_hint() -> None:
    with pytest.raises(ValidationError) as err:
        TokenLimit(mode=Mode.FULL, rights=frozenset({Right.NOTEBOOK}))
    cause = err.value.errors()[0]["ctx"]["error"]
    assert isinstance(cause, AuthSetupError)
    _assert_hint(cause, "Right.READ")


def test_web_refusal_of_errors_carry_actionable_hints() -> None:
    cred = Credential(value="tok", transport="bearer")

    throttled = refusal_of(
        Identified(
            principal=None,
            reason=IdentifyReason.THROTTLED,
            credential=cred,
            retry_after=5.0,
        ),
        (),
    )
    assert isinstance(throttled, TooManyAttemptsError)
    _assert_hint(throttled, "wait")

    unavailable = refusal_of(
        Identified(
            principal=None,
            reason=IdentifyReason.UNAVAILABLE,
            credential=cred,
            retry_after=10.0,
        ),
        (),
    )
    assert isinstance(unavailable, AuthServiceUnavailableError)
    _assert_hint(unavailable, "try again")


def test_async_rule_called_synchronously_carries_actionable_hint() -> None:
    async def async_rule(_user: Any, _obj: Any) -> bool:
        await asyncio.sleep(0)
        return True

    role = Role(name="editor", rights=frozenset({DocRight.EDIT}))
    registry = RightRegistry([DocRight])
    authorizer = RoleBased(
        roles={"editor": role},
        rules={DocRight.EDIT: async_rule},
        registry=registry,
    )
    user = HintUser.model_construct(roles=["editor"], is_active=True)
    with pytest.raises(RoleDefinitionError, match="async") as err:
        authorizer.can(user, DocRight.EDIT, object())
    _assert_hint(err.value, "acan")


@pytest.mark.parametrize(
    "token, match, hint_term",
    [
        ("a" * 9000, "too long", "token"),
        ("only.two", "three parts", "token"),
        ("e25vdC1qc29u.e30.sig", "not valid", "token"),
        ("WzFd.e30.sig", "not an object", "token"),
    ],
    ids=["too-long", "wrong-parts", "invalid-base64", "non-object-header"],
)
def test_jwt_decode_errors_carry_actionable_hints(
    token: str, match: str, hint_term: str
) -> None:
    config = JWTConfig(
        secret=SECRET,
        issuer="https://api.example.test",
        audience="api",
    )
    with pytest.raises(TokenError, match=match) as err:
        decode_jwt(config, token, datetime.now(UTC))
    _assert_hint(err.value, hint_term)


def test_jwks_parse_errors_carry_actionable_hints() -> None:
    with pytest.raises(JWKSUnavailableError, match="JWKS document") as bad_doc:
        _parse_keys("not-a-jwks")
    _assert_hint(bad_doc.value, "JWKS")

    with pytest.raises(
        JWKSUnavailableError, match="no usable signing key"
    ) as empty:
        _parse_keys({"keys": []})
    _assert_hint(empty.value, "JWKS")


@pytest.mark.parametrize(
    "claims, match, hint_term",
    [
        (
            {
                "nonce": "n1",
                "events": {
                    "http://schemas.openid.net/event/backchannel-logout": {}
                },
                "jti": "j1",
                "sub": "u1",
                "exp": 9999999999,
            },
            "nonce",
            "nonce",
        ),
        (
            {"jti": "j1", "sub": "u1", "exp": 9999999999},
            "backchannel-logout",
            "events",
        ),
        (
            {
                "events": {
                    "http://schemas.openid.net/event/backchannel-logout": {}
                },
                "sub": "u1",
                "exp": 9999999999,
            },
            "jti",
            "jti",
        ),
        (
            {
                "events": {
                    "http://schemas.openid.net/event/backchannel-logout": {}
                },
                "jti": "j1",
                "exp": 9999999999,
            },
            "sub or sid",
            "sub",
        ),
        (
            {
                "events": {
                    "http://schemas.openid.net/event/backchannel-logout": {}
                },
                "jti": "j1",
                "sub": "u1",
            },
            "exp",
            "exp",
        ),
        (
            {
                "events": {
                    "http://schemas.openid.net/event/backchannel-logout": {}
                },
                "jti": "j1",
                "sub": 123,
                "exp": 9999999999,
            },
            "sub",
            "claim",
        ),
    ],
    ids=[
        "has-nonce",
        "missing-events",
        "missing-jti",
        "missing-sub-and-sid",
        "missing-exp",
        "invalid-sub-type",
    ],
)
def test_logout_token_errors_carry_actionable_hints(
    claims: dict[str, Any], match: str, hint_term: str
) -> None:
    with pytest.raises(LogoutTokenError, match=match) as err:
        read_logout_claims(claims)
    _assert_hint(err.value, hint_term)


async def test_oauth_service_provider_and_logout_errors_carry_hints() -> None:
    async with init(HintUser, HintIdentifier, HintToken, HintSocial):
        github = GitHub(client_id="cid", client_secret="csec")
        auth = Auth(
            user_model=HintUser,
            identifier_model=HintIdentifier,
            token_model=HintToken,
            secrets=Secrets(current=SECRET),
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(policies={"web": Session()}),
            social=SocialSettings(
                social_model=HintSocial, authenticators=[github]
            ),
            mfa=MFARealm.disabled(),
        )
        service = OAuthService(
            auth,
            base_url="https://app.example.test",
        )
        with pytest.raises(UnknownProviderError, match="missing") as unknown:
            service.provider("missing")
        _assert_hint(unknown.value, "provider")

        with pytest.raises(
            UnknownProviderError, match="back-channel logout"
        ) as no_logout:
            await service.backchannel_logout("github", "some.jwt.token")
        _assert_hint(no_logout.value, "OIDC")


async def test_core_auth_policy_identifier_and_duplicate_errors_carry_hints() -> (
    None
):
    async with init(HintUser, HintIdentifier, HintToken):
        auth = Auth(
            user_model=HintUser,
            identifier_model=HintIdentifier,
            token_model=HintToken,
            secrets=Secrets(current=SECRET),
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(policies={"web": Session()}),
            mfa=MFARealm.disabled(),
        )
        user = await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )

        with pytest.raises(
            IdentifierTakenError, match="already in use"
        ) as taken:
            await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
        _assert_hint(taken.value, "email")

        with pytest.raises(AuthSetupError, match="no policy") as bad_policy:
            await auth.login(user, policy="nonexistent")
        _assert_hint(bad_policy.value, "policies")

        with pytest.raises(
            AuthSetupError, match="does not know the kind"
        ) as bad_kind:
            await auth.request_verification(user, kind="phone")
        _assert_hint(bad_kind.value, "identifiers")


async def test_starlette_csrf_rejection_error_is_exported_by_beanie_exceptions() -> (
    None
):
    async with init(HintUser, HintIdentifier, HintToken):
        auth = Auth(
            user_model=HintUser,
            identifier_model=HintIdentifier,
            token_model=HintToken,
            secrets=Secrets(current=SECRET),
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(
                policies={"web": Session()},
                backends=[Backend(BasicTransport(), BasicStrategy())],
            ),
            mfa=MFARealm.disabled(),
        )
        await auth.register(
            identifiers={"email": "ann@example.com"}, password=PASSWORD
        )
        rejected: list[Exception] = []

        def record_error(conn: HTTPConnection, error: Exception) -> Response:
            rejected.append(error)
            return on_error(conn, error)

        def post_endpoint(_request: Request) -> Response:
            return PlainTextResponse("ok")

        app = Starlette(
            routes=[Route("/posts", post_endpoint, methods=["POST"])],
            middleware=[
                Middleware(
                    AuthenticationMiddleware,
                    backend=StarletteBackend(auth),
                    on_error=record_error,
                )
            ],
        )
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="https://test",
            auth=httpx2.BasicAuth("ann@example.com", PASSWORD),
        ) as client:
            response = await client.post(
                "/posts", headers={"Origin": "https://unlisted.example.test"}
            )

        assert response.status_code == 403
        [error] = rejected
        error_type = type(error)
        assert not error_type.__name__.startswith("_")
        assert error_type.__name__ in exceptions.__all__
        assert getattr(exceptions, error_type.__name__) is error_type
        assert isinstance(error, CSRFError)
        assert isinstance(error, AuthenticationError)
        _assert_hint(error, "origin")


class UnsavedHintUser(User):
    class Settings:
        name = "error_hints_unsaved_users"

    @after_event(Insert)
    def _clear_id(self) -> None:
        self.id = None


async def test_unsaved_user_in_register_and_import_carries_hint() -> None:
    async with init(UnsavedHintUser, HintIdentifier, HintToken):
        auth = Auth(
            user_model=UnsavedHintUser,
            identifier_model=HintIdentifier,
            token_model=HintToken,
            secrets=Secrets(current=SECRET),
            identifiers=[Identifiers.email()],
            tokens=TokenSettings(policies={"web": Session()}),
            mfa=MFARealm.disabled(),
        )
        with pytest.raises(AuthError, match="the user was not saved") as reg:
            await auth.register(
                identifiers={"email": "ann@example.com"}, password=PASSWORD
            )
        _assert_hint(reg.value, "init_beanie")

        with pytest.raises(AuthError, match="the user was not saved") as imp:
            await _import_one(
                auth,
                ImportedUser(identifiers={"email": "bob@example.com"}),
                keep_ids=False,
            )
        _assert_hint(imp.value, "init_beanie")


def test_starlette_exception_module_reports_missing_extra() -> None:
    module_path = Path(exceptions.__file__).resolve().parent / "_starlette.py"
    real_import = builtins.__import__

    def _blocking_import(
        name: str,
        globals_: Any = None,
        locals_: Any = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        if name == "starlette" or name.startswith("starlette."):
            raise ModuleNotFoundError(
                "No module named 'starlette'", name="starlette"
            )
        return real_import(name, globals_, locals_, fromlist, level)

    spec = importlib.util.spec_from_file_location(
        "_beanie_test_starlette_exc", module_path
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__builtins__"] = {
        **vars(builtins),
        "__import__": _blocking_import,
    }
    with pytest.raises(MissingDependencyError, match="auth-starlette") as err:
        spec.loader.exec_module(module)
    _assert_hint(err.value, "auth-starlette")
