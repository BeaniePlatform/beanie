from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import timedelta
from enum import StrEnum
from inspect import Parameter, Signature
from typing import Any, Generic, TypeVar, cast

from fastapi import Security
from fastapi.openapi.models import HTTPBase as HTTPBaseModel
from fastapi.security import (
    APIKeyCookie,
    APIKeyHeader,
    HTTPBearer,
)
from fastapi.security.base import SecurityBase
from starlette.requests import HTTPConnection

from beanie._checks import check_list
from beanie.auth._backends import (
    challenge,
)
from beanie.auth._browser import (
    BrowserSettings,
    validate_browser_cookie_names,
)
from beanie.auth._core import Auth
from beanie.auth._models import User
from beanie.auth._result import AuthResult, Identified
from beanie.auth._same_origin import warn_check_is_off
from beanie.auth._web import (
    check_ambient_browser_request,
    check_browser_request,
    record_stale_cookie,
    refusal_of,
    stale_cookie_of,
)
from beanie.auth.starlette._backend import connection_context, request_info
from beanie.exceptions import (
    AuthSetupError,
    CSRFError,
    NotAllowedError,
    UnauthenticatedError,
)

UserT = TypeVar("UserT", bound=User)


class FastAPIAuth(Generic[UserT]):
    """
    The FastAPI side of an `Auth`. Make one, call its factories once (at
    module level) and use the results with `Depends`:

        fa = FastAPIAuth(auth)
        current_user = fa.current_user()
        can_edit = fa.require("post:update")
        app.include_router(fa.router(), prefix="/auth")
    """

    def __init__(
        self,
        auth: Auth[UserT],
        *,
        browser_settings: BrowserSettings | None = None,
        public_fields: Iterable[str] = (),
    ) -> None:
        self.auth = auth
        # fields of your user model that `/me` shows besides the ones every
        # user has (see `PUBLIC_FIELDS`)
        check_list(
            "public_fields", public_fields, AuthSetupError, example="company"
        )
        self.public_fields = tuple(public_fields)
        self._browser_settings = browser_settings or BrowserSettings()
        validate_browser_cookie_names(
            self._browser_settings,
            auth,
        )
        if not self.same_origin:
            warn_check_is_off("FastAPIAuth")
        self._state_key = f"beanie_principal_{id(self)}"

    @property
    def csrf(self) -> bool:
        return self._browser_settings.csrf

    @property
    def same_origin(self) -> bool:
        return self._browser_settings.same_origin

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        return self._browser_settings.allowed_origins

    @property
    def csrf_cookie_name(self) -> str:
        return self._browser_settings.csrf_cookie_name

    @property
    def csrf_header_name(self) -> str:
        return self._browser_settings.csrf_header_name

    @property
    def cookie_secure(self) -> bool:
        return self._browser_settings.cookie_secure

    @property
    def cookie_samesite(self) -> str:
        return self._browser_settings.cookie_samesite

    @property
    def cookie_domain(self) -> str | None:
        return self._browser_settings.cookie_domain

    @property
    def cookie_path(self) -> str:
        return self._browser_settings.cookie_path

    # -- who sends the request -----------------------------------------------

    def _schemes(self) -> list[Callable[..., Any]]:
        """One FastAPI scheme for each way of sending a credential."""
        found: list[Callable[..., Any]] = []
        seen: set[tuple[str, str]] = set()
        for backend in self.auth.backends:
            transport = backend.transport
            scheme: Callable[..., Any]
            kind = transport.scheme
            name = getattr(transport, "name", None)
            if kind == "cookie" and isinstance(name, str):
                key = ("cookie", name)
                scheme = _OpenAPIScheme(
                    APIKeyCookie(name=name, auto_error=False)
                )
            elif kind == "bearer":
                key = ("bearer", "")
                scheme = _OpenAPIScheme(HTTPBearer(auto_error=False))
            elif kind == "basic":
                key = ("basic", "")
                scheme = _HTTPBasicScheme()
            elif kind == "header" and isinstance(name, str):
                key = ("header", name.lower())
                scheme = _OpenAPIScheme(
                    APIKeyHeader(name=name, auto_error=False)
                )
            else:
                continue
            if key not in seen:
                seen.add(key)
                found.append(scheme)
        return found

    def challenge(self) -> str:
        return challenge(self.auth.backends)

    def _dependency(
        self,
        *,
        optional: bool = False,
        right: StrEnum | None = None,
        returns_user: bool = False,
    ) -> "_Dependency[UserT]":
        parameters = [
            Parameter(
                "request",
                Parameter.KEYWORD_ONLY,
                annotation=HTTPConnection,
            )
        ]
        for index, scheme in enumerate(self._schemes()):
            parameters.append(
                Parameter(
                    f"scheme_{index}",
                    Parameter.KEYWORD_ONLY,
                    default=Security(scheme),
                    annotation=Any,
                )
            )
        return _Dependency(
            self,
            Signature(parameters),
            optional=optional,
            right=right,
            returns_user=returns_user,
        )

    @staticmethod
    def _seen(request: HTTPConnection) -> dict[str, Any]:
        """What this adapter found out for this request (the scope lives as
        long as the request)."""
        found: dict[str, Any] = request.scope.setdefault("beanie.auth", {})
        return found

    async def _identify(
        self, request: HTTPConnection
    ) -> AuthResult[UserT] | None:
        """The principal of the request, or None when no credential was sent.
        A credential that was sent and refused is answered here, once, from
        the reason of `Auth.identify`: 401, 429 or 503."""
        seen = self._seen(request)
        cached = seen.get(self._state_key, _MISSING)
        if cached is not _MISSING:
            return cast("AuthResult[UserT] | None", cached)
        info = request_info(request)
        scheme, method, websocket_origins = connection_context(request)
        pre_rejection = check_ambient_browser_request(
            self._browser_settings,
            self.auth.backends,
            info,
            scheme=scheme,
            method=method,
        )
        if pre_rejection is not None:
            message, hint = pre_rejection.value
            raise CSRFError(message, hint=hint)
        identified = await self.auth.identify(info)
        seen[self._state_key + "_identified"] = identified
        stale_cookie = stale_cookie_of(identified)
        if stale_cookie is not None:
            record_stale_cookie(
                request.scope,
                cookie_name=stale_cookie,
                settings=self._browser_settings,
            )
        self._refuse(identified)
        principal = identified.principal
        if principal is not None:
            rejection = check_browser_request(
                self._browser_settings,
                principal,
                info,
                method=method,
                scheme=scheme,
                websocket_origins=websocket_origins,
            )
            if rejection is not None:
                message, hint = rejection.value
                raise CSRFError(message, hint=hint)
        seen[self._state_key] = principal
        return principal

    def identified_of(
        self, request: HTTPConnection
    ) -> Identified[UserT] | None:
        """What `Auth.identify` said for this request, once it was asked."""
        return cast(
            "Identified[UserT] | None",
            self._seen(request).get(self._state_key + "_identified"),
        )

    def _refuse(self, identified: Identified[UserT]) -> None:
        refusal = refusal_of(identified, self.auth.backends)
        if refusal is not None:
            raise refusal

    # -- dependencies ----------------------------------------------------------

    def unauthorized(
        self, request: HTTPConnection | None = None
    ) -> UnauthenticatedError:
        """The 401 for a request that sent no credential: the challenge only.
        (A credential that was sent and refused is answered by `_identify`.)"""
        return UnauthenticatedError(self.challenge())

    def current_principal(
        self, *, optional: bool = False
    ) -> Callable[..., Awaitable[Any]]:
        """The principal (user, limit, token) of the request."""
        return self._dependency(optional=optional)

    def current_user(
        self, *, optional: bool = False
    ) -> Callable[..., Awaitable[Any]]:
        """The user of the request. 401 when nobody is logged in."""
        return self._dependency(optional=optional, returns_user=True)

    def require(self, right: StrEnum) -> Callable[..., Awaitable[Any]]:
        """
        The user, when their roles and the limit of their token allow the
        right: 401 for nobody, 403 for a wrong person. A rule that
        needs the object runs in the handler: `auth.can(principal, p, obj)`.
        """
        return self._dependency(right=right, returns_user=True)

    def router(
        self,
        *,
        register: bool = False,
        policies: Iterable[str] = ("web",),
    ) -> Any:
        """
        The routes: login, logout, refresh, me, and register when asked.
        `policies` limits what a client may ask for at login (by default
        only `web`, matching `oauth_router`).
        """
        from beanie.auth.fastapi._router import build_router

        check_list("policies", policies, AuthSetupError, example="web")
        allowed: Sequence[str] = list(policies)
        return build_router(self, register=register, policies=allowed)

    def jwks_router(
        self, *, path: str = "/.well-known/jwks.json", max_age: int = 300
    ) -> Any:
        """
        A router with the public keys of `Auth(tokens=TokenSettings(jwt=JWTConfig(keys=...)))`
        at `/.well-known/jwks.json`, for services that verify our tokens.
        Include it without a prefix. `max_age` is how many seconds a client
        may keep the document.
        """
        from fastapi import APIRouter, Response

        from beanie.auth._jwks import MEDIA_TYPE, build

        body, headers = build(self.auth, max_age)
        router = APIRouter(tags=["auth"])

        @router.get(path, include_in_schema=False)
        def jwks() -> Response:
            return Response(body, media_type=MEDIA_TYPE, headers=headers)

        return router

    def oauth_router(
        self,
        *,
        base_url: str,
        prefix: str = "/oauth",
        error_url: str = "/",
        policies: Iterable[str] = ("web",),
        ttl: timedelta = timedelta(minutes=10),
    ) -> Any:
        """
        The routes of the login with a provider (Google, GitHub, any OIDC
        provider of `Auth(social=SocialSettings(authenticators=[...]))`). Needs the extra
        `beanie[auth-oauth]` and `Auth(secrets=Secrets(current=...))`.

        `base_url` is the public address of the app, the provider sends the
        person back to `base_url + prefix + /{provider}/callback`. Include
        the router without another prefix. `error_url` is where a failed
        login goes, with `?error=CODE` added. `policies` are the policies a
        client may ask for with `?policy=`; a policy that is not a session
        gets a JSON answer instead of a cookie.
        """
        from beanie.auth.fastapi._oauth import build_oauth_router

        return build_oauth_router(
            self,
            base_url=base_url,
            prefix=prefix,
            error_url=error_url,
            policies=policies,
            ttl=ttl,
        )


