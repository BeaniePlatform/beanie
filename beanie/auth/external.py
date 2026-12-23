"""
Tokens of another service (Google, Auth0, Keycloak, Entra): this app is the
resource server. The signature is checked with the keys the provider
publishes at its JWKS address, then the `sub` claim is mapped to a user.

Needs the extra `beanie[auth-jwt]` (joserfc, httpx2).

Rules followed: RFC 8725 (JWT best practice: a fixed list of asymmetric
algorithms, `iss`, `aud` and `exp` always checked, no key from the token,
HMAC algorithms never), RFC 9068 (the access token profile: `typ` is required
and is `at+jwt` by default, an ID token is refused, a token with no scope
has no rights), RFC 7517 (JWKS), RFC 7519 (claims). The JWKS address is fixed in
the configuration and never taken from a token.

```python
Backend(
    BearerTransport(),
    ExternalJWTStrategy.from_url(
        "https://idp.example.com/.well-known/jwks.json",
        issuer="https://idp.example.com/",
        audience="my-api",
        user=Lookup("idp"),      # only users already linked to this provider
    ),
)
```
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import copy
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final, TypeAlias, cast

from pydantic import BaseModel, ConfigDict, model_validator

from beanie._optional import missing

try:
    import httpx2
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    from joserfc import jws
    from joserfc.errors import ExpiredTokenError, JoseError
    from joserfc.jwk import ECKey, OKPKey, RSAKey
    from joserfc.jws import JWSRegistry
    from joserfc.jwt import JWTClaimsRegistry
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-jwt") from error

from beanie._b64 import b64url_decode
from beanie._modes import Mode
from beanie._rights import Right
from beanie._time import utcnow
from beanie.auth._backends import Credential, RequestInfo
from beanie.auth._jose_claims import claims_registry
from beanie.auth._jose_header import header_refusal, normal_typ, parse_header
from beanie.auth._json_text import json_object
from beanie.auth._permissions import Role
from beanie.auth._provider_fetch import fetch_bytes, fetch_object
from beanie.auth._result import AuthResult, Identified, IdentifyReason
from beanie.auth._right_names import resolve_right
from beanie.auth._social import (
    LinkPolicy,
    ProviderIdentity,
    check_group_roles,
    read_group_roles,
)
from beanie.auth._token_limit import TokenLimit
from beanie.auth.transport import AsyncTransport
from beanie.exceptions import (
    AuthSetupError,
    IdentityConflictError,
    JWTSetupError,
    OAuthError,
    TokenError,
)
from beanie.exceptions._auth import JWKSUnavailableError, _ProviderFetchError

log = logging.getLogger("beanie.auth.external")

# fixed by us, never by the token or the provider (RFC 8725 section 3.1)
_ED25519: Final = "Ed25519"
_EDDSA: Final = "EdDSA"
_ED25519_ALIASES: Final = (_ED25519, _EDDSA)


class _OptInEdDSARegistry(JWSRegistry):
    """
    The registry for the explicit `EdDSA` opt-in. The caller asked for the
    legacy name, so joserfc's deprecation warning is not raised for it.
    Nothing global changes: only this registry knows the quiet algorithm.
    """

    quiet = copy(JWSRegistry.algorithms[_EDDSA])
    quiet.security_warning = None
    algorithms = {**JWSRegistry.algorithms, _EDDSA: quiet}


_EDDSA_REGISTRY: Final = _OptInEdDSARegistry(algorithms=[_EDDSA])
ALGORITHMS: Final = ("RS256", "PS256", "ES256", *_ED25519_ALIASES)
# what a strategy accepts when `algorithms=` is not given: one name, never a
# list the provider could widen
DEFAULT_ALGORITHMS: Final = ("RS256",)
_KEY_FOR: Final[dict[str, tuple[type, str | None]]] = {
    "RS256": (RSAKey, None),
    "PS256": (RSAKey, None),
    "ES256": (ECKey, "P-256"),
    _ED25519: (OKPKey, _ED25519),
}
MAX_TOKEN: Final = 8192
MAX_SUBJECT: Final = 255
MIN_RSA_BITS: Final = 2048
MAX_RSA_BITS: Final = 8192  # RFC 7518 section 8.6: an upper limit too
MAX_LEEWAY: Final = timedelta(minutes=5)
AnyKey: TypeAlias = RSAKey | ECKey | OKPKey


# -- the JWKS cache ---------------------------------------------------------------------


def _rsa_size_ok(jwk: Mapping[str, Any]) -> bool:
    """Whether the modulus `n` of an RSA JWK is of an accepted size."""
    modulus = jwk.get("n")
    if not isinstance(modulus, str):
        return False
    try:
        raw = b64url_decode(modulus, TokenError)
    except TokenError:
        return False
    return (
        MIN_RSA_BITS <= int.from_bytes(raw, "big").bit_length() <= MAX_RSA_BITS
    )


def _max_age(header: str | None) -> float | None:
    """The `max-age` of a Cache-Control header, in seconds, or None."""
    if not header:
        return None
    for part in header.split(","):
        name, _, value = part.strip().partition("=")
        value = value.strip()
        if name.lower() == "max-age" and value.isascii() and value.isdigit():
            return float(value)
    return None


def _parse_keys(body: Any) -> dict[str, AnyKey]:
    """
    The signing keys of a JWKS document by kid. Odd keys are skipped. A kid
    that appears twice is dropped: we cannot know which key is meant
    (RFC 7517 section 4.5).
    """
    if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
        raise JWKSUnavailableError(
            "the answer is not a JWKS document",
            hint="Verify the JWKS URL returns a JSON object with a keys list.",
        )
    found: dict[str, AnyKey] = {}
    twice: set[str] = set()
    kinds: dict[str, type[RSAKey] | type[ECKey] | type[OKPKey]] = {
        "RSA": RSAKey,
        "EC": ECKey,
        "OKP": OKPKey,
    }
    for jwk in body["keys"]:
        if not isinstance(jwk, dict):
            continue
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid:
            continue
        if kid in found:
            twice.add(kid)
            continue
        if jwk.get("use") not in (None, "sig"):
            continue
        ops = jwk.get("key_ops")
        if ops is not None and (
            not isinstance(ops, list) or "verify" not in ops
        ):
            continue
        named = jwk.get("alg")
        if named is not None and named not in ALGORITHMS:
            continue  # a key for an algorithm we do not accept
        kind = kinds.get(str(jwk.get("kty")))
        if kind is None:
            continue
        if named in _ED25519_ALIASES:
            if kind is not OKPKey or jwk.get("crv") != _ED25519:
                continue
            # joserfc compares JWK alg strings literally, while either label
            # may refer to this same Ed25519 key: the label is dropped here.
            jwk = {name: value for name, value in jwk.items() if name != "alg"}
        if kind is RSAKey and not _rsa_size_ok(jwk):
            continue  # judged before joserfc reads it: it warns on a weak key
        try:
            key = kind.import_key(jwk)
        except (JoseError, ValueError, TypeError, KeyError):
            continue
        found[kid] = key
    for kid in twice:
        found.pop(kid, None)
    if not found:
        raise JWKSUnavailableError(
            "the JWKS document has no usable signing key",
            hint="Publish at least one supported RSA, EC, or Ed25519 signing key with a unique kid in the JWKS document.",
        )
    return found


__all__ = [
    "AWSALBStrategy",
    "Create",
    "ExternalJWTStrategy",
    "JWKSCache",
    "Lookup",
]


class JWKSCache:
    """
    The keys of one provider, fetched from a fixed https address.

    - kept for the time the answer says (`Cache-Control: max-age`), inside
      `min_ttl` and `max_ttl`, or `default_ttl` when it says nothing
    - a `kid` that is not known makes one more fetch, but not more often than
      every `refresh_pause`, so a flood of made up `kid` values cannot make
      us hammer the provider
    - a known key in a fresh copy is available during a refresh. Once the
      copy expires, lookups wait for the refresh to finish
    - when the provider is down, the last good copy is used for `stale_for`
      after it expired, then the check fails closed
    - one fetch at a time, a deadline for the whole download, a size limit,
      no redirects
    """

    def __init__(
        self,
        url: str,
        *,
        transport: AsyncTransport | None = None,
        _clock: Callable[[], float] = time.monotonic,
        min_ttl: timedelta = timedelta(minutes=1),
        max_ttl: timedelta = timedelta(hours=24),
        default_ttl: timedelta = timedelta(hours=1),
        stale_for: timedelta = timedelta(hours=1),
        refresh_pause: timedelta = timedelta(minutes=1),
        timeout: float = 5.0,
        max_bytes: int = 1_000_000,
    ) -> None:
        if not url.startswith("https://"):
            raise JWTSetupError(
                f"the JWKS address must be an https address, not {url!r}",
                hint="Pass an https:// URL for the provider JWKS endpoint.",
            )
        if min_ttl > max_ttl:
            raise JWTSetupError(
                "min_ttl cannot be longer than max_ttl",
                hint="Set min_ttl <= max_ttl (for example min_ttl=timedelta(minutes=1), max_ttl=timedelta(hours=24)).",
            )
        self.url = url
        self._transport = cast("httpx2.AsyncBaseTransport | None", transport)
        self._clock = _clock
        self._min = min_ttl.total_seconds()
        self._max = max_ttl.total_seconds()
        self._default = min(
            max(default_ttl.total_seconds(), self._min), self._max
        )
        self._stale = stale_for.total_seconds()
        self._pause = refresh_pause.total_seconds()
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._keys: dict[str, AnyKey] = {}
        self._fetched_at: float | None = None
        self._expires_at = 0.0
        self._last_try: float | None = None
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"JWKSCache({self.url!r})"

    async def _fetch(
        self,
    ) -> tuple[dict[str, AnyKey], float]:
        try:
            fetched = await fetch_object(
                self.url,
                transport=self._transport,
                total_timeout=self._timeout,
                request_timeout=self._timeout,
                max_bytes=self._max_bytes,
            )
        except _ProviderFetchError as error:
            raise JWKSUnavailableError(
                f"the JWKS {error.message}", hint=error.beanie_hint
            ) from error
        header = fetched.headers.get("cache-control")
        keys = _parse_keys(fetched.body)
        wanted = _max_age(header)
        ttl = self._default if wanted is None else wanted
        return keys, min(max(ttl, self._min), self._max)

    async def _refresh(self, now: float) -> None:
        """Fetch, or fall back to the last good copy. Called under the lock."""
        self._last_try = now
        try:
            keys, ttl = await self._fetch()
        except JWKSUnavailableError as error:
            log.warning("the JWKS of %s is not available: %s", self.url, error)
            if self._stale_is_usable(self._clock()):
                return  # the last good copy, for a limited time
            raise
        self._keys = keys
        self._fetched_at = now
        self._expires_at = now + ttl

    def _have(self, now: float) -> bool:
        return self._fetched_at is not None and now < self._expires_at

    async def _key(self, kid: str) -> AnyKey | None:
        """
        The key with this `kid`, or None for an unknown `kid`. Raises
        `JWKSUnavailableError`.
        """
        if self._have(self._clock()):
            found = self._keys.get(kid)
            if found is not None:
                return found
        async with self._lock:
            now = self._clock()
            if not self._have(now):
                if not self._recently_tried(now):
                    await self._refresh(now)
                elif not self._stale_is_usable(now):
                    raise JWKSUnavailableError(
                        "the JWKS was not fetched just now",
                        retry_after=self._pause_left(now),
                        hint="Wait for the retry window and ensure the JWKS endpoint is reachable.",
                    )
            found = self._keys.get(kid)
            if found is not None:
                return found
            if self._unknown_kid_may_refresh(now):
                await self._refresh(now)
                return self._keys.get(kid)
            return None

    def _stale_is_usable(self, now: float) -> bool:
        return (
            self._fetched_at is not None
            and now < self._expires_at + self._stale
        )

    def _pause_left(self, now: float) -> float:
        """Seconds until the pause between tries is over."""
        last = now if self._last_try is None else self._last_try
        return max(0.0, last + self._pause - now)

    def _recently_tried(self, now: float) -> bool:
        return (
            self._last_try is not None and now - self._last_try < self._pause
        )

    def _unknown_kid_may_refresh(self, now: float) -> bool:
        last = self._fetched_at if self._fetched_at is not None else -1e18
        return now - last >= self._pause and not self._recently_tried(now)

    async def _refresh_on_mismatch(
        self, kid: str, failed: AnyKey
    ) -> AnyKey | None:
        """Refresh the JWKS at most once per pause when verification under a
        cached key fails (for example, after a key replacement that reused the
        same kid). Returns a different key for `kid`, or None."""
        async with self._lock:
            current = self._keys.get(kid)
            if current is not None and current is not failed:
                return current
            now = self._clock()
            if not self._unknown_kid_may_refresh(now):
                return None
            await self._refresh(now)
            refreshed = self._keys.get(kid)
            return refreshed if refreshed is not failed else None


# -- mapping a token to a user ----------------------------------------------------------


def _check_provider(provider: str) -> str:
    if not isinstance(provider, str) or not 1 <= len(provider) <= 40:
        raise JWTSetupError(
            "the provider name must be text of 1 to 40 characters",
            hint="For example, use provider='idp' or Lookup('idp').",
        )
    return provider


_MISSING: Final[object] = object()


def _check_create_group_roles(
    group_roles: Any,
    groups_claim: Any,
    keep_last_administrator: Any,
) -> None:
    if group_roles is None and groups_claim is not None:
        raise JWTSetupError(
            "groups_claim needs group_roles, the map of group to role",
            hint='Pass group_roles={"admins": ADMINISTRATOR} together with groups_claim, or omit groups_claim.',
        )
    if group_roles is None and keep_last_administrator is True:
        raise JWTSetupError(
            "keep_last_administrator needs group_roles, the map of group to role",
            hint='Pass group_roles={"admins": ADMINISTRATOR} together with keep_last_administrator=True, or omit keep_last_administrator.',
        )
    if group_roles is not None:
        check_group_roles(
            group_roles,
            groups_claim if groups_claim is not None else "groups",
            error_cls=JWTSetupError,
        )


def _bind_provider(data: dict[str, Any], provider: Any) -> None:
    if provider is not _MISSING:
        data["provider"] = provider
    if "provider" in data:
        _check_provider(data["provider"])


class Lookup(BaseModel):
    """
    Only a user who is already linked to `(provider, sub)` is accepted. A
    token of an unknown `sub` gives nothing and makes nobody. This is the
    safe default.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str

    def __init__(self, provider: Any = _MISSING, **data: Any) -> None:
        _bind_provider(data, provider)
        super().__init__(**data)

    @model_validator(mode="after")
    def _check_lookup(self) -> Lookup:
        _check_provider(self.provider)
        return self


