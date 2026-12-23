"""
The generic OpenID Connect provider (authorization code flow with PKCE).

Rules followed: OpenID Connect Discovery 1.0 sections 3 and 4, OpenID Connect
Core 1.0 sections 2 and 3.1.3.7 (ID token), RFC 7636 (PKCE), RFC 8725 (only
asymmetric algorithms from a fixed list, never `none`). Needs the extra
`beanie[auth-oauth]`.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from base64 import b64encode
from collections.abc import Callable, Mapping, Sequence
from typing import Any, ClassVar, cast
from urllib.parse import quote_plus, urlencode

import httpx2
from joserfc import jws
from joserfc.errors import JoseError
from joserfc.jwk import KeySet, KeySetSerialization

from beanie.auth._jose_claims import claims_registry
from beanie.auth._jose_header import header_refusal, parse_header
from beanie.auth._json_text import json_object, loads_utf8
from beanie.auth._permissions import Role
from beanie.auth._provider_fetch import fetch_object
from beanie.auth._social import (
    ProviderIdentity,
    check_group_roles,
    check_link_by_email,
    read_group_roles,
)
from beanie.auth.oauth._assurance import Assurance, check, request_params
from beanie.auth.oauth._codes import ACCESS_DENIED, PROVIDER_ERROR
from beanie.auth.oauth._flow import (
    AuthorizationRequest,
    OAuthProof,
    code_challenge,
    random_secret,
)
from beanie.auth.oauth._logout import (
    LogoutRequest,
    LogoutTokenError,
    read_claims,
)
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import OAuthError, OAuthSetupError
from beanie.exceptions._auth import _ProviderFetchError

NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")
# fixed by us, never by the token or the provider (RFC 8725 section 3.1)
ALGORITHMS = ("RS256", "PS256", "ES256", "EdDSA")
RESERVED = frozenset(
    {
        "response_type",
        "client_id",
        "redirect_uri",
        "scope",
        "state",
        "nonce",
        "code_challenge",
        "code_challenge_method",
    }
)
PROFILE_CLAIMS = ("name", "given_name", "family_name", "picture")
TIMEOUT = 10.0

MAX_BODY = 1_000_000  # bytes of a discovery or JWKS answer
TOTAL_TIMEOUT = 30.0  # seconds for one whole request, however slowly it comes
_ERROR_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
METADATA_TTL = 3600.0
_DISCOVERY_RETRY_PAUSE = 5.0
JWKS_REFRESH_PAUSE = 60.0  # seconds between refreshes forced by a new kid
LEEWAY = 60  # seconds of clock difference we accept
# A logout token lives for minutes. The replay row of its jti is kept until
# it ends, so a token that ends later than this is refused.
MAX_LOGOUT_LIFETIME = 86_400  # seconds
MAX_SUBJECT = 255  # Core section 2
MAX_LOGOUT_TOKEN = 16_384  # characters of a logout token


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise OAuthSetupError(
            "the name of a provider is 1 to 40 characters: a lower case "
            f"letter, then lower case letters, digits, - or _, not {name!r}",
            hint="Use a lowercase provider name starting with a letter, such as 'keycloak'.",
        )
    return name


def check_https(url: str, what: str) -> str:
    if not url.startswith("https://"):
        raise OAuthSetupError(
            f"{what} must be an https address, not {url!r}",
            hint=f"Pass an https:// URL for {what}.",
        )
    return url


def _error_code(body: bytes) -> str:
    """
    What to add to the message of a refused request: the `error` code of the
    answer (RFC 6749 section 5.2, `invalid_grant` and the like), read from the
    start of its body, and only when it is a short plain code. Never the
    description or anything else the provider wrote.
    """
    try:
        found = loads_utf8(body)
    except ValueError:
        return ""
    code = found.get("error") if isinstance(found, dict) else None
    if isinstance(code, str) and _ERROR_CODE.fullmatch(code):
        return f" ({code})"
    return ""


class OIDC:
    """
    A provider that publishes a discovery document.

    ```python
    OIDC("keycloak",
         discovery_url="https://sso.example.com/realms/x/.well-known/openid-configuration",
         client_id="...", client_secret="...")
    ```

    The name is used in the routes and stored as `SocialAccount.provider`:
    never rename it after launch.
    """

    redirect: ClassVar[bool] = True
    logout: ClassVar[bool] = True

    def __init__(
        self,
        name: str,
        *,
        discovery_url: str,
        client_id: str,
        client_secret: str,
        issuer: str | None = None,
        scopes: Sequence[str] = ("openid", "email", "profile"),
        extra_params: Mapping[str, str] | None = None,
        group_roles: Mapping[str, Role] | None = None,
        groups_claim: str | None = None,
        keep_last_administrator: bool = False,
        assurance: Assurance | None = None,
        link_by_email: bool | None = None,
        transport: AsyncTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        total_timeout: float = TOTAL_TIMEOUT,
    ) -> None:
        self.name = check_name(name)
        self.link_by_email = check_link_by_email(link_by_email)
        if not isinstance(keep_last_administrator, bool):
            raise OAuthSetupError(
                "keep_last_administrator must be True or False, not "
                f"{keep_last_administrator!r}",
                hint="Pass keep_last_administrator=True or keep_last_administrator=False.",
            )
        if group_roles is None and groups_claim is not None:
            raise OAuthSetupError(
                "groups_claim needs group_roles, the map of group to role",
                hint='Pass group_roles={"admins": "admin"} together with groups_claim, or omit groups_claim.',
            )
        if group_roles is None and keep_last_administrator:
            raise OAuthSetupError(
                "keep_last_administrator needs group_roles, the map of group to role",
                hint='Pass group_roles={"admins": ADMINISTRATOR} together with keep_last_administrator=True, or omit keep_last_administrator.',
            )
        resolved_claim = groups_claim if groups_claim is not None else "groups"
        self.group_roles = (
            check_group_roles(group_roles, resolved_claim)
            if group_roles is not None
            else None
        )
        self.groups_claim = resolved_claim
        self.keep_last_administrator = keep_last_administrator
        self.discovery_url = check_https(discovery_url, "the discovery_url")
        if not client_id or not client_secret:
            raise OAuthSetupError(
                "client_id and client_secret are required",
                hint="Pass non-empty client_id and client_secret from your OIDC provider.",
            )
        if isinstance(scopes, str):
            scopes = scopes.split()  # "openid email", not letters
        suffix = "/.well-known/openid-configuration"
        if issuer is None:
            if not self.discovery_url.endswith(suffix):
                raise OAuthSetupError(
                    "the discovery_url does not end with "
                    f"{suffix}, so the issuer cannot be read from it: give "
                    "issuer=... (the `iss` of the provider)",
                    hint="Pass issuer='https://...' explicitly when discovery_url uses a custom path.",
                )
            issuer = self.discovery_url[: -len(suffix)]
        self.issuer = check_https(issuer, "the issuer")
        if "openid" not in scopes:
            raise OAuthSetupError(
                "the scopes of an OIDC provider need 'openid'",
                hint="Include 'openid' in scopes, for example scopes=('openid', 'email', 'profile').",
            )
        extra = dict(extra_params or {})
        clash = sorted(RESERVED & extra.keys())
        if clash:
            raise OAuthSetupError(
                "extra_params cannot set " + ", ".join(clash) + ": the "
                "library sets them, they protect the login",
                hint="Remove reserved OAuth/OIDC parameters from extra_params.",
            )
        self.client_id = client_id
        self._client_secret = client_secret
        self.scopes = tuple(scopes)
        self.extra_params = extra
        self._transport = cast("httpx2.AsyncBaseTransport | None", transport)
        # how strongly the provider must have proved the person
        if assurance is not None and not isinstance(assurance, Assurance):
            raise OAuthSetupError(
                "assurance is an Assurance(factors=..., max_age=...)",
                hint="Pass an Assurance(factors=..., max_age=...) instance or None.",
            )
        if (
            isinstance(total_timeout, bool)
            or not isinstance(total_timeout, (int, float))
            or not math.isfinite(total_timeout)
            or total_timeout <= 0
        ):
            raise OAuthSetupError(
                "total_timeout must be a finite number of seconds above zero",
                hint="Pass a positive total_timeout in seconds, for example 'total_timeout=30.0'.",
            )
        self.assurance = assurance
        self._clock = clock
        self._total_timeout = float(total_timeout)
        self._metadata: dict[str, Any] | None = None
        self._metadata_at = 0.0
        self._metadata_lock = asyncio.Lock()
        self._metadata_failure: tuple[float, str] | None = None
        self._keys: KeySet | None = None
        self._keys_at = 0.0
        self._keys_lock = asyncio.Lock()
        self._keys_failure: tuple[float, str] | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name!r})"

    # -- fetching ---------------------------------------------------------------------

    async def _get_json(self, url: str, what: str) -> dict[str, Any]:
        return await self._request_json("GET", url, what)

    async def _request_json(
        self,
        method: str,
        url: str,
        what: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """
        One request through the bounded fetch every provider request shares
        (the answer read in pieces up to `MAX_BODY`), its refusal told with
        the subject `what`.
        """
        try:
            fetched = await fetch_object(
                url,
                method=method,
                data=data,
                headers=headers,
                transport=self._transport,
                total_timeout=self._total_timeout,
                request_timeout=TIMEOUT,
                max_bytes=MAX_BODY,
            )
        except _ProviderFetchError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"{what} {error.message}" + _error_code(error.error_body),
                hint=error.beanie_hint,
            ) from error
        return fetched.body

    async def metadata(self) -> dict[str, Any]:
        """The discovery document, checked, kept for an hour."""
        async with self._metadata_lock:
            now = self._clock()
            if (
                self._metadata is not None
                and now - self._metadata_at < METADATA_TTL
            ):
                return self._metadata
            if self._metadata_failure is not None:
                retry_at, reason = self._metadata_failure
                if now < retry_at:
                    raise OAuthError(
                        PROVIDER_ERROR,
                        reason,
                        hint=f"Check that {self.discovery_url} answers with "
                        "the discovery document of the provider. Beanie asks "
                        "again after a short pause.",
                    )
            try:
                document = await self._fetch_metadata()
            except OAuthError as error:
                self._metadata_failure = (
                    self._clock() + _DISCOVERY_RETRY_PAUSE,
                    error.reason,
                )
                raise
            self._metadata = document
            self._metadata_at = now
            self._metadata_failure = None
            return document

    async def _fetch_metadata(self) -> dict[str, Any]:
        document = await self._get_json(
            self.discovery_url, "the discovery document"
        )
        # always against the configured issuer, never against the document
        if not self._issuer_matches(document.get("issuer")):
            raise OAuthError(
                PROVIDER_ERROR,
                "the issuer of the discovery document is "
                f"{document.get('issuer')!r}, expected {self.issuer!r}",
                hint="Check that discovery_url and issuer match the provider's published issuer.",
            )
        for field in (
            "issuer",
            "authorization_endpoint",
            "token_endpoint",
            "jwks_uri",
        ):
            value = document.get(field)
            if not isinstance(value, str) or not value.startswith("https://"):
                raise OAuthError(
                    PROVIDER_ERROR,
                    f"the discovery document has no https {field}",
                    hint=f"Check that the provider's discovery document publishes an https {field}.",
                )
        return document

    @staticmethod
    def _wire_nonce(nonce: str) -> str:
        """The nonce as the provider sees it (a library may want it changed)."""
        return nonce

    def _issuer_matches(self, issuer: object) -> bool:
        """Is this the issuer the discovery document must have?"""
        return issuer == self.issuer

    async def _key_set(self, *, refresh: bool = False) -> KeySet:
        async with self._keys_lock:
            now = self._clock()
            if (
                self._keys is not None
                and not refresh
                and now - self._keys_at < METADATA_TTL
            ):
                return self._keys
            if (
                refresh
                and self._keys is not None
                and now - self._keys_at < JWKS_REFRESH_PAUSE
            ):
                return (
                    self._keys
                )  # a flood of unknown kid values must not flood the provider
            if self._keys_failure is not None:
                retry_at, reason = self._keys_failure
                if now < retry_at:
                    raise OAuthError(
                        PROVIDER_ERROR,
                        reason,
                        hint="Check that the provider's jwks_uri answers with "
                        "a valid key set. Beanie asks again after a short pause.",
                    )
            document = await self.metadata()
            try:
                body = await self._get_json(
                    document["jwks_uri"], "the key set"
                )
                self._keys = KeySet.import_key_set(
                    cast(KeySetSerialization, body)
                )
            except OAuthError as error:
                self._keys_failure = (
                    self._clock() + _DISCOVERY_RETRY_PAUSE,
                    error.reason,
                )
                raise
            except (JoseError, ValueError, KeyError, TypeError) as error:
                reason = f"the key set is not valid: {error}"
                self._keys_failure = (
                    self._clock() + _DISCOVERY_RETRY_PAUSE,
                    reason,
                )
                raise OAuthError(
                    PROVIDER_ERROR,
                    reason,
                    hint="Check that the provider's jwks_uri returns a valid RFC 7517 JWKS document.",
                ) from error
            self._keys_at = now
            self._keys_failure = None
            return self._keys

    # -- the redirect -----------------------------------------------------------------

    async def start(self, redirect_uri: str) -> AuthorizationRequest:
        document = await self.metadata()
        state = random_secret()
        nonce = random_secret()
        verifier = random_secret(48)
        query = {
            **self.extra_params,
            **(request_params(self.assurance) if self.assurance else {}),
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
            "nonce": self._wire_nonce(nonce),
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }
        url = f"{document['authorization_endpoint']}?{urlencode(query)}"
        return AuthorizationRequest(url, state, nonce, verifier)

    # -- the callback -----------------------------------------------------------------

    async def _exchange(self, proof: OAuthProof) -> str:
        """The code for tokens: the ID token text."""
        document = await self.metadata()
        form = {
            "grant_type": "authorization_code",
            "code": proof.code,
            "redirect_uri": proof.redirect_uri,
            "code_verifier": proof.code_verifier,
        }
        headers = {"Accept": "application/json"}
        if self._auth_method(document) == "client_secret_basic":
            # RFC 6749 section 2.3.1: form-encode each part before Basic.
            try:
                client_id = quote_plus(self.client_id)
                client_secret = quote_plus(self._client_secret)
            except UnicodeEncodeError as error:
                raise OAuthError(
                    PROVIDER_ERROR,
                    "the client id or secret has a character that Basic "
                    "authentication cannot carry",
                    hint="Use valid Unicode characters in client_id and client_secret.",
                ) from error
            pair = f"{client_id}:{client_secret}".encode("ascii")
            headers["Authorization"] = "Basic " + b64encode(pair).decode(
                "ascii"
            )
        else:
            form["client_id"] = self.client_id
            form["client_secret"] = self._client_secret
        try:
            token = await self._request_json(
                "POST",
                document["token_endpoint"],
                "the token request",
                data=form,
                headers=headers,
            )
        except OAuthError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the token request failed: {error}",
                hint=error.beanie_hint,
            ) from error
        id_token = token.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OAuthError(
                PROVIDER_ERROR,
                "the answer has no id_token",
                hint="Include the openid scope and check that the provider returns an id_token.",
            )
        return id_token

    def _issuers(self, document: Mapping[str, Any]) -> list[str]:
        """The values of `iss` we accept: the issuer of the discovery document."""
        return [document["issuer"]]

    @staticmethod
    def _auth_method(document: Mapping[str, Any]) -> str:
        """How the client proves itself at the token endpoint (Discovery section 3)."""
        offered = document.get("token_endpoint_auth_methods_supported")
        # absent means client_secret_basic, by the specification
        if isinstance(offered, list) and "client_secret_basic" not in offered:
            if "client_secret_post" in offered:
                return "client_secret_post"
        return "client_secret_basic"

    def _algorithms(self, document: Mapping[str, Any]) -> list[str]:
        offered = document.get("id_token_signing_alg_values_supported")
        if isinstance(offered, list):
            allowed = [a for a in ALGORITHMS if a in offered]
            if allowed:
                return allowed
        return ["RS256"]  # Discovery section 3: RS256 must be included

    async def _verify(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        claims = await self._decode(id_token, proof)
        return self._check_claims(claims)

    async def _decode(
        self, id_token: str, proof: OAuthProof
    ) -> dict[str, Any]:
        """Signature, issuer, audience, times and nonce of the ID token."""
        document = await self.metadata()
        claims = await self._signed_claims(
            id_token, self._algorithms(document), "ID token"
        )
        self._validate_claims(claims, document, proof)
        return claims

    async def _signed_claims(
        self, token: str, algorithms: Sequence[str], what: str
    ) -> dict[str, Any]:
        """
        The claims of a token whose header and signature are proven: the
        header policy, then the signature with the keys of the provider (one
        more look when a new key may have been published).
        """
        header = parse_header(token)
        refusal = (
            "the token is not three parts with a JSON object header"
            if header is None
            else header_refusal(header, algorithms)
        )
        if refusal is not None:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the {what} is not valid: {refusal}",
                hint="Try the sign-in again. If it keeps failing, check "
                "the algorithms of the provider.",
            )
        try:
            try:
                signed = jws.deserialize_compact(
                    token, await self._key_set(), algorithms=algorithms
                )
            except JoseError:
                signed = jws.deserialize_compact(
                    token,
                    await self._key_set(refresh=True),
                    algorithms=algorithms,
                )
        except JoseError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the {what} is not valid: {error}",
                hint="Try the sign-in again. If it keeps failing, check "
                "the keys of the provider.",
            ) from error
        claims = json_object(signed.payload)
        if claims is None:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the {what} is not valid: the claims are not a JSON object",
                hint="Try the sign-in again. If it keeps failing, check "
                "the provider.",
            )
        return claims

    def _validate_claims(
        self,
        claims: dict[str, Any],
        document: Mapping[str, Any],
        proof: OAuthProof,
    ) -> None:
        """iss, aud, times, sub and the nonce: always ours, whoever checked
        the signature."""
        registry = claims_registry(
            issuers=self._issuers(document),
            audience=self.client_id,
            leeway=LEEWAY,
            iat={"essential": True},
            sub={"essential": True},
            nonce={
                "essential": True,
                "value": self._wire_nonce(proof.nonce),
            },
        )
        try:
            registry.validate(claims)
        except JoseError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the ID token is not valid: {error}",
                hint="Try the sign-in again. If it keeps failing, check "
                "the client id and the issuer of the provider.",
            ) from error

    def _check_claims(self, claims: dict[str, Any]) -> dict[str, Any]:
        """What is left to check once the token itself is proven."""
        subject = claims.get("sub")
        # Core section 2: at most 255 ASCII characters, so at most 255 bytes
        if (
            not isinstance(subject, str)
            or not subject
            or len(subject.encode("utf-8")) > MAX_SUBJECT
        ):
            raise OAuthError(
                PROVIDER_ERROR,
                "the sub claim is not valid",
                hint="Check that the provider issues a non-empty string sub claim.",
            )
        audience = claims.get("aud")
        several = isinstance(audience, list) and len(audience) > 1
        # Core 3.1.3.7 steps 4 and 5: with several audiences azp must be
        # there and be us; with one audience an azp that is there must be us
        if (several or "azp" in claims) and claims.get(
            "azp"
        ) != self.client_id:
            raise OAuthError(
                PROVIDER_ERROR,
                "several audiences and a wrong azp"
                if several
                else "the azp claim is not this client",
                hint="Check that client_id matches the provider's azp claim for this application.",
            )
        if self.assurance is not None:
            reason = check(claims, self.assurance, time.time())
            if reason is not None:
                raise OAuthError(
                    ACCESS_DENIED,
                    reason,
                    hint="Sign in again with the authentication factors and recency required by Assurance.",
                )
        return claims

    def _identity(self, claims: Mapping[str, Any]) -> ProviderIdentity:
        email = claims.get("email")
        verified = claims.get("email_verified")
        # Google shows "true" as text in its own example, so accept it
        is_verified = verified is True or verified == "true"
        profile = {
            key: claims[key]
            for key in PROFILE_CLAIMS
            if isinstance(claims.get(key), str)
        }
        name = claims.get("name")
        return ProviderIdentity(
            provider=self.name,
            subject=claims["sub"],
            email=email if isinstance(email, str) and email else None,
            email_verified=is_verified
            and isinstance(email, str)
            and bool(email),
            name=name if isinstance(name, str) else None,
            profile=profile,
            role_sync=(
                read_group_roles(
                    claims,
                    self.groups_claim,
                    self.group_roles,
                    keep_last_administrator=self.keep_last_administrator,
                )
                if self.group_roles is not None
                else None
            ),
            amr=tuple(
                v for v in (claims.get("amr") or []) if isinstance(v, str)
            )
            if isinstance(claims.get("amr"), list)
            else (),
            sid=claims["sid"]
            if isinstance(claims.get("sid"), str) and claims["sid"]
            else None,
        )

    async def identify(self, proof: OAuthProof) -> ProviderIdentity:
        """Who the provider says this is. Raises `OAuthError` if anything is off."""
        id_token = await self._exchange(proof)
        claims = await self._verify(id_token, proof)
        return self._identity(claims)

    async def logout_request(self, token: str) -> LogoutRequest:
        """
        Who the provider says must be logged out (Back-Channel Logout 1.0
        section 2.6). The signature, issuer, audience and times are checked
        like for an id_token, then the claims of a logout token. Raises
        `OAuthError`. Found by the service through `BackChannelLogoutProvider`.
        """
        if len(token) > MAX_LOGOUT_TOKEN:
            raise OAuthError(
                PROVIDER_ERROR,
                "the logout token is too big",
                hint="Check that the provider sends a compact back-channel logout JWT.",
            )
        document = await self.metadata()
        claims = await self._signed_claims(
            token, self._algorithms(document), "logout token"
        )
        try:
            claims_registry(
                issuers=self._issuers(document),
                audience=self.client_id,
                leeway=LEEWAY,
                iat={"essential": True},
                jti={"essential": True},
            ).validate(claims)
        except JoseError as error:
            raise OAuthError(
                PROVIDER_ERROR,
                f"the logout token is not valid: {error}",
                hint="Check the client id and the issuer of the provider.",
            ) from error
        audience = claims.get("aud")
        if (
            isinstance(audience, list)
            and len(audience) > 1
            and claims.get("azp") != self.client_id
        ):
            raise OAuthError(
                PROVIDER_ERROR,
                "several audiences and a wrong azp",
                hint="Check that client_id matches the provider's azp claim for this application.",
            )
        if claims["exp"] > time.time() + MAX_LOGOUT_LIFETIME:
            raise OAuthError(
                PROVIDER_ERROR,
                "the logout token ends too far ahead",
                hint="Configure the provider to issue short-lived back-channel logout tokens.",
            )
        try:
            return read_claims(claims)
        except LogoutTokenError as error:
            raise OAuthError(
                PROVIDER_ERROR, str(error), hint=error.beanie_hint
            ) from error
