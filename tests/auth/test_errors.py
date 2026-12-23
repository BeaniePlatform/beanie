"""Auth error hierarchy, safe public refusal descriptions, FastAPI/Starlette parity, and AST raise guard."""

import ast
import base64
import hashlib
import hmac
import struct
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import httpx2
import pytest
from fastapi import Depends, FastAPI
from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import beanie.exceptions as errors
from beanie._rights import Right
from beanie.auth import (
    Auth,
    Backend,
    BasicStrategy,
    BasicTransport,
    Hooks,
    Identifier,
    IdentifierKind,
    Identifiers,
    MFARealm,
    RightsSettings,
    Role,
    Secrets,
    Token,
    TokenSettings,
    User,
)
from beanie.auth._mfa import MFA, Factor, RecoveryCode
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.starlette import StarletteBackend, on_error, requires
from beanie.fastapi import add_beanie_error_handlers
from beanie.web._describe import describe_refusal
from tests.support.database import init
from tests.support.process import IMPORT_BLOCKER, REPOSITORY

pytestmark = pytest.mark.contract

PASSWORD = "a long enough password"
BEANIE_ROOT = REPOSITORY / "beanie"
PLAIN_BUILTINS = {"ValueError", "TypeError", "RuntimeError"}


class Member(User):
    class Settings:
        name = "errors_members"


class MemberIdentifier(Identifier):
    class Settings:
        name = "errors_identifiers"
        indexes = Identifier.Settings.indexes


class MemberToken(Token):
    class Settings:
        name = "errors_tokens"
        indexes = Token.Settings.indexes


REFUSAL_BRANCH = [
    ("TooManyAttemptsError", (2.5,), 429),
    (
        "ReauthenticationRequiredError",
        ("core detail: step-up of person 7",),
        403,
    ),
    ("CSRFError", ("no token",), 403),
    ("IdentityConflictError", ("linked elsewhere",), 409),
    ("IdentifierTakenError", ("core detail: row 12 holds it",), 409),
    ("LastSignInMethodError", ("the only way in",), 409),
    ("MFAStateError", ("already enrolled",), 409),
    ("WrongCodeError", ("core detail: step 5 of the secret",), 403),
    ("TokenReusedError", ("core detail: family 31 replayed",), 401),
    ("SecondFactorRequiredError", ("pending-value",), 403),
]

PUBLIC_REFUSALS = [
    (
        "UnknownPolicyError",
        ("core detail 1",),
        400,
        "unknown policy",
        "unknown_policy",
    ),
    (
        "NoSecondStepError",
        ("core detail 2",),
        404,
        "no second step here",
        "no_second_step",
    ),
    (
        "AccountNotLinkedError",
        ("core detail 3",),
        404,
        "this account is not linked",
        "account_not_linked",
    ),
    (
        "UnknownProviderError",
        ("core detail 4",),
        404,
        "unknown provider",
        "unknown_provider",
    ),
    ("NotAllowedError", (), 403, "not allowed", "not_allowed"),
    (
        "UnauthenticatedError",
        ("Bearer",),
        401,
        "Not authenticated",
        "unauthenticated",
    ),
    (
        "BadCredentialsError",
        ("Bearer",),
        401,
        "wrong identifier or password",
        "bad_credentials",
    ),
    (
        "BadSecondStepError",
        ("Bearer",),
        401,
        "wrong code or the pending login is over",
        "bad_second_step",
    ),
]


def make_auth(**extra: Any) -> Auth[Member]:
    extra.setdefault("mfa", MFARealm.disabled())
    return Auth(
        user_model=Member,
        identifier_model=MemberIdentifier,
        token_model=MemberToken,
        identifiers=[Identifiers.email(), Identifiers.username()],
        rights=RightsSettings(
            roles=[
                Role(name="viewer", rights={Right.READ}),
                Role(name="editor", rights={Right.READ, Right.EDIT}),
            ]
        ),
        **extra,
    )


