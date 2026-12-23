"""The settings used by the browser-facing Auth adapters."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from beanie.auth._backends import CookieTransport
from beanie.auth._same_origin import check_allowed_origins
from beanie.auth._wire_names import CookieName
from beanie.exceptions import AuthSetupError

if TYPE_CHECKING:
    from beanie.auth._core._base import AuthBase


class BrowserSettings(BaseModel):
    """The cookie, CSRF and origin settings of the browser-facing adapters.

    Pass the same instance to the Starlette backend and OAuth routes so both
    use the same settings for issuing cookies and checking requests.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    csrf: bool = True
    same_origin: bool = True
    allowed_origins: tuple[str, ...] = ()
    csrf_cookie_name: str = CookieName.CSRF.value
    csrf_header_name: str = "x-csrf-token"
    cookie_secure: bool = True
    cookie_samesite: str = "lax"
    cookie_domain: str | None = None
    cookie_path: str = "/"

    @field_validator("csrf_header_name", "cookie_samesite")
    @classmethod
    def _lowercase(cls, value: str) -> str:
        return value.lower()

    @model_validator(mode="after")
    def _check_policy(self) -> Self:
        check_allowed_origins(self.allowed_origins)
        _check_cookie_samesite(
            self.cookie_samesite, secure=self.cookie_secure, csrf=self.csrf
        )
        return self


def _check_cookie_samesite(samesite: str, *, secure: bool, csrf: bool) -> None:
    if samesite not in ("lax", "strict", "none"):
        raise AuthSetupError(
            f"cookie_samesite {samesite!r} is unknown, use 'lax', "
            "'strict' or 'none'",
            hint="Use 'lax' (the default), 'strict' or 'none'.",
        )
    if samesite == "none" and not secure:
        raise AuthSetupError(
            "cookie_samesite='none' needs a Secure cookie (cookie_secure=True)",
            hint="Keep cookie_secure=True.",
        )
    if samesite == "none" and not csrf:
        raise AuthSetupError(
            "cookie_samesite='none' needs csrf=True",
            hint="Keep csrf=True or choose 'lax' or 'strict'.",
        )


def validate_browser_cookie_names(
    settings: BrowserSettings, auth: AuthBase[Any]
) -> None:
    names = {auth.cookie_name}
    names.update(
        backend.transport.name
        for backend in auth.backends
        if isinstance(backend.transport, CookieTransport)
    )
    if settings.csrf:
        name = settings.csrf_cookie_name
        if name in names:
            raise AuthSetupError(
                f"csrf_cookie_name {name!r} would overwrite a login cookie",
                hint="Choose a different csrf_cookie_name.",
            )
        names.add(name)
    for name in sorted(names):
        _check_cookie_prefix(name, settings)


def _check_cookie_prefix(name: str, settings: BrowserSettings) -> None:
    lowered = name.lower()
    host = lowered.startswith("__host-")
    if not host and not lowered.startswith("__secure-"):
        return
    prefix = name[:7] if host else name[:9]
    if not settings.cookie_secure:
        raise AuthSetupError(
            f"the prefix {prefix} of {name!r} needs a Secure cookie",
            hint="Keep cookie_secure=True.",
        )
    if host and settings.cookie_domain is not None:
        raise AuthSetupError(
            f"the prefix {prefix} of {name!r} forbids a Domain",
            hint="Keep cookie_domain=None.",
        )
    if host and settings.cookie_path != "/":
        raise AuthSetupError(
            f"the prefix {prefix} of {name!r} needs path /",
            hint="Use cookie_path='/'.",
        )
