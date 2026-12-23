"""
Auth0. The ID token is checked by the library `auth0-python`
(`TokenVerifier.verify`: signature, iss, aud, exp, nonce), called in a
thread. The `iss` of Auth0 ends with a slash. Needs the extra
`beanie[auth-auth0]`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from beanie._optional import missing
from beanie.auth.oauth._codes import PROVIDER_ERROR
from beanie.auth.oauth._extras import (
    PROVIDER_HINT,
    SETUP_HINT,
)
from beanie.auth.oauth._flow import OAuthProof
from beanie.auth.oauth._oidc import LEEWAY, OIDC
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import OAuthError, OAuthSetupError


def _missing(error: ModuleNotFoundError) -> BaseException:
    """The error of a library of the extra `auth-auth0`: auth0-python brings
    PyJWT, which the imports also need."""
    return missing(error, extra="auth-auth0", package=("auth0", "jwt"))


class Auth0(OIDC):
    """
    Sign in with Auth0.

    ```python
    Auth0(domain="tenant.eu.auth0.com", client_id="...", client_secret="...")
    ```
    """

    def __init__(
        self,
        *,
        domain: str,
        client_id: str,
        client_secret: str,
        name: str = "auth0",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        if (
            not isinstance(domain, str)
            or not domain
            or "/" in domain
            or ":" in domain
        ):
            raise OAuthSetupError(
                "domain is the host of the Auth0 tenant, such as "
                f"'tenant.eu.auth0.com', not {domain!r}",
                hint=SETUP_HINT,
            )
        self.domain = domain
        self._verifier: Any = None
        super().__init__(
            name,
            discovery_url=f"https://{domain}/.well-known/openid-configuration",
            issuer=f"https://{domain}/",
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            extra_params=extra_params,
            link_by_email=link_by_email,
            transport=transport,
        )

    def _signature_verifier(self, jwks_url: str) -> Any:
        """What reads the Auth0 keys and checks the signature."""
        try:
            from auth0.authentication.token_verifier import (
                AsymmetricSignatureVerifier,
            )
        except ModuleNotFoundError as error:
            raise _missing(error) from error
        return AsymmetricSignatureVerifier(jwks_url)

    def _verify_with_library(
        self, id_token: str, nonce: str, jwks_url: str
    ) -> dict[str, Any]:
        try:
            from auth0.authentication.exceptions import TokenValidationError
            from auth0.authentication.token_verifier import TokenVerifier
            from jwt.exceptions import PyJWTError
        except ModuleNotFoundError as error:
            raise _missing(error) from error
        if self._verifier is None:
            self._verifier = TokenVerifier(
                signature_verifier=self._signature_verifier(jwks_url),
                issuer=self.issuer,
                audience=self.client_id,
                leeway=LEEWAY,
            )
        try:
            return dict(self._verifier.verify(id_token, nonce=nonce))
        except (TokenValidationError, PyJWTError, ValueError) as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the ID token is not valid: {error}",
                hint=PROVIDER_HINT,
            ) from error

    async def _decode(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        document = await self.metadata()
        claims = await asyncio.to_thread(
            self._verify_with_library,
            id_token,
            proof.nonce,
            document["jwks_uri"],
        )
        self._validate_claims(claims, document, proof)
        return claims
