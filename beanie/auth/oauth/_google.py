"""
Google. Rules from
https://developers.google.com/identity/openid-connect/openid-connect :
the discovery document is at accounts.google.com, the ID token `iss` is
`https://accounts.google.com` or `accounts.google.com`, `sub` is the key of
the person (never the e-mail), `email_verified` is in the token.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from beanie.auth.oauth._oidc import OIDC
from beanie.auth.transport import AsyncTransport

DISCOVERY = "https://accounts.google.com/.well-known/openid-configuration"


class Google(OIDC):
    """
    Sign in with Google.

    ```python
    Google(client_id="...apps.googleusercontent.com", client_secret="...")
    ```
    """

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        name: str = "google",
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        super().__init__(
            name,
            discovery_url=DISCOVERY,
            client_id=client_id,
            client_secret=client_secret,
            scopes=scopes,
            extra_params=extra_params,
            link_by_email=link_by_email,
            transport=transport,
        )

    def _issuers(self, document: Mapping[str, Any]) -> list[str]:
        # the Google page lists both spellings
        return [document["issuer"], "accounts.google.com"]