def fastapi_app(auth: Auth[Member]) -> FastAPI:
    fa = FastAPIAuth(auth)
    current_user = fa.current_user()
    can_edit = fa.require(Right.EDIT)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(register=True), prefix="/auth")

    @app.get("/me-dep")
    async def me_dep(
        user: Annotated[Member, Depends(current_user)],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    @app.post("/posts")
    async def make_post(
        user: Annotated[Member, Depends(can_edit)],
    ) -> dict[str, bool]:
        return {"ok": True}

    return app


def starlette_app(auth: Auth[Member], **guard: Any) -> Starlette:
    @requires(Right.EDIT, **guard)
    def update(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[Route("/update", update, methods=["GET", "POST"])],
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=StarletteBackend(auth),
                on_error=on_error,
            )
        ],
    )
    add_beanie_error_handlers(app)
    return app


def client_for(app: FastAPI | Starlette) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://test"
    )


def assert_refusal(
    response: httpx2.Response,
    status: int,
    code: str,
    message: str | None = None,
) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"detail"}
    assert set(body["detail"]) == {"message", "hint", "code"}
    assert body["detail"]["code"] == code
    if message is not None:
        assert body["detail"]["message"] == message
    assert body["detail"]["hint"]


# -- error tree structure and refusal descriptions ---------------------------


@pytest.mark.parametrize(
    "cls",
    [
        errors.WeakPasswordError,
        errors.IdentifierError,
        errors.IdentifierTakenError,
        errors.UnsupportedHashError,
        errors.IdentityConflictError,
        errors.TokenError,
        errors.TokenReusedError,
        errors.TooManyAttemptsError,
        errors.AuthSetupError,
        errors.JWTSetupError,
        errors.RoleDefinitionError,
    ],
)
def test_auth_errors_inherit_auth_error_and_beanie_error(
    cls: type[Exception],
) -> None:
    assert cls.__name__.endswith("Error")
    assert issubclass(cls, errors.AuthError)
    assert issubclass(cls, errors.BeanieError)


def test_setup_errors_and_unavailable_errors_have_proper_bases() -> None:
    for cls in (
        errors.AuthSetupError,
        errors.JWTSetupError,
        errors.RoleDefinitionError,
        errors.OAuthSetupError,
        errors.UnsupportedHashError,
    ):
        assert issubclass(cls, errors.UsageError)
        assert not issubclass(cls, errors.AuthRefusedError)
    for cls in (
        errors.AuthSetupError,
        errors.JWTSetupError,
        errors.RoleDefinitionError,
    ):
        assert issubclass(cls, ValueError)
        assert issubclass(cls, TypeError)
    assert issubclass(errors.JWTSetupError, errors.AuthSetupError)
    assert issubclass(errors.RoleDefinitionError, errors.AuthSetupError)
    assert issubclass(errors.OAuthSetupError, errors.AuthSetupError)
    assert issubclass(errors.FastAPISetupError, errors.UsageError)
    assert issubclass(errors.FastAPISetupError, ValueError)

    for cls in (errors.JWKSUnavailableError, errors.ImportInterruptedError):
        assert issubclass(cls, errors.AuthServiceUnavailableError)
        assert issubclass(cls, errors.ExternalError)
        assert not issubclass(cls, errors.AuthRefusedError)
    assert issubclass(errors.AuthServiceUnavailableError, errors.AuthError)
    assert not issubclass(
        errors.AuthServiceUnavailableError, errors.UsageError
    )


@pytest.mark.parametrize("name, args, status", REFUSAL_BRANCH)
def test_refusals_inherit_auth_refused_and_hide_core_text(
    name: str, args: tuple[Any, ...], status: int
) -> None:
    error = getattr(errors, name)(*args)
    assert isinstance(error, errors.AuthRefusedError)
    assert isinstance(error, errors.AuthError)
    assert not isinstance(error, errors.AuthSetupError)
    assert not isinstance(error, errors.UsageError)
    assert error.status == status
    if name != "CSRFError":
        body = describe_refusal(error)
        assert body["code"] == error.beanie_code
        assert body["message"]
        for core_text in args:
            assert str(core_text) not in str(body)
        assert "Retry-After" not in error.response_headers() or status == 429


