"""
The login with a provider without a web framework: the redirect, the signed
cookie that holds the secrets of one login, and the checks at the callback.
The adapters (FastAPI, Starlette) only turn this into routes.

The cookie `beanie_oauth` holds the state, the nonce and the PKCE verifier of
one login, signed with the secret of `Auth`, valid for 10 minutes. It is
signed, not encrypted: it is HttpOnly and only the person's own browser holds
it. It is not single use. Replaying it needs a fresh code of the provider and
the same state, and the code works once at the provider.

A failure has one of four codes (`cancelled`, `session_expired`,
`provider_error`, `access_denied`). The reason goes to the log only.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict
from pymongo.errors import DuplicateKeyError

from beanie._net import is_loopback
from beanie._odm.database_context import Database
from beanie.auth._core import Auth, _services
from beanie.auth._core._sessions import _LoginSecondFactorRequiredError
from beanie.auth._models import User
from beanie.auth._social import Authenticator
from beanie.auth._tokens import Issued, LoginRefused
from beanie.auth._web import safe_next
from beanie.auth._wire_names import CookieName
from beanie.auth.oauth._codes import (
    ACCESS_DENIED,
    CANCELLED,
    PROVIDER_ERROR,
    SESSION_EXPIRED,
)
from beanie.auth.oauth._flow import OAuthProof
from beanie.auth.oauth._logout import LogoutRequest
from beanie.exceptions import (
    IdentityConflictError,
    OAuthError,
    OAuthSetupError,
)
from beanie.exceptions._auth import (
    UnknownProviderError,
    _OAuthReturnPathError,
    _SignedLinkTooLongError,
)

log = logging.getLogger("beanie.auth.oauth")

COOKIE_NAME = CookieName.OAUTH.value
PURPOSE = "oauth"
TTL = timedelta(minutes=10)
JTI_MARGIN = timedelta(minutes=5)  # a used jti is kept this long after exp
LOGIN = "login"
LINK = "link"


@runtime_checkable
class BackChannelLogoutProvider(Authenticator, Protocol):
    """A provider that can read an OpenID Back-Channel Logout token (`OIDC`).
    Google and GitHub send none, so they are not one."""

    async def logout_request(self, token: str) -> LogoutRequest: ...


@dataclass(frozen=True, slots=True)
class Begun:
    """The redirect to the provider and the value of the cookie to set."""

    url: str
    cookie: str
    max_age: int


class Finished(BaseModel):
    """
    A good callback. `issued` is None when an account was linked. A frozen
    pydantic model: it is built by name, an unknown key is an error.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    user: Any
    issued: Issued | None
    next_url: str
    linked: bool
    policy: str = "web"


def _identity_login_denied() -> OAuthError:
    return OAuthError(
        ACCESS_DENIED,
        "no user may log in with this identity",
        hint="Ask the administrator to allow this account, or sign in "
        "another way.",
    )


def _check_base_url(base_url: str) -> str:
    if not base_url:
        raise OAuthSetupError(
            "base_url is required, for example "
            "OAuthService(auth, base_url='https://app.example.com'): the "
            "address the provider sends the person back to is built from it",
            hint="Pass base_url='https://app.example.com' (or http://localhost:... in development).",
        )
    parts = urlsplit(base_url)
    local = parts.scheme == "http" and is_loopback(parts.hostname)
    if parts.scheme != "https" and not local:
        raise OAuthSetupError(
            f"base_url must be an https address (http only for localhost), "
            f"not {base_url!r}",
            hint="Use an https:// URL for base_url in production, or http://localhost for local development.",
        )
    if not parts.netloc or parts.query or parts.fragment:
        raise OAuthSetupError(
            f"base_url must be an address without query or fragment, "
            f"not {base_url!r}",
            hint="Strip any query string or fragment from base_url.",
        )
    return base_url.rstrip("/")


