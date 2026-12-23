"""
Keycloak. The ID token is checked by the OIDC base class (joserfc, the keys
of the realm from the discovery document), the same path as Entra. The preset
only fixes the issuer `{url}/realms/{realm}`. Needs the extra
`beanie[auth-keycloak]` for the OAuth client (authlib, httpx).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from beanie.auth.oauth._extras import SETUP_HINT
from beanie.auth.oauth._oidc import OIDC
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import OAuthSetupError


class Keycloak(OIDC):
    """
    Sign in with a Keycloak realm.

    ```python
    Keycloak(url="https://sso.example.com", realm="staff",
             client_id="...", client_secret="...")
    ```
    """

    def __init__(
        self,
        *,
        url: str,
        realm: str,
        client_id: str,
        client_secret: str,
        name: str = "keycloak",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        if not isinstance(realm, str) or not realm or "/" in realm:
            raise OAuthSetupError(
                f"realm is the name of the realm, not {realm!r}",
                hint=SETUP_HINT,
            )
        if not isinstance(url, str) or not url.startswith("https://"):
            raise OAuthSetupError(
                "url is the address of the Keycloak server, such as "
                f"'https://sso.example.com', not {url!r}",
                hint=SETUP_HINT,
            )
        self.url = url.rstrip("/")
        self.realm = realm
        issuer = f"{self.url}/realms/{realm}"
        super().__init__(
            name,
            discovery_url=f"{issuer}/.well-known/openid-configuration",
            issuer=issuer,
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            extra_params=extra_params,
            link_by_email=link_by_email,
            transport=transport,
        )
