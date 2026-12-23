"""
GitHub (an OAuth app, not OpenID Connect). Rules from the GitHub docs:

- https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps
  (authorize and token URLs, `state`, PKCE with S256 only, `Accept:
  application/json` for a JSON answer)
- https://docs.github.com/en/rest/users/emails (`GET /user/emails` needs the
  scope `user:email`, the items have `email`, `primary`, `verified`)
- https://docs.github.com/en/rest/users/users#get-the-authenticated-user
  (`id` is the stable number, `login` can change, `email` is only the
  public one)

The person is known by the numeric `id`, never by the login or the e-mail.
Only the primary address that GitHub has verified counts as an e-mail.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any, ClassVar, cast
from urllib.parse import urlencode

import httpx2
from authlib.integrations.base_client.errors import OAuthError as AuthlibError
from authlib.integrations.httpx_client import AsyncOAuth2Client

from beanie.auth._social import ProviderIdentity, check_link_by_email
from beanie.auth.oauth._codes import PROVIDER_ERROR
from beanie.auth.oauth._flow import (
    AuthorizationRequest,
    OAuthProof,
    code_challenge,
    random_secret,
)
from beanie.auth.oauth._oidc import (
    RESERVED,
    TIMEOUT,
    check_name,
)
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import OAuthError, OAuthSetupError

AUTHORIZE = "https://github.com/login/oauth/authorize"
TOKEN = "https://github.com/login/oauth/access_token"
API = "https://api.github.com"
API_VERSION = "2026-03-10"  # the version the docs pages name


class GitHub:
    """
    Sign in with GitHub.

    ```python
    GitHub(client_id="...", client_secret="...")
    ```
    """

    redirect: ClassVar[bool] = True
    logout: ClassVar[bool] = False

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        name: str = "github",
        scopes: Sequence[str] = ("read:user", "user:email"),
        extra_params: Mapping[str, str] | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
    ) -> None:
        self.name = check_name(name)
        self.link_by_email = check_link_by_email(link_by_email)
        if not client_id or not client_secret:
            raise OAuthSetupError(
                "client_id and client_secret are required",
                hint="Pass non-empty client_id and client_secret from your GitHub OAuth app.",
            )
        extra = dict(extra_params or {})
        clash = sorted(RESERVED & extra.keys())
        if clash:
            raise OAuthSetupError(
                "extra_params cannot set " + ", ".join(clash) + ": the "
                "library sets them, they protect the login",
                hint="Remove reserved OAuth parameters from extra_params.",
            )
        self.client_id = client_id
        self._client_secret = client_secret
        self.scopes = tuple(scopes)
        self.extra_params = extra
        self._transport = cast("httpx2.AsyncBaseTransport | None", transport)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r})"

    async def start(self, redirect_uri: str) -> AuthorizationRequest:
        state = random_secret()
        verifier = random_secret(48)
        query = {
            **self.extra_params,
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }
        # GitHub has no nonce (it is not OpenID Connect): the field is filled
        # so the cookie has the same shape for every provider
        return AuthorizationRequest(
            f"{AUTHORIZE}?{urlencode(query)}", state, random_secret(), verifier
        )

    async def _token(self, proof: OAuthProof) -> str:
        client = cast(
            AbstractAsyncContextManager[AsyncOAuth2Client],
            AsyncOAuth2Client(
                client_id=self.client_id,
                client_secret=self._client_secret,
                token_endpoint_auth_method="client_secret_post",
                transport=self._transport,
                timeout=TIMEOUT,
                follow_redirects=False,
            ),
        )
        try:
            async with client as oauth_client:
                try:
                    token = await oauth_client.fetch_token(
                        TOKEN,
                        grant_type="authorization_code",
                        code=proof.code,
                        redirect_uri=proof.redirect_uri,
                        code_verifier=proof.code_verifier,
                        headers={"Accept": "application/json"},
                    )
                except ValueError:
                    raise OAuthError(
                        PROVIDER_ERROR,
                        "the token request failed: GitHub must return a JSON "
                        "object with valid token fields",
                        hint="Check the client id and client secret of the "
                        "GitHub OAuth app, and that github.com is reachable "
                        "from this server without a proxy that rewrites replies.",
                    ) from None
        except (AuthlibError, httpx2.HTTPError) as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the token request failed: {error}",
                hint="Check GitHub availability, network connectivity, and OAuth app credentials.",
            ) from error
        access = token.get("access_token")
        if not isinstance(access, str) or not access:
            raise OAuthError(
                PROVIDER_ERROR,
                "the answer has no access_token",
                hint="Verify the authorization code is valid and GitHub returned an access_token.",
            )
        return access

    async def _api(self, token: str, path: str) -> Any:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "beanie-auth",
        }
        try:
            async with httpx2.AsyncClient(
                transport=self._transport,
                timeout=TIMEOUT,
                follow_redirects=False,
            ) as http:
                response = await http.get(f"{API}{path}", headers=headers)
        except httpx2.HTTPError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"GET {path} failed: {error}",
                hint="Check GitHub API availability and network connectivity.",
            ) from error
        if response.status_code != 200:
            raise OAuthError(
                PROVIDER_ERROR,
                f"GET {path} answered with HTTP {response.status_code}",
                hint="Check GitHub API availability and that the OAuth token has the required scopes.",
            )
        try:
            return response.json()
        except ValueError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"GET {path} is not JSON",
                hint="Check that the GitHub API endpoint returned a valid JSON payload.",
            ) from error

    @staticmethod
    def _verified_primary(emails: Any) -> str | None:
        if not isinstance(emails, list):
            raise OAuthError(
                PROVIDER_ERROR,
                "the e-mail list is not a list",
                hint="Check that GitHub /user/emails returned a JSON list of email objects.",
            )
        for item in emails:
            if (
                isinstance(item, dict)
                and item.get("primary") is True
                and item.get("verified") is True
                and isinstance(item.get("email"), str)
            ):
                return str(item["email"])
        return None

    async def identify(self, proof: OAuthProof) -> ProviderIdentity:
        """Who GitHub says this is. Raises `OAuthError` if anything is off."""
        token = await self._token(proof)
        user = await self._api(token, "/user")
        if not isinstance(user, dict) or not isinstance(user.get("id"), int):
            raise OAuthError(
                PROVIDER_ERROR,
                "the user has no numeric id",
                hint="Check that GitHub /user returned a user object with an integer id.",
            )
        email = None
        if "user:email" in self.scopes:
            email = self._verified_primary(
                await self._api(token, "/user/emails")
            )
        name = user.get("name")
        login = user.get("login")
        profile = {
            key: value
            for key, value in (("name", name), ("login", login))
            if isinstance(value, str)
        }
        return ProviderIdentity(
            provider=self.name,
            subject=str(user["id"]),
            email=email,
            email_verified=email is not None,
            name=name if isinstance(name, str) else None,
            profile=profile,
        )