class OAuthService:
    """
    The login with a provider for one `Auth`.

    ```python
    service = OAuthService(auth, base_url="https://app.example.com")
    begun = await service.begin("google", next_url="/orders")
    # redirect to begun.url, set the cookie begun.cookie, then at the callback:
    done = await service.finish("google", query, cookie_value)
    ```
    """

    def __init__(
        self,
        auth: Auth[Any],
        *,
        base_url: str,
        prefix: str = "/oauth",
        ttl: timedelta = TTL,
        cookie_name: str = COOKIE_NAME,
    ) -> None:
        self.auth = auth
        self.base_url = _check_base_url(base_url)
        if not prefix.startswith("/") or (
            prefix.endswith("/") and prefix != "/"
        ):
            raise OAuthSetupError(
                f"prefix must be a path that starts with / and does not end "
                f"with /, not {prefix!r}",
                hint="Use a path prefix such as '/oauth' or '/'.",
            )
        self.prefix = "" if prefix == "/" else prefix
        self.ttl = ttl
        self.cookie_name = cookie_name
        if not auth.can_sign:
            raise OAuthSetupError(
                "the login with a provider needs a secret: "
                "Auth(secrets=Secrets(current=...)) with at least 32 bytes",
                hint="Configure Auth(secrets=Secrets(current=...)) with a secret of at least 32 bytes.",
            )

    # -- providers ------------------------------------------------------------------

    @property
    def names(self) -> list[str]:
        return [
            a.name
            for a in self.auth.authenticators
            if getattr(a, "redirect", False)
        ]

    def provider(self, name: str) -> Authenticator:
        for found in self.auth.authenticators:
            if found.name == name and getattr(found, "redirect", False):
                return cast(Authenticator, found)
        raise UnknownProviderError(
            f"there is no provider {name!r}",
            hint="Register this provider in Auth(social=SocialSettings(authenticators=[...])).",
        )

    def callback_url(self, name: str) -> str:
        return f"{self.base_url}{self.prefix}/{name}/callback"

    # -- the redirect ---------------------------------------------------------------

    async def begin(
        self,
        name: str,
        *,
        next_url: str | None = None,
        link_user: User | None = None,
        policy: str = "web",
    ) -> Begun:
        """
        The redirect for a login, or, with `link_user`, for linking another
        account to the user who is signed in. `policy` is what the login
        gives at the end (a session, a token pair): it travels in the signed
        cookie, so the callback cannot be asked for another one.
        """
        if link_user is None and policy not in self.auth.policies:
            known = ", ".join(self.auth.policies)
            raise OAuthSetupError(
                f"the Auth has no policy {policy!r}, it has: {known}",
                hint="Pass a policy configured in Auth(tokens=TokenSettings(policies={...})).",
            )
        provider = self.provider(name)
        request = await provider.start(self.callback_url(name))
        data: dict[str, Any] = {
            "s": request.state,
            "n": request.nonce,
            "v": request.code_verifier,
            "x": safe_next(next_url),
            "m": LINK if link_user is not None else LOGIN,
            "p": "" if link_user is not None else policy,
        }
        if link_user is not None:
            data["u"] = str(link_user.id)
        try:
            cookie = self.auth.issue_state(
                PURPOSE, name, ttl=self.ttl, data=data
            )
        except _SignedLinkTooLongError:
            if data["x"] == "/":
                raise
            # Diagnose an input error only if the provider state fits by itself.
            self.auth.issue_state(
                PURPOSE, name, ttl=self.ttl, data={**data, "x": "/"}
            )
            raise _OAuthReturnPathError(
                "the OAuth return path is too long for the signed state cookie",
                hint="Shorten the return path and try again.",
            ) from None
        return Begun(request.url, cookie, int(self.ttl.total_seconds()))

    # -- the callback ---------------------------------------------------------------

    def _read(self, name: str, cookie: str | None) -> dict[str, Any]:
        found = self.auth.read_state(cookie, PURPOSE) if cookie else None
        if found is None or found[0] != name:
            raise OAuthError(
                SESSION_EXPIRED,
                "no valid cookie for this login",
                hint="Start the login flow again so a fresh OAuth state cookie is issued.",
            )
        data = found[1]
        for key in ("s", "n", "v", "x", "m", "p"):
            if not isinstance(data.get(key), str):
                raise OAuthError(
                    SESSION_EXPIRED,
                    "the cookie is incomplete",
                    hint="Start the login flow again so a fresh OAuth state cookie is issued.",
                )
        return data

    def policy_of(self, name: str, cookie: str | None) -> str | None:
        """
        The policy a login was started with, from a valid cookie only, so an
        adapter knows whether to answer a failure with a page or with JSON.
        """
        found = self.auth.read_state(cookie, PURPOSE) if cookie else None
        if found is None or found[0] != name:
            return None
        policy = found[1].get("p")
        return policy if isinstance(policy, str) and policy else None

    async def finish(
        self,
        name: str,
        query: Mapping[str, str],
        cookie: str | None,
        *,
        link_user: User | None = None,
        user_agent: str | None = None,
        address: str | None = None,
    ) -> Finished:
        """
        The checks of the callback and the result. Raises `OAuthError` with
        one of the four codes. In link mode an account of another user
        raises `IdentityConflictError`.
        """
        provider = self.provider(name)
        data = self._read(name, cookie)
        state = query.get("state", "")
        if not hmac.compare_digest(state.encode(), data["s"].encode()):
            raise OAuthError(
                SESSION_EXPIRED,
                "the state does not match",
                hint="Start the login flow again from this browser session.",
            )
        linking = data["m"] == LINK
        if linking:
            expected = data.get("u")
            if link_user is None or str(link_user.id) != expected:
                raise OAuthError(
                    SESSION_EXPIRED,
                    "the signed in user is not the one who began",
                    hint="Sign in as the same user who started linking and retry.",
                )
        elif link_user is not None:
            raise OAuthError(
                SESSION_EXPIRED,
                "this cookie is for a login",
                hint="Start an account link flow with begin(..., link_user=user) instead of a login flow.",
            )
        failure = query.get("error")
        if failure is not None:
            log.info(
                "provider %s answered with error=%r (%r)",
                name,
                failure,
                query.get("error_description", ""),
            )
            # OpenID Connect Core 3.1.2.6: access_denied is the person saying no
            code = CANCELLED if failure == "access_denied" else PROVIDER_ERROR
            raise OAuthError(
                code,
                f"the provider answered {failure!r}",
                hint="Try to sign in again, or check the provider configuration.",
            )
        code_value = query.get("code")
        if not code_value:
            raise OAuthError(
                PROVIDER_ERROR,
                "the callback has no code",
                hint="Verify the provider redirects back to the callback URL with a code parameter.",
            )
        proof = OAuthProof(
            code=code_value,
            redirect_uri=self.callback_url(name),
            nonce=data["n"],
            code_verifier=data["v"],
        )
        identity = await provider.identify(proof)
        if identity is None:
            raise _identity_login_denied()
        if link_user is not None:
            await self.auth.link_account(link_user, identity)
            return Finished(
                user=link_user,
                issued=None,
                next_url=data["x"],
                linked=True,
                policy=data["p"],
            )
        try:
            user = await _services.resolve_identity_unsynced(
                self.auth, identity
            )
        except IdentityConflictError as error:
            raise OAuthError(
                ACCESS_DENIED,
                str(error),
                hint="Verify the existing account's email address before linking, or sign in with your password.",
            ) from error
        if user is None:
            raise OAuthError(
                ACCESS_DENIED,
                "no user may log in with this identity",
                hint=(
                    "A person who has no account here is refused by default. "
                    "To let a provider make accounts, pass "
                    "Auth(..., social=SocialSettings(link_policy=LinkPolicy(create=True))); "
                    "to link by a verified e-mail, pass link_by_email=True."
                ),
            )
        second = await _services.provider_second_factor(
            self.auth, provider, user, identity, data["p"]
        )
        try:
            issued = await self.auth.login(
                user,
                policy=data["p"],
                user_agent=user_agent,
                address=address,
                second_factor=second,
                provider=identity.provider,
                provider_sid=identity.sid,
            )
        except _LoginSecondFactorRequiredError as error:
            if error._from_on_login:
                raise
            # a browser return has no place for the code: refused, not a 500
            raise OAuthError(
                ACCESS_DENIED,
                "this person has a second factor and this provider login "
                "did not satisfy it",
                hint="Sign in with the password and the code of the "
                "authenticator app.",
            ) from error
        if isinstance(issued, LoginRefused):
            raise _identity_login_denied()
        await _services.sync_roles_after_login(
            self.auth, user, identity, issued
        )
        return Finished(
            user=user,
            issued=issued,
            next_url=data["x"],
            linked=False,
            policy=data["p"],
        )

    async def backchannel_logout(self, name: str, token: str) -> int:
        """
        The provider says a session of a person ended (OpenID Connect
        Back-Channel Logout 1.0). The token is checked like an id_token and
        then by its own rules, and works once (`Auth(social=SocialSettings(logout_jti_model=...))`).
        Revokes stored credentials, including refresh tokens, for the login
        named by `sid` or, with `sub` alone, for the person at this provider.
        With `Auth(tokens=TokenSettings(jwt_revoked_model=...))` every JWT
        access token of that login (or of every login of the person at this
        provider) stops as well, and a separate login stays; without the deny
        list a JWT works until its own end.
        An unknown person or session gives zero. Returns the number of token
        rows newly revoked. Raises `OAuthError` for a token that is not
        acceptable and `UnknownProviderError` for a provider without it.
        """
        provider = self.provider(name)
        store = self.auth.logout_jti_model
        if (
            not getattr(provider, "logout", False)
            or not isinstance(provider, BackChannelLogoutProvider)
            or store is None
        ):
            raise UnknownProviderError(
                f"the provider {name!r} has no back-channel logout",
                hint="Use an OIDC provider with logout=True and configure SocialSettings(logout_jti_model=...).",
            )
        request = await provider.logout_request(token)
        key = f"{name}:{request.jti}"
        with Database(_services.pinned_database(self.auth)):
            used = await store.find_one({"jti": key}) is not None
        ended = 0
        if not used:
            ended = await self._end_logins(name, request)
            # The token is used up after the logins ended, so a provider
            # that sends it again after a storage failure is not refused
            # (ending is safe to repeat). Two copies at the same moment both
            # end the logins and one of them is refused.
            expires = datetime.fromtimestamp(request.expires_at, UTC)
            try:
                with Database(_services.pinned_database(self.auth)):
                    await store(
                        jti=key, expires_at=expires + JTI_MARGIN
                    ).insert()
            except DuplicateKeyError:
                used = True
        if used:
            raise OAuthError(
                PROVIDER_ERROR,
                "this logout token was used before",
                hint="Each back-channel logout token jti may only be processed once.",
            )
        return ended

    async def _end_logins(self, name: str, request: LogoutRequest) -> int:
        if request.sid is not None:
            return await _services.end_provider_logins(
                self.auth, {"provider": name, "provider_sid": request.sid}
            )
        with Database(_services.pinned_database(self.auth)):
            account = await self.auth.social_model.find_one(
                {"provider": name, "subject": request.subject}
            )
        if account is None:
            return 0
        return await _services.end_provider_logins(
            self.auth, {"provider": name, "user_id": account.user_id}
        )

    async def unlink(self, name: str, user: User) -> bool:
        """Remove a linked provider account. Refused if it is the last way in."""
        self.provider(name)
        return await self.auth.unlink_account(user, name)