class Create(BaseModel):
    """
    Resolve a provider identity using the mapping's `policy` if supplied,
    or the Auth instance's `link_policy` otherwise. With the default
    `LinkPolicy()`, authentication for an unknown subject returns `None`.

    Enable provisioning with `Create("idp", policy=LinkPolicy(create=True))`
    or use `Create("idp")` with
    `Auth(..., social=SocialSettings(link_policy=LinkPolicy(create=True)))`.
    Enable it only when every token holder of this provider may have an
    account here. Linking by e-mail requires `link_by_email=True` and the
    same verified e-mail in the token and on the local account.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    policy: LinkPolicy | None = None
    # the roles of the groups in the token, see `OIDC(group_roles=...)`
    group_roles: Mapping[str, Role] | None = None
    groups_claim: str | None = None
    keep_last_administrator: bool = False

    def __init__(self, provider: Any = _MISSING, **data: Any) -> None:
        _bind_provider(data, provider)
        _check_create_group_roles(
            data.get("group_roles"),
            data.get("groups_claim"),
            data.get("keep_last_administrator", False),
        )
        super().__init__(**data)

    @model_validator(mode="after")
    def _check_create(self) -> Create:
        _check_provider(self.provider)
        _check_create_group_roles(
            self.group_roles,
            self.groups_claim,
            self.keep_last_administrator,
        )
        return self


# -- the strategy -----------------------------------------------------------------------


# Claims only an ID token carries (OpenID Connect Core, sections 2 and 3.3.2.11):
# a token with one of them is a proof of login, not a grant of access.
_ID_TOKEN_CLAIMS: Final = ("nonce", "at_hash", "c_hash")


def _is_id_token(claims: Mapping[str, Any]) -> bool:
    return any(name in claims for name in _ID_TOKEN_CLAIMS)


def _subject_ok(claims: Mapping[str, Any]) -> bool:
    subject = claims.get("sub")
    return isinstance(subject, str) and 0 < len(subject) <= MAX_SUBJECT


def _limit(
    claims: Mapping[str, Any],
    configured: tuple[StrEnum, ...] | None,
    right_types: Iterable[type[StrEnum]],
) -> TokenLimit:
    """
    What the token may do. Fails closed: a token with no scope claim gets the
    rights set in the configuration for this provider, or none; a scope claim
    that is not text or a list of text gives none, and never falls back to the
    other claim. The words of the claim that no enum of the `Auth` has (the
    scopes of the provider such as `openid`) are not rights and are dropped;
    the notebook right is never carried by a token.
    """
    words: Iterable[str] = ()
    found = False
    for name in ("scope", "scp"):
        if name not in claims:
            continue
        value = claims[name]
        found = True
        if isinstance(value, str):
            words = value.split()
        elif isinstance(value, list) and all(
            isinstance(v, str) for v in value
        ):
            words = value
        break
    rights: set[StrEnum] = set()
    if found:
        types = tuple(right_types)
        for word in words:
            with contextlib.suppress(AuthSetupError):
                rights.add(resolve_right(word, types))
    elif configured is not None:
        rights.update(configured)
    rights.discard(Right.NOTEBOOK)
    return TokenLimit(mode=Mode.FULL, rights=frozenset(rights))


def _resolve_user_mapping(
    user: Lookup | Create | None, provider: str | None
) -> Lookup | Create:
    if user is None:
        if provider is None:
            raise JWTSetupError(
                "give user=Lookup(...) or provider=...",
                hint="Pass user=Lookup('idp') or provider='idp' to map tokens to users.",
            )
        return Lookup(provider)
    return user


def _validate_scopes(
    scopes: Sequence[StrEnum] | None,
) -> tuple[StrEnum, ...] | None:
    if scopes is None:
        return None
    if isinstance(scopes, str) or not all(
        isinstance(x, StrEnum) for x in scopes
    ):
        raise JWTSetupError(
            "scopes is a list of the rights of a provider that puts no "
            "scope in its tokens, members of a right enum, for example "
            "scopes=(Post.READ,)",
            hint="Pass a tuple or list of StrEnum right members in scopes=(...), for example scopes=(Post.READ,).",
        )
    return tuple(scopes)


def _validate_leeway(leeway: timedelta) -> timedelta:
    if not isinstance(leeway, timedelta) or not (
        timedelta(0) <= leeway <= MAX_LEEWAY
    ):
        raise JWTSetupError(
            "the leeway must be a timedelta of 0 to 5 minutes",
            hint="For example, use leeway=timedelta(seconds=60).",
        )
    return leeway


async def _user_for_claims(
    auth: Any, mapping: Lookup | Create, claims: Mapping[str, Any]
) -> Any:
    subject = claims["sub"]
    if isinstance(mapping, Lookup):
        return await auth.find_user_by_social(mapping.provider, subject)
    email = claims.get("email")
    verified = claims.get("email_verified")
    name = claims.get("name")
    identity = ProviderIdentity(
        provider=mapping.provider,
        subject=subject,
        email=email if isinstance(email, str) and email else None,
        email_verified=verified is True or verified == "true",
        name=name if isinstance(name, str) else None,
        profile={"name": name} if isinstance(name, str) else {},
    )
    if mapping.group_roles is not None:
        try:
            sync = read_group_roles(
                claims,
                mapping.groups_claim or "groups",
                mapping.group_roles,
                keep_last_administrator=mapping.keep_last_administrator,
            )
        except OAuthError:
            return None  # fail closed, never a guess
        identity = identity.model_copy(update={"role_sync": sync})
    with contextlib.suppress(IdentityConflictError):
        return await auth.resolve_identity(identity, policy=mapping.policy)
    return None


async def _identify_claims(
    auth: Any,
    mapping: Lookup | Create,
    scopes: tuple[StrEnum, ...] | None,
    credential: Credential,
    claims: dict[str, Any] | tuple[IdentifyReason, float | None],
) -> Identified:
    if not isinstance(claims, dict):
        reason, retry_after = claims
        return Identified(None, reason, credential, retry_after)
    found = await _user_for_claims(auth, mapping, claims)
    if found is None or not found.is_active:
        return Identified(None, IdentifyReason.INVALID, credential, None)
    return Identified(
        AuthResult(
            user=found,
            limit=_limit(claims, scopes, auth.registry.types),
            token=claims,
            method="external",
        ),
        None,
        credential,
        None,
    )


class ExternalJWTStrategy:
    """
    The credential is a JWT of another service. Put it in a `Backend` beside
    a bearer transport. Anything that is wrong gives `None`, so the next
    backend can try, and nothing is ever raised to the request.

    Invalid issuer, audience, provider, token types, or leeway raise
    `JWTSetupError` during construction.

    A bearer token is sent by a client on purpose; a gateway header says that
    it is added by the gateway with `credential_source="gateway"` on the
    `Backend`.
    """

    def __init__(
        self,
        jwks: JWKSCache,
        *,
        issuer: str,
        audience: str,
        user: Lookup | Create | None = None,
        provider: str | None = None,
        algorithms: Sequence[str] = DEFAULT_ALGORITHMS,
        typ: Sequence[str] = ("at+jwt",),
        scopes: Sequence[StrEnum] | None = None,
        leeway: timedelta = timedelta(seconds=60),
        _clock: Callable[[], datetime] = utcnow,
    ) -> None:
        for field, value in (("issuer", issuer), ("audience", audience)):
            if not isinstance(value, str) or not value:
                raise JWTSetupError(
                    f"the {field} must be non-empty text",
                    hint=(
                        "For example, set issuer='https://idp.example.com/' "
                        "and audience='my-api'."
                    ),
                )
        resolved_user = _resolve_user_mapping(user, provider)
        listed = tuple(algorithms)
        if not listed or any(a not in ALGORITHMS for a in listed):
            raise JWTSetupError(
                f"the algorithms must be some of {', '.join(ALGORITHMS)}, "
                f"not {tuple(algorithms)!r}",
                hint=f"Pass one or more of {', '.join(ALGORITHMS)} in algorithms=(...).",
            )
        if (
            not isinstance(typ, Sequence)
            or isinstance(typ, str)
            or not typ
            or not all(isinstance(value, str) for value in typ)
        ):
            raise JWTSetupError(
                "typ must be a non-empty sequence of token type names",
                hint='For example, use typ=("at+jwt",) or typ=("JWT",).',
            )
        validated_scopes = _validate_scopes(scopes)
        validated_leeway = _validate_leeway(leeway)
        self.jwks = jwks
        self.issuer = issuer
        self.audience = audience
        self.user = resolved_user
        self.algorithms = listed
        self.typ = tuple(normal_typ(t) for t in typ)
        self.scopes = validated_scopes
        self.leeway = validated_leeway
        self._clock = _clock

    @classmethod
    def from_url(
        cls,
        jwks_url: str,
        *,
        issuer: str,
        audience: str,
        user: Lookup | Create | None = None,
        provider: str | None = None,
        transport: AsyncTransport | None = None,
        algorithms: Sequence[str] = DEFAULT_ALGORITHMS,
        typ: Sequence[str] = ("at+jwt",),
        scopes: Sequence[StrEnum] | None = None,
        leeway: timedelta = timedelta(seconds=60),
        _clock: Callable[[], datetime] = utcnow,
    ) -> ExternalJWTStrategy:
        """The same, with a `JWKSCache` made for the address."""
        return cls(
            JWKSCache(jwks_url, transport=transport),
            issuer=issuer,
            audience=audience,
            user=user,
            provider=provider,
            algorithms=algorithms,
            typ=typ,
            scopes=scopes,
            leeway=leeway,
            _clock=_clock,
        )

    # -- checks ---------------------------------------------------------------------

    def _header(self, token: str) -> tuple[dict[str, Any], str] | None:
        """The header of a token of the right shape, or None. Nothing trusted."""
        if len(token) > MAX_TOKEN:
            return None
        header = parse_header(token)
        if header is None or header_refusal(
            header, self.algorithms, types=self.typ, kid_required=True
        ):
            return None
        return header, header["kid"]

    def _claims_ok(self, claims: Mapping[str, Any]) -> bool:
        return self._claims_problem(claims) is None

    def _claims_problem(
        self, claims: Mapping[str, Any]
    ) -> IdentifyReason | None:
        """Why the claims are refused, None when they are good. One policy
        (the registry of joserfc, one clock); a token whose time is over is
        EXPIRED, anything else that is wrong is INVALID."""
        registry = claims_registry(
            issuers=[self.issuer],
            audience=self.audience,
            leeway=int(self.leeway.total_seconds()),
            now=lambda: int(self._clock().timestamp()),
        )
        try:
            registry.validate(dict(claims))
        except ExpiredTokenError:
            return IdentifyReason.EXPIRED
        except JoseError:
            return IdentifyReason.INVALID
        if _is_id_token(claims) or not _subject_ok(claims):
            return IdentifyReason.INVALID
        return None

    async def _verified_claims(self, token: str) -> dict[str, Any] | None:
        found = await self._claims_or_reason(token)
        return found if isinstance(found, dict) else None

    @staticmethod
    def _verify_signature(token: str, alg: str, key: AnyKey) -> Any | None:
        key_alg = _ED25519 if alg in _ED25519_ALIASES else alg
        key_class, curve = _KEY_FOR[key_alg]
        if not isinstance(key, key_class):
            return None
        if curve is not None and getattr(key, "curve_name", None) != curve:
            return None
        try:
            return jws.deserialize_compact(
                token,
                key,
                algorithms=[alg],
                registry=_EDDSA_REGISTRY if alg == _EDDSA else None,
            )
        except JoseError:
            return None

    async def _claims_or_reason(
        self, token: str
    ) -> dict[str, Any] | tuple[IdentifyReason, float | None]:
        shaped = self._header(token)
        if shaped is None:
            return IdentifyReason.INVALID, None
        header, kid = shaped
        try:
            key = await self.jwks._key(kid)
            if key is None:
                return IdentifyReason.INVALID, None
            alg = header["alg"]
            signed = self._verify_signature(token, alg, key)
            if signed is None:
                refreshed = await self.jwks._refresh_on_mismatch(kid, key)
                if refreshed is not None:
                    signed = self._verify_signature(token, alg, refreshed)
        except JWKSUnavailableError as error:
            return IdentifyReason.UNAVAILABLE, error.retry_after
        if signed is None:
            return IdentifyReason.INVALID, None
        claims = json_object(signed.payload)
        if claims is None:
            return IdentifyReason.INVALID, None
        problem = self._claims_problem(claims)
        return claims if problem is None else (problem, None)

    # -- the strategy ---------------------------------------------------------------

    async def identify(
        self, auth: Any, credential: Credential, request: RequestInfo
    ) -> Identified:
        claims = await self._claims_or_reason(credential.value)
        return await _identify_claims(
            auth, self.user, self.scopes, credential, claims
        )


# -- AWS Application Load Balancer strategy ---------------------------------------------

_AWS_REGION: Final = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d+$")
_SAFE_ALB_KID: Final = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PADDED_B64URL: Final = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
_ES256_SIG_BYTES: Final = 64


def _decode_padded_b64url(text: str) -> bytes | None:
    """Decode base64url accepting optional standard `=` padding (AWS ALB only)."""
    if not _PADDED_B64URL.fullmatch(text):
        return None
    if "=" in text:
        if len(text) % 4 != 0 or len(text.rstrip("=")) % 4 not in (2, 3):
            return None
        return base64.urlsafe_b64decode(text)
    if len(text) % 4 == 1:
        return None
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class AWSALBStrategy:
    """
    AWS Application Load Balancer (`x-amzn-oidc-data`) assertion strategy.

    Keeps `ExternalJWTStrategy` strict for standard RFC 7515/8725 gateways
    while supporting AWS ALB specifics: ES256-only signatures, optional `=`
    base64url padding, header `signer` ARN verification instead of an `aud`
    claim, and per-`kid` PEM public keys fetched from
    `https://public-keys.auth.elb.<region>.amazonaws.com/<kid>`.
    """

    def __init__(
        self,
        *,
        region: str,
        expected_signer: str,
        user: Lookup | Create | None = None,
        provider: str | None = None,
        scopes: Sequence[StrEnum] | None = None,
        leeway: timedelta = timedelta(seconds=60),
        transport: AsyncTransport | None = None,
        key_base_url: str | None = None,
        timeout: float = 5.0,
        max_bytes: int = 16_384,
        key_ttl: timedelta = timedelta(hours=1),
        _clock: Callable[[], datetime] = utcnow,
        _monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(region, str) or not _AWS_REGION.fullmatch(region):
            raise JWTSetupError(
                f"the AWS region must be a valid region name, not {region!r}",
                hint="Pass a lowercase AWS region such as region='us-east-1'.",
            )
        if not isinstance(expected_signer, str) or not expected_signer.strip():
            raise JWTSetupError(
                "expected_signer must be a non-empty load balancer ARN",
                hint="Set expected_signer to the ARN of your AWS Application Load Balancer.",
            )
        resolved_user = _resolve_user_mapping(user, provider)
        validated_scopes = _validate_scopes(scopes)
        validated_leeway = _validate_leeway(leeway)
        if key_base_url is None:
            resolved_base = (
                f"https://public-keys.auth.elb.{region}.amazonaws.com"
            )
        else:
            if not isinstance(
                key_base_url, str
            ) or not key_base_url.startswith("https://"):
                raise JWTSetupError(
                    f"key_base_url must be an https address, not {key_base_url!r}",
                    hint="Pass an https:// base URL or omit key_base_url to use the AWS ALB endpoint for the region.",
                )
            resolved_base = key_base_url.rstrip("/")

        self.region = region
        self.expected_signer = expected_signer
        self.user = resolved_user
        self.scopes = validated_scopes
        self.leeway = validated_leeway
        self.key_base_url = resolved_base
        self._transport = cast("httpx2.AsyncBaseTransport | None", transport)
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._key_ttl = key_ttl.total_seconds()
        self._clock = _clock
        self._monotonic = _monotonic
        self._keys: dict[str, tuple[ec.EllipticCurvePublicKey, float]] = {}
        self._lock = asyncio.Lock()

    def _parse_token(
        self, token: str
    ) -> tuple[str, str, str, bytes, bytes] | None:
        """Validate compact shape, padded base64url, ES256 header, safe kid, and signer."""
        if len(token) > MAX_TOKEN:
            return None
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            return None
        head_part, body_part, sig_part = parts
        head_bytes = _decode_padded_b64url(head_part)
        body_bytes = _decode_padded_b64url(body_part)
        sig_bytes = _decode_padded_b64url(sig_part)
        if (
            head_bytes is None
            or body_bytes is None
            or sig_bytes is None
            or len(sig_bytes) != _ES256_SIG_BYTES
        ):
            return None
        header = json_object(head_bytes)
        if header is None or header_refusal(
            header, ("ES256",), types=None, kid_required=True
        ):
            return None
        kid = header["kid"]
        if not _SAFE_ALB_KID.fullmatch(kid):
            return None
        signer = header.get("signer")
        if not isinstance(signer, str) or not hmac.compare_digest(
            signer, self.expected_signer
        ):
            return None
        return kid, head_part, body_part, body_bytes, sig_bytes

    async def _public_key(self, kid: str) -> ec.EllipticCurvePublicKey | None:
        """Fetch and cache the EC P-256 PEM public key for a validated `kid`."""
        now = self._monotonic()
        cached = self._keys.get(kid)
        if cached is not None and now < cached[1]:
            return cached[0]
        async with self._lock:
            now = self._monotonic()
            cached = self._keys.get(kid)
            if cached is not None and now < cached[1]:
                return cached[0]
            url = f"{self.key_base_url}/{kid}"
            try:
                fetched = await fetch_bytes(
                    url,
                    transport=self._transport,
                    total_timeout=self._timeout,
                    request_timeout=self._timeout,
                    max_bytes=self._max_bytes,
                    allow_not_found=True,
                )
            except _ProviderFetchError as error:
                raise JWKSUnavailableError(
                    f"the AWS ALB public key {error.message}",
                    hint=error.beanie_hint,
                ) from error
            if not fetched.found:
                return None
            try:
                loaded = serialization.load_pem_public_key(fetched.body)
            except (ValueError, TypeError) as error:
                raise JWKSUnavailableError(
                    "the AWS ALB public key is not valid PEM",
                    hint="Verify the AWS ALB public key endpoint returns a PEM-encoded EC P-256 public key.",
                ) from error
            if not isinstance(
                loaded, ec.EllipticCurvePublicKey
            ) or not isinstance(loaded.curve, ec.SECP256R1):
                return None
            self._keys[kid] = (loaded, now + self._key_ttl)
            return loaded

    def _claims_problem(
        self, claims: Mapping[str, Any]
    ) -> IdentifyReason | None:
        registry = JWTClaimsRegistry(
            now=lambda: int(self._clock().timestamp()),
            leeway=int(self.leeway.total_seconds()),
            exp={"essential": True},
        )
        try:
            registry.validate(dict(claims))
        except ExpiredTokenError:
            return IdentifyReason.EXPIRED
        except JoseError:
            return IdentifyReason.INVALID
        if not _subject_ok(claims):
            return IdentifyReason.INVALID
        return None

    async def _claims_or_reason(
        self, token: str
    ) -> dict[str, Any] | tuple[IdentifyReason, float | None]:
        parsed = self._parse_token(token)
        if parsed is None:
            return IdentifyReason.INVALID, None
        kid, head_part, body_part, body_bytes, sig_bytes = parsed
        try:
            key = await self._public_key(kid)
        except JWKSUnavailableError as error:
            return IdentifyReason.UNAVAILABLE, error.retry_after
        if key is None:
            return IdentifyReason.INVALID, None
        r_val = int.from_bytes(sig_bytes[:32], "big")
        s_val = int.from_bytes(sig_bytes[32:], "big")
        der_sig = utils.encode_dss_signature(r_val, s_val)
        signing_input = f"{head_part}.{body_part}".encode("ascii")
        try:
            key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            return IdentifyReason.INVALID, None
        claims = json_object(body_bytes)
        if claims is None:
            return IdentifyReason.INVALID, None
        problem = self._claims_problem(claims)
        return claims if problem is None else (problem, None)

    async def identify(
        self, auth: Any, credential: Credential, request: RequestInfo
    ) -> Identified:
        claims = await self._claims_or_reason(credential.value)
        return await _identify_claims(
            auth, self.user, self.scopes, credential, claims
        )