def browser_settings_of(adapter: FastAPIAuth[Any]) -> BrowserSettings:
    return adapter._browser_settings


_MISSING = object()


class _OpenAPIScheme(SecurityBase):
    """OpenAPI scheme wrapper that defers credential parsing to `Beanie`."""

    def __init__(self, template: SecurityBase) -> None:
        self.model = template.model
        self.scheme_name = template.scheme_name

    def __call__(self) -> None:
        return None


class _HTTPBasicScheme(SecurityBase):
    """OpenAPI HTTP Basic scheme that defers credential parsing to `BasicTransport`."""

    def __init__(self) -> None:
        self.model = HTTPBaseModel(scheme="basic")
        self.scheme_name = "HTTPBasic"

    def __call__(self) -> None:
        return None


class _Dependency(Generic[UserT]):
    """
    What the factories return. FastAPI reads `__signature__` (through the
    public `inspect.signature`) to see which security schemes this dependency
    uses, so `/docs` shows them. `tests/fastapi/test_signature_contract.py`
    checks this contract on a real FastAPI, on the lowest and latest versions.
    """

    def __init__(
        self,
        fa: FastAPIAuth[UserT],
        signature: Signature,
        *,
        optional: bool,
        right: StrEnum | None,
        returns_user: bool,
    ) -> None:
        self.__signature__ = signature
        self.returns_user = returns_user
        self._fa = fa
        self._optional = optional
        self._right = right

    async def __call__(self, **kwargs: Any) -> Any:
        fa = self._fa
        principal = await fa._identify(kwargs["request"])
        if principal is None:
            if self._optional:
                return None
            raise fa.unauthorized(kwargs["request"])
        if self._right is not None and not await fa.auth.acan(
            principal, self._right
        ):
            raise NotAllowedError()
        return principal.user if self.returns_user else principal
