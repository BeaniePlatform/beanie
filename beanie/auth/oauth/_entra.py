"""
Microsoft Entra ID. The library `msal` does the code exchange
(`ConfidentialClientApplication.acquire_token_by_auth_code_flow`, in a
thread, with our PKCE verifier in the flow). msal 1.40 does not check the ID
token ("validation is the application's responsibility", the docstring of its
`decode_id_token`), so the signature and the claims are checked by the OIDC
path of this package, on the keys of the tenant. In the multi-tenant mode
(`tenant` is `common`, `organizations` or `consumers`) every login is checked
against `allowed_tenants`: the `tid` claim and the issuer must be of an
allowed tenant. Needs the extra `beanie[auth-entra]`.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from beanie._optional import missing
from beanie.auth.oauth._codes import ACCESS_DENIED, PROVIDER_ERROR
from beanie.auth.oauth._extras import (
    PROVIDER_HINT,
    SETUP_HINT,
)
from beanie.auth.oauth._flow import OAuthProof
from beanie.auth.oauth._oidc import OIDC
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import InitError, OAuthError, OAuthSetupError

LOGIN = "https://login.microsoftonline.com"
MULTI_TENANT = ("common", "organizations", "consumers")
_GUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_STATE = "checked-by-the-service"


def _check_tenant(value: object, what: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "/" in value
        or value != value.strip()
    ):
        raise OAuthSetupError(
            f"{what} is a tenant id or a tenant domain such as "
            f"'contoso.onmicrosoft.com', not {value!r}",
            hint=SETUP_HINT,
        )
    return value.lower()


class Entra(OIDC):
    """
    Sign in with Microsoft Entra ID.

    ```python
    Entra(
        tenant="contoso.onmicrosoft.com",
        client_id="...",
        client_secret="...",
    )
    # people of several tenants: say which ones
    Entra(
        client_id="...",
        client_secret="...",
        allowed_tenants=["contoso.onmicrosoft.com"],
    )
    ```
    """

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        tenant: str = "common",
        allowed_tenants: Collection[str] | None = None,
        name: str = "entra",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        tenant = _check_tenant(tenant, "tenant")
        if isinstance(allowed_tenants, str):
            raise OAuthSetupError(
                "allowed_tenants is a set of tenants, such as "
                "{'contoso.onmicrosoft.com'}, not one text",
                hint=SETUP_HINT,
            )
        allowed = frozenset(
            _check_tenant(item, "an item of allowed_tenants")
            for item in (allowed_tenants or ())
        )
        self.multi_tenant = tenant in MULTI_TENANT
        if self.multi_tenant and not allowed:
            raise InitError(
                f"Entra with the tenant {tenant!r} lets in people of any "
                "tenant",
                hint=(
                    "Name the tenants you accept, for example "
                    "Entra(client_id=..., client_secret=..., "
                    'allowed_tenants=["contoso.onmicrosoft.com"]), or give '
                    "tenant=... of your own."
                ),
            )
        self.tenant = tenant
        self.allowed_tenants = allowed
        self._tenant_ids: frozenset[str] | None = None
        issuer = (
            f"{LOGIN}/{{tenantid}}/v2.0"
            if self.multi_tenant
            else f"{LOGIN}/{tenant}/v2.0"
        )
        super().__init__(
            name,
            discovery_url=f"{LOGIN}/{tenant}/v2.0/.well-known/openid-configuration",
            issuer=issuer,
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            extra_params=extra_params,
            link_by_email=link_by_email,
            transport=transport,
        )

    # -- the tenants ----------------------------------------------------------------

    async def _resolve(self, tenant: str) -> str:
        """The id of a tenant: an id as it is, a domain asked from Entra."""
        if _GUID.match(tenant):
            return tenant
        document = await self._get_json(
            f"{LOGIN}/{tenant}/v2.0/.well-known/openid-configuration",
            "the discovery document of the tenant",
        )
        found = str(document.get("issuer", "")).removeprefix(f"{LOGIN}/")
        found = found.split("/")[0].lower()
        if not _GUID.match(found):
            raise OAuthError(
                PROVIDER_ERROR,
                f"the tenant {tenant!r} has no tenant id",
                hint=PROVIDER_HINT,
            )
        return found

    async def _allowed_ids(
        self, document: Mapping[str, Any]
    ) -> frozenset[str]:
        if self._tenant_ids is None:
            names = (
                self.allowed_tenants
                if self.multi_tenant
                else self.allowed_tenants | {self.tenant}
            )
            ids = {await self._resolve(item) for item in names}
            self._tenant_ids = frozenset(ids)
        return self._tenant_ids

    @staticmethod
    def _wire_nonce(nonce: str) -> str:
        # msal compares the nonce of the ID token with the SHA-256 (hex) of
        # the nonce of the flow, so that is what goes in the request
        return hashlib.sha256(nonce.encode("ascii")).hexdigest()

    def _issuer_matches(self, issuer: object) -> bool:
        # `common` publishes a template, a named tenant its id (the domain
        # is not in it)
        if self.multi_tenant or _GUID.match(self.tenant) is None:
            if self.multi_tenant:
                return issuer == self.issuer
            return (
                isinstance(issuer, str)
                and issuer.startswith(f"{LOGIN}/")
                and issuer.endswith("/v2.0")
                and _GUID.match(issuer[len(LOGIN) + 1 : -len("/v2.0")])
                is not None
            )
        return issuer == self.issuer

    def _issuers(self, document: Mapping[str, Any]) -> list[str]:
        ids = self._tenant_ids or frozenset()
        return [f"{LOGIN}/{item}/v2.0" for item in sorted(ids)]

    # -- the exchange: msal ---------------------------------------------------------

    def _msal_http(self) -> Any:
        """The HTTP client msal uses (None: its own)."""
        return None

    def _exchange_with_library(self, proof: OAuthProof) -> str:
        try:
            import msal
        except ModuleNotFoundError as error:
            raise missing(error, extra="auth-entra", package="msal") from error
        client = msal.ConfidentialClientApplication(
            self.client_id,
            client_credential=self._client_secret,
            authority=f"{LOGIN}/{self.tenant}",
            http_client=self._msal_http(),
            instance_discovery=False,
        )
        # the state was checked by the service before; msal wants the same
        # value on both sides of its own check
        flow = {
            "state": _STATE,
            "redirect_uri": proof.redirect_uri,
            "code_verifier": proof.code_verifier,
            "nonce": proof.nonce,
            "scope": list(self.scopes),
        }
        try:
            result = client.acquire_token_by_auth_code_flow(
                flow, {"code": proof.code, "state": _STATE}
            )
        except (ValueError, RuntimeError, KeyError, TypeError) as error:
            # msal raises its own checks as these (a wrong nonce, a token
            # without a sub); its text holds the nonce values, so only the
            # class name goes on
            raise OAuthError(
                PROVIDER_ERROR,
                f"the token request failed ({type(error).__name__})",
                hint=PROVIDER_HINT,
            ) from error
        if "error" in result:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the token request failed: {result['error']}",
                hint=PROVIDER_HINT,
            )
        id_token = result.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OAuthError(
                PROVIDER_ERROR,
                "the answer has no id_token",
                hint=PROVIDER_HINT,
            )
        return id_token

    async def _exchange(self, proof: OAuthProof) -> str:
        return await asyncio.to_thread(self._exchange_with_library, proof)

    # -- the checks -----------------------------------------------------------------

    async def _decode(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        document = await self.metadata()
        allowed = await self._allowed_ids(document)
        claims = await super()._decode(id_token, proof)
        tid = claims.get("tid")
        if not isinstance(tid, str) or tid.lower() not in allowed:
            raise OAuthError(
                ACCESS_DENIED,
                "the account is not of an allowed tenant",
                hint=PROVIDER_HINT,
            )
        return claims
