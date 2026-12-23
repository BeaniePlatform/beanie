"""
Okta. The ID token is checked by the library `okta-jwt-verifier`
(`IDTokenVerifier.verify_sync`: RS256 header, signature against the
Okta keys, iss, exp, aud), called in a thread. The library compares the nonce
only when the token has one, so `_validate_claims` of the base class (which
needs the nonce) runs after it. Needs the extra `beanie[auth-okta]`.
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


class Okta(OIDC):
    """
    Sign in with Okta (the organization authorization server).

    ```python
    Okta(domain="dev-123.okta.com", client_id="...", client_secret="...")
    ```
    """

    def __init__(
        self,
        *,
        domain: str,
        client_id: str,
        client_secret: str,
        name: str = "okta",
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
                "domain is the host of the Okta organization, such as "
                f"'dev-123.okta.com', not {domain!r}",
                hint=SETUP_HINT,
            )
        self.domain = domain
        self._verifier: Any = None
        super().__init__(
            name,
            discovery_url=f"https://{domain}/.well-known/openid-configuration",
            issuer=f"https://{domain}",
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            extra_params=extra_params,
            link_by_email=link_by_email,
            transport=transport,
        )

    def _okta_executor(self) -> Any:
        """The class the library reads the Okta keys with."""
        try:
            from okta_jwt_verifier.request_executor import RequestExecutor
        except ModuleNotFoundError as error:
            raise missing(
                error, extra="auth-okta", package="okta_jwt_verifier"
            ) from error
        return RequestExecutor

    def _verify_with_library(
        self, id_token: str, nonce: str
    ) -> dict[str, Any]:
        try:
            from okta_jwt_verifier import IDTokenVerifier, JWTUtils
            from okta_jwt_verifier.exceptions import JWTValidationException
        except ModuleNotFoundError as error:
            raise missing(
                error, extra="auth-okta", package="okta_jwt_verifier"
            ) from error
        if self._verifier is None:
            self._verifier = IDTokenVerifier(
                issuer=self.issuer,
                client_id=self.client_id,
                request_executor=self._okta_executor(),
                leeway=LEEWAY,
            )
        try:
            self._verifier.verify_sync(
                id_token, claims_to_verify=("iss", "exp"), nonce=nonce
            )
            _, claims, _, _ = JWTUtils.parse_token(id_token)
        except (JWTValidationException, ValueError) as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the ID token is not valid: {error}",
                hint=PROVIDER_HINT,
            ) from error
        return dict(claims)

    async def _decode(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        document = await self.metadata()
        claims = await asyncio.to_thread(
            self._verify_with_library, id_token, proof.nonce
        )
        self._validate_claims(claims, document, proof)
        return claims