@pytest.mark.parametrize("name, args, status, text, code", PUBLIC_REFUSALS)
def test_public_refusals_carry_status_text_hint_and_code(
    name: str, args: tuple[Any, ...], status: int, text: str, code: str
) -> None:
    error = getattr(errors, name)(*args)
    assert isinstance(error, errors.AuthRefusedError)
    assert not isinstance(error, errors.UsageError)
    assert error.status == status
    assert describe_refusal(error) == {
        "message": text,
        "hint": error.public_hint,
        "code": code,
    }
    assert error.public_hint
    assert error.beanie_hint
    for core_text in args:
        if core_text != "Bearer":
            assert core_text not in str(describe_refusal(error))


def test_refusal_headers_statuses_oauth_and_policy_messages() -> None:
    assert errors.BadCredentialsError("Bearer").response_headers() == {
        "WWW-Authenticate": "Bearer"
    }
    assert errors.UnauthenticatedError(None).response_headers() == {}
    assert errors.NotAllowedError().response_headers() == {}
    assert errors.NotAllowedError().status == 403
    assert errors.NotAllowedError(404).status == 404
    assert errors.AuthRefusedError("x", status=418).status == 418
    assert errors.AuthRefusedError("x").status == 400
    assert errors.AuthRefusedError.status == 400

    for code, status in (
        ("cancelled", 400),
        ("session_expired", 400),
        ("provider_error", 502),
        ("access_denied", 403),
    ):
        oauth_err = errors.OAuthError(code, "why")
        assert isinstance(oauth_err, errors.AuthRefusedError)
        assert not isinstance(oauth_err, errors.UsageError)
        assert oauth_err.status == status

    lock = errors.TooManyAttemptsError(2.1)
    assert lock.status == 429
    assert lock.response_headers() == {"Retry-After": "3"}
    assert describe_refusal(lock) == {
        "message": "too many attempts, try again in 3 seconds",
        "hint": "Wait 3 seconds, then try again.",
        "code": "too_many_attempts",
    }

    csrf_err = errors.CSRFError(
        "the CSRF token is missing or wrong", hint="Send the token."
    )
    assert csrf_err.status == 403
    assert describe_refusal(csrf_err) == {
        "message": "the CSRF token is missing or wrong",
        "hint": "Send the token.",
        "code": "csrf",
    }

    last = errors.LastSignInMethodError("secret core words")
    assert (last.status, describe_refusal(last)["message"]) == (
        409,
        "this is the only way to sign in",
    )

    for name in (
        "WeakPasswordError",
        "IdentifierError",
        "TokenError",
        "LogoutTokenError",
        "RecoveryCodesConflictError",
        "UnknownProviderError",
    ):
        cls = getattr(errors, name)
        assert issubclass(cls, errors.AuthRefusedError)
        assert not issubclass(cls, errors.UsageError)
        assert not issubclass(cls, errors.NotFoundError)
        assert not issubclass(cls, errors.StateError)

    for name in ("WeakPasswordError", "IdentifierError"):
        policy_err = getattr(errors, name)("it must have twelve characters")
        assert policy_err.status == 422
        assert (
            describe_refusal(policy_err)["message"]
            == "it must have twelve characters"
        )

    unavail = errors.ImportInterruptedError(
        "core words", report=1, source_id=2
    )
    assert unavail.status == 503
    assert unavail.public_text == "the service is not available"
    assert unavail.response_headers() == {}
    assert errors.AuthServiceUnavailableError(
        "x", retry_after=0
    ).response_headers() == {"Retry-After": "1"}


