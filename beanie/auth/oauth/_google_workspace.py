"""
Google Workspace. The ID token is checked by the library `google-auth`
(`google.oauth2.id_token.verify_oauth2_token`: signature against the Google
certificates, `iss`, `aud`, `exp`, `iat`), called in a thread. We check what
the library does not: the nonce, `sub` and the `hd` claim. The Google
page says "you must check this claim" about `hd`
(https://developers.google.com/identity/openid-connect/openid-connect), so it
is checked here on the server, never only asked for in the request. Needs the
extra `beanie[auth-google]`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from beanie._optional import missing, not_installed
from beanie.auth.oauth._codes import ACCESS_DENIED, PROVIDER_ERROR
from beanie.auth.oauth._extras import (
    PROVIDER_HINT,
    SETUP_HINT,
)
from beanie.auth.oauth._flow import OAuthProof
from beanie.auth.oauth._google import Google
from beanie.auth.oauth._oidc import LEEWAY
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import (
    OAuthError,
    OAuthSetupError,
)

if TYPE_CHECKING:
    from google.auth.transport import Request


def _check_domain(domain: object, what: str) -> str:
    if (
        not isinstance(domain, str)
        or not domain
        or "@" in domain
        or "/" in domain
        or domain != domain.strip()
    ):
        raise OAuthSetupError(
            f"{what} is a domain such as 'example.com', not {domain!r}",
            hint=SETUP_HINT,
        )
    return domain.lower()


class GoogleWorkspace(Google):
    """
    Sign in with Google for the people of one Workspace domain.

    ```python
    GoogleWorkspace(
        domain="example.com",
        client_id="...apps.googleusercontent.com",
        client_secret="...",
    )
    ```

    Only a token whose `hd` claim is `domain` (or one of `allowed_domains`)
    is accepted. An e-mail address of the domain without the `hd` claim is
    not enough.
    """

    def __init__(
        self,
        *,
        domain: str,
        client_id: str,
        client_secret: str,
        allowed_domains: Collection[str] | None = None,
        name: str = "google-workspace",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        main = _check_domain(domain, "domain")
        if isinstance(allowed_domains, str):
            raise OAuthSetupError(
                "allowed_domains is a set of domains, such as "
                "{'example.com', 'example.org'}, not one text",
                hint=SETUP_HINT,
            )
        self.domain = main
        self.allowed_domains = frozenset(
            _check_domain(item, "an item of allowed_domains")
            for item in (allowed_domains or ())
        ) | {main}
        # `hd` in the request only narrows the account chooser: the claim is
        # checked again on the server in `_decode`
        super().__init__(
            client_id=client_id,
            client_secret=client_secret,
            name=name,
            scopes=scopes,
            extra_params={**(extra_params or {}), "hd": main},
            link_by_email=link_by_email,
            transport=transport,
        )

    def _request(self) -> Request:
        """The transport the library reads the Google certificates with."""
        try:
            from google.auth.transport.requests import Request
        except ImportError as error:
            # google-auth raises a plain ImportError when `requests` is
            # missing, and ModuleNotFoundError when google-auth itself is
            if (
                isinstance(error, ModuleNotFoundError)
                and error.name != "requests"
            ):
                raise missing(
                    error, extra="auth-google", package="google.auth"
                ) from error
            raise not_installed("requests", "auth-google") from error
        return Request()

    def _verify_with_library(self, id_token: str) -> dict[str, Any]:
        try:
            from google.auth.exceptions import GoogleAuthError
            from google.oauth2 import id_token as google_id_token
        except ModuleNotFoundError as error:
            raise missing(
                error, extra="auth-google", package="google.auth"
            ) from error
        # outside the try below: a missing library is a setup error, not a
        # bad token
        request = self._request()
        try:
            return dict(
                google_id_token.verify_oauth2_token(
                    id_token,
                    request,
                    audience=self.client_id,
                    clock_skew_in_seconds=int(LEEWAY),
                )
            )
        except (ValueError, GoogleAuthError) as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the ID token is not valid: {error}",
                hint=PROVIDER_HINT,
            ) from error

    async def _decode(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        claims = await asyncio.to_thread(self._verify_with_library, id_token)
        if claims.get("nonce") != proof.nonce:
            raise OAuthError(
                PROVIDER_ERROR,
                "the ID token is not valid: wrong nonce",
                hint=PROVIDER_HINT,
            )
        hosted = claims.get("hd")
        if (
            not isinstance(hosted, str)
            or hosted.lower() not in self.allowed_domains
        ):
            raise OAuthError(
                ACCESS_DENIED,
                "the account is not of an allowed Google Workspace domain",
                hint=PROVIDER_HINT,
            )
        return claims
