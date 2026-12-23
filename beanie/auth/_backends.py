"""
How a request proves who sends it. A transport finds the credential in the
request (a cookie, a header). A strategy turns it into a principal. A backend
is a pair of both, and `Auth.identify` tries the backends in order.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    Protocol,
    runtime_checkable,
)

from pydantic import BaseModel, ConfigDict, Field

from beanie.auth._result import AuthResult, Identified, IdentifyReason
from beanie.auth._tokens import ACCESS, API, SESSION
from beanie.exceptions import AuthSetupError, TooManyAttemptsError

if TYPE_CHECKING:
    from beanie.auth._core._sessions import AuthSessions


class RequestInfo(BaseModel):
    """
    The parts of a request that matter. The adapters of the frameworks fill
    it from their own request object.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    headers: Mapping[str, str] = Field(default_factory=dict)
    cookies: Mapping[str, str] = Field(default_factory=dict)
    address: str | None = None

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        for key, value in self.headers.items():
            if key.lower() == wanted:
                return value
        return None

    @property
    def user_agent(self) -> str | None:
        return self.header("user-agent")


class Credential(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str = Field(repr=False)
    transport: str
    username: str | None = None  # with HTTP Basic, `value` is the password
    cookie: str | None = None  # the cookie the value came in


class Transport(Protocol):
    """
    Finds the credential in a request. `scheme` says what kind it is
    (`"cookie"`, `"bearer"`, `"basic"` or `"header"`): the challenge of a 401
    and the OpenAPI security scheme come from it. Both members are checked
    when a `Backend` is built.
    """

    @property
    def scheme(self) -> str: ...

    def extract(self, request: RequestInfo) -> Credential | None: ...


@dataclass(frozen=True, slots=True)
class CookieTransport:
    name: str
    scheme: str = field(
        default="cookie", init=False, repr=False, compare=False
    )

    def extract(self, request: RequestInfo) -> Credential | None:
        value = request.cookies.get(self.name)
        return (
            Credential(value=value, transport="cookie", cookie=self.name)
            if value
            else None
        )


def _scheme(request: RequestInfo, scheme: str) -> str | None:
    header = request.header("authorization")
    if not header:
        return None
    name, _, rest = header.strip().partition(" ")
    if name.lower() != scheme:
        return None
    rest = rest.strip()
    return rest or None


@dataclass(frozen=True, slots=True)
class BearerTransport:
    """`Authorization: Bearer <token>`."""

    scheme: str = field(
        default="bearer", init=False, repr=False, compare=False
    )

    def extract(self, request: RequestInfo) -> Credential | None:
        value = _scheme(request, "bearer")
        return Credential(value=value, transport="bearer") if value else None


@dataclass(frozen=True, slots=True)
class BasicTransport:
    """`Authorization: Basic <base64 of user:password>`."""

    scheme: str = field(default="basic", init=False, repr=False, compare=False)

    def extract(self, request: RequestInfo) -> Credential | None:
        encoded = _scheme(request, "basic")
        if not encoded:
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return None
        username, colon, password = decoded.partition(":")
        if not colon:
            return None
        return Credential(value=password, transport="basic", username=username)


@dataclass(frozen=True, slots=True)
class HeaderTransport:
    """A header that holds a key, such as `X-API-Key`."""

    name: str
    scheme: str = field(
        default="header", init=False, repr=False, compare=False
    )

    def extract(self, request: RequestInfo) -> Credential | None:
        value = request.header(self.name)
        return (
            Credential(value=value.strip(), transport="header")
            if value
            else None
        )


@runtime_checkable
class Strategy(Protocol):
    """
    Turns a credential into an `Identified`. It always answers: a refusal is
    an `Identified` with a reason, and an exception is a bug of the program.
    The method is checked when a `Backend` is built. Whether a browser adds the
    credential on its own is not said by the strategy: the `Backend` knows it
    from the transport (Basic) and from `credential_source="gateway"`.
    """

    async def identify(
        self,
        auth: AuthSessions[Any],
        credential: Credential,
        request: RequestInfo,
    ) -> Identified: ...


def _services_module() -> Any:
    from beanie.auth._core import _services

    return _services


def _verdict(
    found: AuthResult[Any] | IdentifyReason,
    credential: Credential,
) -> Identified:
    if isinstance(found, IdentifyReason):
        return Identified(None, found, credential, None)
    return Identified(found, None, credential, None)


@dataclass(frozen=True, slots=True)
class SessionStrategy:
    """The credential is the secret of a session."""

    async def identify(
        self,
        auth: AuthSessions[Any],
        credential: Credential,
        request: RequestInfo,
    ) -> Identified:
        return _verdict(
            await _services_module().token_verdict(
                auth, credential.value, (SESSION,)
            ),
            credential,
        )


@dataclass(frozen=True, slots=True)
class TokenStrategy:
    """The credential is the secret of an API or an access token."""

    kinds: tuple[str, ...] = (API, ACCESS)

    async def identify(
        self,
        auth: AuthSessions[Any],
        credential: Credential,
        request: RequestInfo,
    ) -> Identified:
        return _verdict(
            await _services_module().token_verdict(
                auth, credential.value, self.kinds
            ),
            credential,
        )


@dataclass(frozen=True, slots=True)
class JWTStrategy:
    """The credential is a JWT access token that we issued."""

    async def identify(
        self,
        auth: AuthSessions[Any],
        credential: Credential,
        request: RequestInfo,
    ) -> Identified:
        return _verdict(
            await _services_module().jwt_verdict(auth, credential.value),
            credential,
        )


@dataclass(frozen=True, slots=True)
class BasicStrategy:
    """The credential is a user name and a password."""

    async def identify(
        self,
        auth: AuthSessions[Any],
        credential: Credential,
        request: RequestInfo,
    ) -> Identified:
        from beanie.auth._core import _services

        if credential.username is None:
            return Identified(None, IdentifyReason.INVALID, credential, None)
        try:
            user = await auth.authenticate(
                credential.username,
                credential.value,
                address=request.address,
            )
        except TooManyAttemptsError as error:
            wait = float(error.wait)
            return Identified(
                None,
                IdentifyReason.THROTTLED,
                credential,
                wait if wait > 0 else 1.0,
            )
        if user is None:
            return Identified(None, IdentifyReason.INVALID, credential, None)
        if await _services.second_factor_required(auth, user):
            # a password on every request cannot carry a code
            return Identified(
                None, IdentifyReason.SECOND_FACTOR, credential, None
            )
        return Identified(
            AuthResult(user=user, method="basic"), None, credential, None
        )


def _fail(owner: object, what: str, hint: str) -> AuthSetupError:
    return AuthSetupError(f"{type(owner).__name__}: {what}", hint=hint)


def check_strategy(strategy: object) -> None:
    """Refuse an incomplete strategy when the `Backend` is built."""
    if isinstance(strategy, type):
        raise AuthSetupError(
            f"{strategy.__name__} is a class, a strategy must be an instance",
            hint=f"Write Backend(transport, {strategy.__name__}()).",
        )
    if not callable(getattr(strategy, "identify", None)):
        old = callable(getattr(strategy, "principal", None))
        raise _fail(
            strategy,
            "it needs an async method `identify(auth, credential, request)`",
            "A strategy returns an `Identified` now (beanie.auth.Identified), "
            "and its method `principal` is named `identify`."
            if old
            else "Add `async def identify(self, auth, credential, request)` "
            "that returns an Identified.",
        )


def check_transport(transport: object) -> None:
    """Refuse an incomplete transport when the `Backend` is built."""
    if isinstance(transport, type):
        raise AuthSetupError(
            f"{transport.__name__} is a class, a transport must be an instance",
            hint=f"Write Backend({transport.__name__}(), strategy).",
        )
    scheme = getattr(transport, "scheme", None)
    if not isinstance(scheme, str) or not scheme:
        raise _fail(
            transport,
            "it needs `scheme`, a non-empty text such as 'bearer'",
            "Add `scheme = 'bearer'` (or 'cookie', 'basic', 'header') to "
            "the transport.",
        )
    if not callable(getattr(transport, "extract", None)):
        raise _fail(
            transport,
            "it needs a method `extract(request)`",
            "Add `def extract(self, request) -> Credential | None`.",
        )


CredentialSource = Literal["gateway", "client"]
CREDENTIAL_SOURCES: tuple[CredentialSource, ...] = ("gateway", "client")


@dataclass(frozen=True, slots=True)
class Backend:
    """
    A transport and a strategy. `credential_source` says how a header
    credential reaches the app, and a `HeaderTransport` must have it:
    `"gateway"` when a proxy adds the header on its own, also to a request
    that a page of another site made the browser send (the adapters then ask
    where a change comes from); `"client"` when the client sends it on
    purpose, such as `X-API-Key`. HTTP Basic is always a gateway kind of
    credential, a cookie and a bearer token take no setting.
    """

    transport: Transport
    strategy: Strategy
    credential_source: CredentialSource | None = None

    def __post_init__(self) -> None:
        source = self.credential_source
        if source is not None and source not in CREDENTIAL_SOURCES:
            raise AuthSetupError(
                f"credential_source {source!r} is not known",
                hint='Say credential_source="gateway" or "client".',
            )
        check_transport(self.transport)
        check_strategy(self.strategy)
        header = self.transport.scheme == "header"
        if header and source is None:
            raise AuthSetupError(
                "a Backend with HeaderTransport needs credential_source",
                hint="Say credential_source=gateway or client: gateway when "
                "a proxy adds the header on its own, client when the client "
                "sends it on purpose (an API key).",
            )
        if not header and source is not None:
            raise AuthSetupError(
                f"credential_source is not a setting of "
                f"{type(self.transport).__name__}",
                hint="Only a Backend with HeaderTransport takes "
                "credential_source: HTTP Basic is always gateway, a cookie "
                "and a bearer token take no setting.",
            )

    @property
    def is_ambient(self) -> bool:
        """Whether a browser attaches this backend's credential on its own."""
        return (
            isinstance(self.transport, BasicTransport)
            or self.credential_source == "gateway"
        )

    async def identify(
        self, auth: AuthSessions[Any], request: RequestInfo
    ) -> Identified:
        credential = self.transport.extract(request)
        if credential is None:
            return NOBODY
        found = await self.strategy.identify(auth, credential, request)
        if not isinstance(found, Identified):
            raise AuthSetupError(
                f"{type(self.strategy).__name__}.identify returned "
                f"{type(found).__name__}, not an Identified",
                hint="Return beanie.auth.Identified(principal, reason, "
                "credential, retry_after): a refusal is an Identified with "
                "a reason, not None.",
            )
        if found.principal is None:
            return found
        # a browser adds the credential on its own for HTTP Basic and for a
        # header that a gateway adds; a key that a client sends on purpose
        # (`credential_source="client"`) needs a CORS check from another site
        return replace(
            found,
            principal=found.principal.model_copy(
                update={
                    "cookie": credential.cookie,
                    "ambient": self.is_ambient,
                }
            ),
        )


NOBODY: Identified = Identified(None, IdentifyReason.NONE, None, None)


def challenge(backends: Iterable[Backend]) -> str:
    """The scheme of `WWW-Authenticate`: what a client should send."""
    kinds = {backend.transport.scheme for backend in backends}
    if "bearer" in kinds:
        return "Bearer"
    if "basic" in kinds:
        return "Basic"
    return "Session"


def www_authenticate(
    identified: Identified, backends: Sequence[Backend]
) -> str:
    """
    The `WWW-Authenticate` value of a 401. A bearer token that was sent and
    not accepted gets `error="invalid_token"` (RFC 6750 section 3.1, RFC 9068
    section 4), so the client knows to refresh it. Nothing of the token or of
    the reason is repeated. A request with no credential gets the scheme only.
    The answer comes from what `identify` found, the request is not read again.
    """
    scheme = challenge(backends)
    credential = identified.credential
    if (
        scheme == "Bearer"
        and credential is not None
        and credential.transport == "bearer"
        and identified.reason
        in (IdentifyReason.INVALID, IdentifyReason.EXPIRED)
    ):
        return 'Bearer error="invalid_token"'
    return scheme