async def test_auth_setup_error_is_caught_by_value_error_and_mfa_errors_are_refusals() -> (
    None
):
    async with init(
        Member, MemberIdentifier, MemberToken, Factor, RecoveryCode
    ):
        auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email()],
            secrets=Secrets(current=b"a" * 32),
            mfa=MFARealm.required(),
        )
        with pytest.raises(ValueError, match="does not know the kind"):
            await auth.find_user("nope", "x")
        with pytest.raises(errors.AuthSetupError):
            await auth.find_user("nope", "x")

        user = await auth.register(
            identifiers={"email": "tree@example.com"}, password=PASSWORD
        )
        mfa: MFA[Member] = MFA(auth, issuer="Fixture")
        with pytest.raises(errors.ReauthenticationRequiredError):
            await mfa.begin_totp(user, password="not the password")

        enrollment = await mfa.begin_totp(user, password=PASSWORD)
        padded = enrollment.secret + "=" * (-len(enrollment.secret) % 8)
        raw = base64.b32decode(padded, casefold=True)
        step = int(datetime.now(UTC).timestamp()) // 30
        digest = hmac.new(raw, struct.pack(">Q", step), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        code = f"{(struct.unpack('>I', digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"
        await mfa.confirm_totp(user, code)

        with pytest.raises(errors.WrongCodeError) as raised:
            await mfa.disable(user, "000000")
        assert not isinstance(raised.value, errors.AuthSetupError)
        assert raised.value.beanie_hint

        with pytest.raises(errors.WrongCodeError):
            await mfa.new_recovery_codes(user, "000000")

        with pytest.raises(errors.MFAStateError) as state_err:
            await mfa.begin_totp(user, password=PASSWORD)
        assert not isinstance(state_err.value, errors.AuthSetupError)


# -- FastAPI and Starlette web error handling parity -------------------------


async def test_fastapi_and_starlette_class_based_refusal_responses() -> None:
    async with init(Member, MemberIdentifier, MemberToken):
        auth = make_auth()
        await auth.register(
            identifiers={"email": "ann@example.com", "username": "ann"},
            password=PASSWORD,
            roles=["editor"],
        )
        await auth.register(
            identifiers={"email": "bob@example.com", "username": "bob"},
            password=PASSWORD,
            roles=["viewer"],
        )

        async with client_for(fastapi_app(auth)) as client:
            # 400 unknown policy
            resp = await client.post(
                "/auth/login",
                params={"policy": "nope"},
                json={"identifier": "ann", "password": PASSWORD},
            )
            assert_refusal(resp, 400, "unknown_policy", "unknown policy")

            # 401 bad credentials identical for wrong password and unknown user
            wrong = await client.post(
                "/auth/login", json={"identifier": "ann", "password": "wrong"}
            )
            nobody = await client.post(
                "/auth/login",
                json={"identifier": "nobody", "password": "wrong"},
            )
            assert_refusal(
                wrong, 401, "bad_credentials", "wrong identifier or password"
            )
            assert wrong.json() == nobody.json()
            assert (
                wrong.headers["www-authenticate"]
                == nobody.headers["www-authenticate"]
            )
            assert "set-cookie" not in wrong.headers

            # 404 no second step
            no_mfa = await client.post(
                "/auth/login/mfa", json={"pending": "x", "code": "123456"}
            )
            assert_refusal(
                no_mfa, 404, "no_second_step", "no second step here"
            )

            # 401 unauthenticated
            me = await client.get("/auth/me")
            dep = await client.get("/me-dep")
            for response in (me, dep):
                assert_refusal(
                    response, 401, "unauthenticated", "Not authenticated"
                )
                assert response.headers["www-authenticate"]

            # 422 policy refusal at registration
            for body, code in (
                (
                    {
                        "identifiers": {"email": "new@example.com"},
                        "password": "short",
                    },
                    "weak_password",
                ),
                (
                    {
                        "identifiers": {"email": "not an address"},
                        "password": PASSWORD,
                    },
                    "identifier",
                ),
            ):
                reg = await client.post("/auth/register", json=body)
                assert_refusal(reg, 422, code)
                assert len(reg.json()["detail"]["message"]) > 10

            # 403 not_allowed for bob, 403 csrf for ann without header
            await client.post(
                "/auth/login", json={"identifier": "bob", "password": PASSWORD}
            )
            csrf = client.cookies.get("beanie_csrf") or ""
            denied = await client.post(
                "/posts", headers={"x-csrf-token": csrf}
            )
            assert_refusal(denied, 403, "not_allowed", "not allowed")

            await client.post(
                "/auth/login", json={"identifier": "ann", "password": PASSWORD}
            )
            no_csrf = await client.post("/posts")
            assert_refusal(no_csrf, 403, "csrf")

            # 429 too_many_attempts
            bad_login = {"identifier": "ann", "password": "wrong wrong"}
            throttled = await client.post("/auth/login", json=bad_login)
            for _ in range(30):
                if throttled.status_code == 429:
                    break
                throttled = await client.post("/auth/login", json=bad_login)
            assert_refusal(throttled, 429, "too_many_attempts")
            assert int(throttled.headers["retry-after"]) > 0

        # Starlette parity
        async with client_for(starlette_app(auth)) as star:
            star_unauth = await star.get("/update")
        assert_refusal(
            star_unauth, 401, "unauthenticated", "Not authenticated"
        )
        assert star_unauth.json() == dep.json()

        basic = make_auth(
            tokens=TokenSettings(
                backends=[Backend(BasicTransport(), BasicStrategy())]
            )
        )
        for guard, status in (({}, 403), ({"status_code": 404}, 404)):
            async with client_for(starlette_app(basic, **guard)) as client:
                response = await client.get(
                    "/update", auth=httpx2.BasicAuth("bob", PASSWORD)
                )
            assert_refusal(response, status, "not_allowed", "not allowed")


async def test_handler_override_hidden_setup_500_and_503_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = FastAPI()
    add_beanie_error_handlers(app)

    @app.get("/refused")
    async def refused() -> None:
        raise errors.UnknownPolicyError("operator words 77")

    @app.get("/setup")
    async def setup() -> None:
        raise errors.AuthSetupError("operator words 88", hint="a hint")

    async with client_for(app) as client:
        resp = await client.get("/refused")
    assert_refusal(resp, 400, "unknown_policy", "unknown policy")
    assert "operator words" not in resp.text

    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(
        transport=transport, base_url="https://test"
    ) as client:
        resp500 = await client.get("/setup")
    assert resp500.status_code == 500
    assert resp500.json()["detail"]["code"] == "auth_setup"
    assert "operator words" not in resp500.text

    override_app = FastAPI()
    add_beanie_error_handlers(override_app)

    @override_app.get("/refused")
    async def override_refused() -> None:
        raise errors.UnknownPolicyError("operator words 77")

    def custom_handler(request: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, errors.UnknownPolicyError)
        return JSONResponse({"mine": error.status}, status_code=418)

    override_app.add_exception_handler(
        errors.UnknownPolicyError, custom_handler
    )
    async with client_for(override_app) as client:
        override = await client.get("/refused")
    assert (override.status_code, override.json()) == (418, {"mine": 400})

    # setup error in register hook logs cause and returns hidden 500
    async with init(Member, MemberIdentifier, MemberToken):

        def on_registered(user: Member) -> None:
            raise errors.AuthSetupError("operator words 55", hint="fix hook")

        hook_auth = make_auth(hooks=Hooks(on_registered=on_registered))
        hook_transport = httpx2.ASGITransport(
            app=fastapi_app(hook_auth), raise_app_exceptions=False
        )
        with caplog.at_level("ERROR", logger="beanie.web"):
            async with httpx2.AsyncClient(
                transport=hook_transport, base_url="https://test"
            ) as client:
                reg500 = await client.post(
                    "/auth/register",
                    json={
                        "identifiers": {"email": "new@example.com"},
                        "password": PASSWORD,
                    },
                )
        assert reg500.status_code == 500
        assert reg500.json()["detail"]["code"] == "auth_setup"
        assert "operator words" not in reg500.text
        assert any("operator words 55" in line for line in caplog.messages)

    def app_raising(kind: str, err: Exception) -> FastAPI | Starlette:
        if kind == "fastapi":
            out: FastAPI | Starlette = FastAPI()

            @out.get("/boom")
            def boom_fast() -> None:
                raise err
        else:

            def boom_star(request: Request) -> None:
                raise err

            out = Starlette(routes=[Route("/boom", boom_star)])
        add_beanie_error_handlers(out)
        return out

    # 503 for AuthServiceUnavailableError in FastAPI and Starlette
    for kind in ("fastapi", "starlette"):
        for error in (
            errors.JWKSUnavailableError("operator words 31"),
            errors.ImportInterruptedError(
                "operator words 32", report=None, source_id="row-1"
            ),
        ):
            async with client_for(app_raising(kind, error)) as client:
                r503 = await client.get("/boom")
            assert r503.status_code == 503
            assert r503.json() == {
                "detail": {
                    "message": "the service is not available",
                    "hint": "Try again later.",
                    "code": error.beanie_code,
                }
            }
            assert "operator words" not in r503.text
            assert "retry-after" not in r503.headers

        retry_err = errors.JWKSUnavailableError("the keys", retry_after=2.2)
        async with client_for(app_raising(kind, retry_err)) as client:
            r503_retry = await client.get("/boom")
        assert r503_retry.status_code == 503
        assert r503_retry.headers["retry-after"] == "3"

    # Starlette guard without middleware answers 401
    @requires(Right.READ)
    def me_only(request: Request) -> JSONResponse:
        return JSONResponse({})

    bare_star = Starlette(routes=[Route("/me", me_only)])
    add_beanie_error_handlers(bare_star)
    async with client_for(bare_star) as client:
        bare_resp = await client.get("/me")
    assert_refusal(bare_resp, 401, "unauthenticated", "Not authenticated")
    assert "www-authenticate" not in bare_resp.headers


# -- custom IdentifierKind ValueError translation vs ValidationError ---------


async def test_custom_identifier_value_error_translated_and_validation_error_preserved() -> (
    None
):
    def check_emp(value: str) -> None:
        if not value.startswith("E-"):
            raise ValueError("an employee number starts with E-")

    emp_kind = IdentifierKind(
        "employee", normalize=str.upper, validate=check_emp
    )
    with pytest.raises(errors.IdentifierError) as caught:
        emp_kind.prepare("1007")
    assert "starts with E-" in str(caught.value)
    assert caught.value.status == 422

    def bad_norm(raw: str) -> str:
        raise ValueError("this cannot be read")

    with pytest.raises(errors.IdentifierError, match="cannot be read"):
        IdentifierKind("odd", normalize=bad_norm).prepare("x")

    for kind in (Identifiers.username(), emp_kind):
        with pytest.raises(errors.IdentifierError, match="must not be empty"):
            kind.prepare("   ")

    class TypedNumber(BaseModel):
        number: int

    def check_typed(value: str) -> None:
        if value == "plain":
            raise ValueError("plain words")
        TypedNumber.model_validate({"number": value})

    typed_kind = IdentifierKind("typed", validate=check_typed)
    with pytest.raises(errors.IdentifierError, match="plain words"):
        typed_kind.prepare("plain")
    with pytest.raises(ValidationError) as val_err:
        typed_kind.prepare("abc")
    assert not isinstance(val_err.value, errors.IdentifierError)

    async with init(Member, MemberIdentifier, MemberToken):
        emp_auth = Auth(
            user_model=Member,
            identifier_model=MemberIdentifier,
            token_model=MemberToken,
            identifiers=[Identifiers.email(), emp_kind],
            mfa=MFARealm.required(),
        )
        await emp_auth.register(
            identifiers={"employee": "E-1007"}, password=PASSWORD
        )
        assert await emp_auth.authenticate("E-1007", PASSWORD) is not None
        assert await emp_auth.authenticate("1007", PASSWORD) is None
        async with client_for(fastapi_app(emp_auth)) as client:
            login_resp = await client.post(
                "/auth/login",
                json={"identifier": "1007", "password": PASSWORD},
            )
            reg_resp = await client.post(
                "/auth/register",
                json={
                    "identifiers": {"employee": "1007"},
                    "password": PASSWORD,
                },
            )
        assert_refusal(login_resp, 401, "bad_credentials")
        assert_refusal(
            reg_resp, 422, "identifier", "an employee number starts with E-"
        )


# -- AST guard and optional dependency error ---------------------------------


def plain_raises(folder: Path) -> list[str]:
    found: list[str] = []
    for path in sorted(folder.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            target = (
                node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            )
            if isinstance(target, ast.Name) and target.id in PLAIN_BUILTINS:
                found.append(f"{path.relative_to(BEANIE_ROOT)}:{node.lineno}")
    return found


@pytest.mark.parametrize("folder", ["auth", "fastapi"])
def test_no_plain_builtin_error_is_raised_in_auth_or_fastapi(
    folder: str,
) -> None:
    assert plain_raises(BEANIE_ROOT / folder) == []


def test_missing_starlette_names_auth_starlette_extra() -> None:
    code = (
        "import importlib.abc, sys\nBLOCKED = {'starlette'}\n"
        + IMPORT_BLOCKER
        + "try:\n"
        "    import beanie.auth.starlette\n"
        "except Exception as error:\n"
        "    print(type(error).__name__, error)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "MissingDependencyError" in done.stdout, done.stdout
    assert "pip install 'beanie[auth-starlette]'" in done.stdout
