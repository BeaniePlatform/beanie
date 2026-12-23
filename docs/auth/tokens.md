# JWT & API Tokens

This guide covers JWT access tokens, asymmetric signing keys and JWKS publication, key rotation and early revocation, verifying external JWTs and signed gateway assertions, `AccessRefresh` token lifecycles, and custom transports and strategies.

For identifiers, password hashing, sessions, token policies, and signed reset/magic links, see [Passwords & Sessions](sessions-and-tokens.md). For initial `Auth` setup, see [Auth Overview & Quick Start](../batteries/auth.md).

## JWT access tokens

By default the access token is opaque: a secret that is looked up in the database, so you can end it at once. You can make it a JWT instead:

```python
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    TokenSettings,
)

auth = Auth(
    user_model=Account,
    tokens=TokenSettings(
        jwt=JWTConfig(
            secret="a secret of at least 32 bytes",
            issuer="https://api.example.com",
            audience="api",
        ),
        policies={"mobile": AccessRefresh(access_format="jwt")},
        backends=[Backend(BearerTransport(), JWTStrategy())],
    ),
    mfa=MFARealm.disabled(),
)
```

The default `backends` only verify session cookies and opaque tokens, so add `Backend(BearerTransport(), JWTStrategy())` to `backends` when accepting JWTs (keep `SessionStrategy()` or `TokenStrategy()` in the list if you also accept cookies or opaque tokens; see [Who sends a request](#who-sends-a-request)).

`JWTConfig` requires nonempty strings for both `issuer` and `audience`.

A JWT that is well made and whose `exp` has passed gives `TokenExpiredError` (a `TokenError`) when you decode it yourself; `Auth.identify` turns it into `Identified` with `IdentifyReason.EXPIRED`, so an adapter answers 401 with the challenge for an expired token.

The token follows the JWT profile for access tokens (RFC 9068) and the security practice for JWT (RFC 8725): the type `at+jwt`, one fixed algorithm (HS256 with a secret, see below for asymmetric keys; both need the extra `auth-jwt`), never `none`, and `iss`, `aud` and `exp` are always checked.

Our own tokens follow the same validation policies as external tokens (`ExternalJWTStrategy`, `OIDC`), including HS256 with a shared secret. `JWTConfig(secret=...)` requires `pip install "beanie[auth-jwt]"` (without it, construction raises `MissingDependencyError` with that command).

- **Header checks:** `alg` must match the configured algorithm; inline keys (`jwk`, `jku`, `x5u`, `x5c`) and `crit` are refused; `typ` is matched as a media type (`AT+JWT` equals `application/at+jwt`); asymmetric keys require a non-empty `kid`.
- **Claim checks:** validated by joserfc's claims registry using one clock and whole-second `leeway`. `iss`, `aud`, `sub`, `jti`, `client_id`, `exp`, and `iat` are required. Tokens are rejected on or after `exp + leeway`, or when `nbf` or `iat` is later than `now + leeway`, or when an `aud` list contains a non-string. An integer too large for a float acts as a far-future time (`exp` passes, `nbf`/`iat` fail).
- **Errors:** every refusal raises `TokenError` naming the offending claim or header field, with a hint.

Issuing a JWT access token longer than 4096 characters raises `JWTSetupError`. Name fewer rights or choose `access_format="opaque"`. If a replacement JWT cannot be signed, the incoming refresh token stays unused. On rotation, the access JWT lifetime starts at signing, so keep `access_ttl` well above the time of a database write. The replacement refresh token lifetime starts after the incoming token is marked used and the previous stored access tokens are revoked.

A JWT is not stored, so one token cannot be ended before its time unless you use the deny list (`revoke_jwt`). All the JWT of a person end when the password changes or the second factor is turned off or its recovery codes are made again (the boundary `tokens_valid_after` of the user, see [Passwords](sessions-and-tokens.md#passwords)). Keep `access_ttl` short. If you need to end every access token at once for other reasons, keep the default, opaque tokens.

### Asymmetric keys: other services can verify your tokens

With a shared secret (HS256) every service that checks a token can also make one. With a key pair, only you hold the private key, and other services check tokens with the public key that you publish. Install the extra:

```bash
pip install "beanie[auth-jwt]"
```

Make a key (the library never makes or stores a private key on its own):

```bash
beanie auth keys new --kid 2026-12 --out jwt.pem
```

`--out` writes the file with the mode 600; an existing file is not touched unless you pass `--force`, which replaces it by a new file with the mode 600.

`--alg` is `ES256` by default, because every JWT library and gateway understands it. `Ed25519` and `RS256` (RSA, at least 2048 bits) are also possible. Keep the file in a secret store or a Docker secret, not in the database and not in git.

```python
from beanie.auth import (
    AccessRefresh,
    Auth,
    Backend,
    BearerTransport,
    JWTConfig,
    JWTStrategy,
    MFARealm,
    TokenSettings,
)
from beanie.auth.keys import KeyRing, SigningKey

key = SigningKey.from_pem(read_secret("jwt.pem"), kid="2026-12")

auth = Auth(
    user_model=Account,
    tokens=TokenSettings(
        jwt=JWTConfig(
            keys=KeyRing(key),
            issuer="https://api.example.com",
            audience="api",
        ),
        policies={"mobile": AccessRefresh(access_format="jwt")},
        backends=[Backend(BearerTransport(), JWTStrategy())],
    ),
    mfa=MFARealm.disabled(),
)
```

Each `SigningKey` checks that the key type, curve or RSA size meets the requirements of `alg`. It owns its JOSE metadata with the supplied `kid` and `alg`, preserves compatible restrictions, and rejects incompatible use such as a key designated for encryption.
`public_jwk()` and the keys in `KeyRing.jwks()` are independent snapshots. Editing their metadata does not change the signing key or subsequent exports.

Give `JWTConfig` either `secret` or `keys`, not both. A token names its key by `kid`, and the key ring has a fixed list of algorithms: the header of a token never chooses the algorithm, `none` and the HMAC algorithms are not accepted by a key ring, and a key that comes inside a token (`jwk`, `jku`, `x5u`, `x5c`) is never used.

The name of the algorithm for Ed25519 keys is `Ed25519`, as RFC 9864 says. The older name `EdDSA` is deprecated, and some libraries still know only that one, which is another reason why `ES256` is the default.

### Publish the keys

Other services need your public keys. Add the route and give them the address:

```python
fa = FastAPIAuth(auth)
app.include_router(fa.jwks_router())          # GET /.well-known/jwks.json
```

For Starlette: `Starlette(routes=[jwks_route(auth)])` from `beanie.auth.starlette.jwks`. The answer has public parts only, the media type `application/jwk-set+json` and `Cache-Control: public, max-age=300`. Change the path or the cache time with `path=` and `max_age=`.

### Rotate a key

A token names its key, so the old key must keep verifying until the last token it signed has ended (the access time plus a little). Do it in three steps:

1. **Add the new key as the one that signs, and keep the old one as verify-only.** Deploy everywhere, so every process publishes both keys:

   ```python
   new = SigningKey.from_pem(read_secret("jwt-new.pem"), kid="2027-03")
   old = SigningKey.from_pem(
       read_secret("jwt.pem"), kid="2026-12", sign=False
   )
   KeyRing(new, old)      # the first key that can sign signs
   ```

2. **Wait** for the cache time of the JWKS route and for every service that reads it to pick up the new key (at least `max_age`, five minutes by default).
3. **Remove the old key** after the longest access time has passed since step 1. Tokens that name the old `kid` are then refused.

An unknown `kid` is refused. The library never tries every key.

### Revoke a JWT early

A JWT cannot be ended before its time, unless you keep a deny list of token ids. The deny list is off by default, and the instant revoke is what the ordinary (opaque) tokens give. The list is optional, because every request that carries a JWT then asks the database once:

```python
from beanie.auth import RevokedJWT, TokenSettings

auth = Auth(
    ..., tokens=TokenSettings(jwt=..., jwt_revoked_model=RevokedJWT)
)  # add RevokedJWT to init_beanie
await auth.revoke_jwt(token)  # True: it stops working now
```

The row is removed by a TTL index when the token would have ended anyway. With the list on, a back-channel logout of a provider ([Back-channel logout](sso-oidc.md#logout-at-the-provider-back-channel-logout)) also ends every JWT of the login it names, with one row `family:<sid>` for the whole login. If you need to end access tokens at once and often, keep the default, opaque tokens: they are checked in the database anyway.

## Accept tokens of another service

When your app is an API behind Google, Auth0, Keycloak or Entra, the tokens come from them. Check them with the keys they publish:

```python
from beanie.auth import Backend, BearerTransport, MFARealm, TokenSettings
from beanie.auth.external import ExternalJWTStrategy, Lookup

backend = Backend(
    BearerTransport(),
    ExternalJWTStrategy.from_url(
        "https://idp.example.com/.well-known/jwks.json",
        issuer="https://idp.example.com/",
        audience="my-api",
        user=Lookup("idp"),
    ),
)
auth = Auth(
    ..., tokens=TokenSettings(backends=[backend]), mfa=MFARealm.disabled()
)
```

Every incoming token is checked strictly; any failure returns no user and reveals nothing from the token to the client:

| Check | Rules enforced |
| --- | --- |
| **Signature & algorithms** | Verified with the key matching `kid`. Algorithms come from your fixed list (`("RS256",)` by default; `ES256`, `PS256`, `Ed25519` supported), so a token cannot pick `alg` or abuse a public key as an HMAC secret. A JWK with an explicit `alg` serves only that algorithm (RFC 9864 Section 7): joserfc rejects cross-algorithm RSA tokens (`RS256` vs `PS256`) with no duplicate check in Beanie, and EC/Ed25519 keys are checked by key type before signature verification. |
| **Headers** | Shared with `OIDC`: `alg` must be in the caller's allowlist, `kid` is required, and inline keys (`jwk`, `jku`, `x5u`, `x5c`) and `crit` are always rejected. `typ` defaults to `at+jwt` (RFC 9068, RFC 8725 Section 3.11) and cannot be disabled - override it with `typ=("JWT",)` when needed, but a header without `typ` is always refused. |
| **Claims & times** | Validated by joserfc's claims registry (shared with `OIDC`, RFC 7519 Section 4.1) using whole-second leeway: `iss` must equal your issuer, `aud` must name your API, `sub` must be non-empty (at most 255 characters), and `exp`/`nbf`/`iat` must be numeric (strings, `true`, `null`, `NaN`, `Infinity` fail; huge integers act as far-future times). Tokens at or past `exp + leeway`, or with `nbf`/`iat` past `now + leeway`, are refused. |
| **No ID tokens** | Any token carrying `nonce`, `at_hash`, or `c_hash` is an ID token and is always refused as an access token, regardless of `typ`. |
| **JWKS download** | The JWKS URL is fixed in code and must use `https`. It uses the same bounded HTTP fetch as `OIDC` discovery/token calls: total time limit, `max_bytes` size cap, no redirects, and a JSON object body - otherwise keys are unavailable and access fails closed. |

For a provider that signs Ed25519 tokens with the older `EdDSA` label, set `algorithms=("EdDSA",)`. List each token label you accept. Either `alg: Ed25519` or `alg: EdDSA` in the provider's JWK can identify an Ed25519 key for an enabled token label. Ed448 keys are rejected.

The keys are kept as long as the provider says (`Cache-Control`), between one minute and 24 hours. A token with a new `kid` makes one more fetch, at most once a minute, so a flood of made up `kid` values cannot flood the provider. A known key in a fresh copy is available during a refresh. After that copy expires, lookups wait for the refresh to finish. A five-second deadline covers the whole JWKS download by default. If the refresh fails, the last good keys are available for up to one hour after they expired. After that the check fails closed.

**Who is the user.** The `sub` of the token is mapped to a user in one of two ways:

- `Lookup("idp")` (the default): only a user who is already linked to this provider and this `sub` is accepted. A token of a stranger gives nothing and makes nobody. Link users with the login with a provider or with `auth.link_account(user, ProviderIdentity(provider="idp", subject=sub))`.
- `Create("idp")`: resolves an unknown `sub` by the link policy (`Create("idp", policy=LinkPolicy(...))`, or the `Auth` link policy when omitted). With the default `LinkPolicy()`, an unknown `sub` is refused and authentication returns `None`. Enable provisioning explicitly with `Create("idp", policy=LinkPolicy(create=True))` or `Auth(..., social=SocialSettings(link_policy=LinkPolicy(create=True)))`. Linking by e-mail needs `link_by_email=True` and the same verified e-mail in the token and on the local account. Use it only when every holder of a token of that provider may have an account in your app (the Keycloak of your company: yes. Google for everybody: no).

The `scope` claim (space-separated text) or `scp` claim (text or list) becomes the request's token limit, which can only narrow what the user may do. Words matching your `Auth` rights are kept, unknown words (`openid`, `email`) are dropped, and the notebook right is never carried.

This check fails closed: a token with no scope claim, or a non-text / non-list claim, receives **no rights** (an empty set), and a malformed `scope` never falls back to `scp`. For providers that omit scopes, pass default rights explicitly via `ExternalJWTStrategy.from_url(..., scopes=(Post.READ,))`; they apply only when the token has no scope claim, and a token scope always wins.

| Provider | Where the scope is | What to set |
|---|---|---|
| Auth0, Okta, Keycloak | `scope` (text) | nothing |
| Entra ID (Azure AD) | `scp` (text) for users, `roles` for apps | nothing for `scp`; `scopes=` for a token of an application |
| a provider with no scope in its tokens | none | `scopes=(...)` |

An example, in plain words. Your app trusts tokens of a provider that puts no scope in them, and Ann, who may edit posts, sends such a token to a route that needs the right `Post.UPDATE`:

```python
strategy = ExternalJWTStrategy.from_url(
    JWKS_URL, issuer=ISSUER, audience="my-api"
)
# POST /posts with Ann's token, no scope in the token  ->  403
```

The token proves who Ann is, but it gives no rights, so the answer is 403 (not 401: the person is known). To let the tokens of this provider act, say what they may do in the setting:

```python
strategy = ExternalJWTStrategy.from_url(
    JWKS_URL,
    issuer=ISSUER,
    audience="my-api",
    scopes=(Post.READ, Post.UPDATE),
)
# POST /posts with the same token -> 200 (Ann's roles allow Post.UPDATE)
```

The rights are still narrowed by what Ann may do: a limit never gives more than her roles.

## Behind a gateway: the signed assertion

A company often puts a gateway in front of its apps that signs the person in (Cloudflare Access, Google IAP, Pomerium, oauth2-proxy, AWS ALB). The gateway adds a header with a signed JWT that says who the person is. Check that JWT like the token of any other service, with the keys the gateway publishes. Do not trust a plain header such as `X-Forwarded-Email`: anyone who can reach the app around the gateway can send it. A signed assertion is safe against a forged header even then, because without the gateway's signature it is worth nothing. It is not safe against a stolen one: an assertion is not tied to a client and works until it expires, so a copied assertion works from anywhere for those minutes.

The same four settings fit every gateway, and each one is on purpose:

- `issuer` and `audience` are the ones in the assertion. The audience is what tells your app from the other apps behind the same gateway, which sign with the same key.
- `typ=("JWT",)`: gateways sign with the header type `JWT`; the default is the type of an OAuth 2.0 access token.
- `algorithms` is the one the gateway uses (`RS256` or `ES256`).
- `scopes=(...)`: an assertion carries no scope, and a token with no scope has no rights. Name the rights the assertion may use, members of your right enums; the person still holds only what their roles give.

The user is found by the `sub` of the assertion: `Lookup` accepts only a person who is linked to this gateway, `Create` makes the person on the first request (see the table above). `Create` lets in everyone the gateway lets in, so the policy of who may sign in is the policy of the gateway; and do not combine it with linking by e-mail when the e-mail in the assertion is not verified (the same risk as with a second provider). An assertion with an empty `sub` is nobody: Cloudflare signs for machines too (service tokens), and the app refuses those.

**Cloudflare Access** (header `Cf-Access-Jwt-Assertion`; the cookie `CF_Authorization` also carries it, but Cloudflare says only the header is guaranteed). Source: [Validate JWTs](https://developers.cloudflare.com/cloudflare-one/identity/authorization-cookie/validating-json/), read on 2026-11-26:

```python
from beanie.auth import Backend, HeaderTransport
from beanie.auth.external import ExternalJWTStrategy, Lookup

Backend(
    HeaderTransport("Cf-Access-Jwt-Assertion"),
    ExternalJWTStrategy.from_url(
        "https://acme.cloudflareaccess.com/cdn-cgi/access/certs",
        issuer="https://acme.cloudflareaccess.com",
        audience="<the AUD tag of the application>",
        user=Lookup("cloudflare"),
        typ=("JWT",),
        scopes=(Post.READ, Post.UPDATE),  # algorithms: RS256 is the default
    ),
    credential_source="gateway",
)
```

**Google IAP** (header `x-goog-iap-jwt-assertion`). Source: [Verify the JWT header](https://docs.cloud.google.com/iap/docs/signed-headers-howto), read on 2026-11-26. IAP also sends unsigned `x-goog-authenticated-user-*` headers: do not use them, they can be forged by anyone who bypasses IAP.

```python
ExternalJWTStrategy.from_url(
    "https://www.gstatic.com/iap/verify/public_key-jwk",
    issuer="https://cloud.google.com/iap",
    # App Engine: /projects/<number>/apps/<id>
    # Compute Engine / GKE: /projects/<number>/global/backendServices/<id>
    # Cloud Run: /projects/<number>/locations/<region>/services/<name>
    audience="/projects/<project number>/apps/<project id>",
    user=Lookup("iap"),
    algorithms=("ES256",),
    typ=("JWT",),
    scopes=(Post.READ, Post.UPDATE),
)
```

**Pomerium** (header `X-Pomerium-Jwt-Assertion`; `iss` and `aud` are the domain of your service, and the keys are served on that same domain). Source: [Getting the user's identity](https://www.pomerium.com/docs/capabilities/getting-users-identity), read on 2026-11-26:

```python
ExternalJWTStrategy.from_url(
    "https://app.example.com/.well-known/pomerium/jwks.json",
    issuer="app.example.com",
    audience="app.example.com",
    user=Lookup("pomerium"),
    algorithms=("ES256",),
    typ=("JWT",),
    scopes=(Post.READ, Post.UPDATE),
)
```

**oauth2-proxy** (source: [configuration overview](https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview), read on 2026-11-26): forward the provider's access token with `--pass-access-token` (header `X-Forwarded-Access-Token`) and verify it as an access token (Okta and Auth0 use `at+jwt`; Keycloak uses `Bearer`).

Keep `--skip-auth-strip-headers` enabled (the default) and set `--trusted-proxy-ip` behind another proxy. Avoid `--pass-authorization-header`: it forwards the proxy's ID token (`nonce`, `at_hash`), which Beanie intentionally refuses as an access token.

**AWS ALB** (header `x-amzn-oidc-data`, [AWS page](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/listener-authenticate-users.html), read on 2026-11-26): use `AWSALBStrategy` from `beanie.auth.external`, which keeps `ExternalJWTStrategy` strict for other gateways while handling AWS ALB assertions (ES256 only, optional base64 `=` padding, no `aud` claim or `typ` header required, header `signer` ARN verified against `expected_signer`, and per-`kid` PEM public keys fetched from `https://public-keys.auth.elb.<region>.amazonaws.com/<kid>`):

```python
from beanie.auth import Backend, HeaderTransport
from beanie.auth.external import AWSALBStrategy, Lookup

Backend(
    HeaderTransport("x-amzn-oidc-data"),
    AWSALBStrategy(
        region="us-east-1",
        expected_signer=ALB_ARN,  # ARN of your load balancer
        user=Lookup("aws-alb"),
        scopes=(Post.READ, Post.UPDATE),
    ),
    credential_source="gateway",
)
```

The header names, key addresses and claims above are from the pages named, on the date named. For `ExternalJWTStrategy` recipes (Cloudflare Access, Google IAP, Pomerium), two things the pages do not show are assumed: that the header of the assertion has `typ` `JWT`, and (Cloudflare) that a `sub` claim is there; if your assertion has no `typ`, `ExternalJWTStrategy` refuses it. (`AWSALBStrategy` does not require a `typ` header or `aud` claim.)

**Requests that change something.** Because a gateway authenticates the browser via its own cookie, cross-site requests (state changes, plain-text forms, and WebSockets opened by another site) also receive the gateway's header. Beanie's cookie CSRF check cannot see the gateway cookie.

Instead, `FastAPIAuth` and `StarletteBackend` enforce a same-origin check by default on state-changing requests and WebSockets for `credential_source="gateway"` and HTTP Basic (returning 403 on failure). Rules in order:

1. An `Origin` matching your own address or an entry in `allowed_origins` passes, regardless of `Sec-Fetch-Site`.
2. Otherwise, `Sec-Fetch-Site` must be `same-origin` or `none`.
3. Without `Sec-Fetch-Site`, an unlisted `Origin` is refused.
4. A request with neither header is non-browser traffic (curl, services) and passes.

What is exempt and extra notes:

- `GET`, `HEAD`, `OPTIONS`, and `TRACE` are not checked.
- Client-sent headers (`HeaderTransport("X-API-Key")` with `credential_source="client"`) are not checked because browsers never attach them automatically without CORS. See [Where a header credential comes from](#where-a-header-credential-comes-from).
- Configure `SameSite=Strict` on the gateway cookie where supported. With Cloudflare Access, do not read the assertion from the `CF_Authorization` cookie: a `POST` carrying only that cookie gets 403 because Beanie requires its CSRF header for any cookie-borne credential.

**`allowed_origins`.** Every listed origin is trusted completely (scripts there can act as the user), so list only sites you control:

- **Exact match only:** scheme, host, and port (`https://app.example.com`, `http://localhost:3000`, bracketed IPv6 like `http://[::1]:3000`). No wildcards or subdomain matching (`https://x.app.example.com` and `:8443` are distinct origins).
- **Startup validation:** invalid entries (`*`, `https://*.example.com`, paths, queries, fragments, or missing schemes) fail at startup with a message showing the expected format.
- **Disabling:** `BrowserSettings(same_origin=False)` turns the check off and logs a startup warning (`"same-origin check is off"`). Use it only when your gateway already enforces same-origin checks; browsers set `Origin` and `Sec-Fetch-Site` themselves and pages cannot forge them.

**Behind a reverse proxy.** Beanie compares the browser's `Origin` with the request scheme and host as they reach the app. If the proxy rewrites `Host` or forwards HTTPS traffic as HTTP, add the exact public origin to `allowed_origins` of the `BrowserSettings` you give the adapter. For example, use `FastAPIAuth(auth, browser_settings=BrowserSettings(allowed_origins=("https://public.example.com",)))` when the proxy forwards that site to an internal HTTP address. Include the public port when it differs from the scheme's default.

**There is no strategy for plain identity headers** such as `X-Forwarded-User` or `X-Forwarded-Email`, and there will not be one:

- **Easy to forge:** if anything can reach the app directly (internal network, misconfigured firewall, debug port, sibling container), the caller can spoof any user, including an administrator.
- **Peer IP checks break behind proxies:** application servers rewrite the client address from forwarded headers, hiding the original peer.
- **Shared-secret headers don't solve it:** they just add another static secret to distribute and rotate everywhere.

A signed JWT assertion has none of these flaws: only the gateway can sign it, it expires, and it binds to your audience.

What to do instead is the signed assertion above (every gateway named here has one).

Also keep the app unreachable around the gateway (a private network, or the gateway's own tunnel). It is a second wall, not the first one: the signature is the first.

## How a token lives, and what ends it

This section is the whole story of the tokens of an `AccessRefresh` policy: what is stored, what each operation does, and where the library follows the standards (RFC 6749 for OAuth 2.0, RFC 7009 for token revocation, RFC 9068 for the JWT access token, RFC 9700 for the security of OAuth 2.0 in practice).

**The parts.** A login of an `AccessRefresh` policy makes a *family*: one access token and one refresh token, with the same family id. Every refresh makes a new pair in the same family. A family is the unit that is ended: when it ends, nothing in it works any more.

| | opaque access token (default) | JWT access token | refresh token |
|---|---|---|---|
| What it is | a random secret, one row in `Token` | a signed text, no row | a random secret, one row in `Token` |
| How it is checked | a database lookup on every request | the signature, `iss`, `aud`, `exp`; the database only if the deny list is on | a database lookup, only at `refresh` |
| Default life | `access_ttl`, 15 minutes | `access_ttl`, 15 minutes | `refresh_ttl`, 30 days from the last refresh |
| Can end at once | yes | no, unless the deny list is on | yes |

**The life of a login.**

1. `login` stores the refresh token (and the access token when it is opaque) and hands both out once. Only the SHA-256 of a secret is kept.
2. The client sends the access token. When it ends, the client calls `refresh` with the refresh token.
3. `refresh` marks the refresh token as used, ends the old access token, and gives a new pair in the same family. The old refresh token cannot be used again. The new refresh token lives `refresh_ttl` from now, so a login that is used at least once in `refresh_ttl` never ends by itself. If you want a hard end, end the logins yourself or use a shorter `refresh_ttl`.
4. The login ends when the family is ended by `logout`, `set_password`, `revoke_all` or a reuse (below), or when the refresh token is not used for `refresh_ttl`.

**Reuse detection.** A used refresh token must never come again. If it does, either a thief or the real client holds a copy, and the library cannot tell which. It does what RFC 9700 section 4.14 asks: it ends the whole family, so the thief and the client both have to log in again, and it raises `TokenReusedError`. Two calls with the same refresh token at the same moment are the same case: one wins, the other ends the family.

**What each operation ends.**

| Operation | Sessions | API tokens | Opaque access and refresh of the login | Other logins of the user | JWT access token |
|---|---|---|---|---|---|
| `logout(session)` | that session | - | - | - | - |
| `logout(api token)` | - | that token | - | - | - |
| `logout(opaque access or refresh token)` | - | - | the whole family | stay | - |
| `logout(jwt)` | - | - | the refresh token of its family | stay | on the deny list if it is on, otherwise it works until `exp` |
| `refresh` | - | - | the old access token and the used refresh token | stay | the old JWT works until `exp` |
| reuse of a refresh token | - | - | the whole family | stay | works until `exp` |
| `set_password` | all | stay (managed by name) | all families | all end | works until `exp`, cannot be renewed |
| `revoke_all(user)` | all | all | all families | all end | works until `exp`, cannot be renewed |
| `revoke_jwt(token)` | - | - | - | - | that token, if the deny list is on |

The rule for a JWT is the same everywhere: it is not stored, so the database cannot end it. Its refresh token ends, so it cannot be renewed, and it stops by itself at `exp`, at most `access_ttl` later (15 minutes by default). Three ways to make it stricter, from the cheapest:

1. Keep `access_ttl` short. The time a stolen JWT works is at most `access_ttl`.
2. Use the opaque access format (the default). Every request asks the database, so every operation above ends the access token at once.
3. Turn the deny list on (`jwt_revoked_model`). `logout(jwt)` and `revoke_jwt` then stop a JWT at once, at the cost of one query per request. `set_password` and `revoke_all` do not know the JWTs of a user, so they cannot put them on the list: with them, a JWT still works until `exp`.

**How this compares with the standards.**

- *RFC 7009 (token revocation).* The client asks the server to revoke a token, and the server revokes the token and, if it can, the tokens of the same grant. `logout` does that for the family. RFC 7009 also says that a resource server which checks tokens without asking the issuer (a JWT) cannot learn of a revocation before `exp`: that is the case above, and the reason for the short life and the optional deny list.
- *RFC 9700 (OAuth 2.0 security BCP).* Refresh token rotation with reuse detection (section 4.14), short lived access tokens and the revocation of the grant on reuse are all on by default.
- *RFC 9068 (JWT access tokens).* The type is `at+jwt`, and `iss`, `aud`, `exp`, `sub`, `jti` and `client_id` are present. The claim `sid` names the family so that `logout` can end the refresh token.
- *Not done.* The routes have no RFC 7009 `/revoke` endpoint; call `logout` from your own route. A hard end for a family (a maximum age, however often it is refreshed) is not built in.

## Who sends a request

`await auth.identify(request)` never raises on refusal. It always returns an `Identified` with `principal` (an `AuthResult` holding user, limit, token, and login method, or `None`), `reason` (`None` on success, otherwise an `IdentifyReason`), `credential`, and `retry_after` (seconds, when throttled).

| `IdentifyReason` | Meaning | Web adapter status |
| --- | --- | --- |
| `NONE` | No credential was sent | 401 (or skipped on optional routes) |
| `INVALID` | Unknown, wrong, or logged-out credential | 401 |
| `EXPIRED` | Credential expired | 401 |
| `THROTTLED` | Rate limit reached (`retry_after` set) | 429 + `Retry-After` |
| `SECOND_FACTOR` | HTTP Basic password cannot carry an MFA code | 401 |
| `UNAVAILABLE` | External JWKS provider did not answer | 503 |

Precedence follows RFC 6750 Section 3.1: an explicit rejected credential (Bearer token, `X-API-Key`, HTTP Basic) refuses the request even if a valid cookie is also present - there is no fall-through. Conversely, a stale rejected cookie does not block another valid credential (if nothing else succeeds, it returns 401).

The input is a `RequestInfo`, which web adapters build from the framework request:

```python
from beanie.auth import RequestInfo

request = RequestInfo(
    headers={"authorization": "Bearer bna_..."},
    cookies={"beanie_session": "bns_..."},
    address="203.0.113.7",
)
```

`identify` tries a list of backends. A backend is a **transport** (where the credential is) and a **strategy** (how it is checked):

| Transport | Reads |
|---|---|
| `CookieTransport("name")` | a cookie |
| `BearerTransport()` | `Authorization: Bearer ...` |
| `BasicTransport()` | `Authorization: Basic ...`, a user name and a password |
| `HeaderTransport("X-API-Key")` | a header that holds a key (needs `credential_source`, see below) |

| Strategy | Checks |
|---|---|
| `SessionStrategy()` | the secret of a session |
| `TokenStrategy()` | the secret of an API token or an access token |
| `JWTStrategy()` | a JWT access token that this `Auth` issued |
| `BasicStrategy()` | a user name and a password, like `authenticate` |

When the login throttle asks an HTTP Basic client to wait, FastAPI returns `429 Too Many Requests`. Starlette gives the same answer with Beanie's `on_error` callback configured on `AuthenticationMiddleware`. The `Retry-After` header gives the delay in seconds, rounded up. For example, a delay of 1.25 seconds gives `Retry-After: 2`.

```python
from beanie.auth import (
    Auth, Backend, BearerTransport, CookieTransport, JWTStrategy,
    MFARealm, SessionStrategy, TokenSettings, TokenStrategy,
)

auth = Auth(
    user_model=Account,
    tokens=TokenSettings(
        backends=[
            Backend(CookieTransport("sid"), SessionStrategy()),
            Backend(BearerTransport(), JWTStrategy()),
            Backend(BearerTransport(), TokenStrategy()),
        ],
    ),
    mfa=MFARealm.disabled(),
)
```

The first backend that knows the credential wins. If you set none, `Auth` uses the cookie `beanie_session` with sessions, and `Bearer` with tokens. A token in a URL is not supported, because URLs end up in logs.

You can implement your own transport, strategy, HTTP transport, or social authenticator using these contracts:

- **Transport:** defines `scheme` (`"cookie"`, `"bearer"`, `"basic"`, or `"header"`) and `extract(request)`. Whether a browser attaches the credential automatically is inferred from the transport (Basic) and `credential_source="gateway"`, never from the strategy.
- **Strategy:** defines `async identify(auth, credential, request) -> Identified`, where `auth` is typed as `beanie.auth.AuthSessions`. Never raise on refusal and never return `None`. `Backend(transport, strategy)` validates members at construction and raises `AuthSetupError` with a hint if one is missing or misspelled.
- **HTTP transport (`transport=`):** `ExternalJWTStrategy.from_url`, `GitHub`, `Google`, and `OIDC` accept any `beanie.auth.transport.AsyncTransport` (`handle_async_request` and `aclose`, such as `httpx2.MockTransport` in tests). `SigningKey` is built via `generate`, `from_pem`, or `from_jwk` (its constructor takes `beanie.auth.keys.JoseKey`). These are static typing protocols - Beanie does not validate them at runtime, so a wrong object fails with Python's own error on first use.
- **Social provider (`Authenticator`, see [SSO, OAuth & OIDC](sso-oidc.md)):** defines `name`, `identify(proof)` (returns the user or `None`), and optional markers checked when `Auth` is built: `redirect = True` with `start(redirect_uri)` for redirect logins, and `logout = True` with `logout_request` for back-channel logout tokens (both `False` or absent otherwise).

### Where a header credential comes from

A `Backend` with `HeaderTransport` must say how the header reaches the app, because the check that protects a request that changes something depends on it:

```python
from beanie.auth import Backend, HeaderTransport

Backend(
    HeaderTransport("X-User"),
    MyGatewayStrategy(),
    credential_source="gateway",
)
Backend(
    HeaderTransport("X-Api-Key"),
    ApiKeyStrategy(),
    credential_source="client",
)
```

- `credential_source="gateway"`: a proxy adds the header on its own, also to a request that a page of another site made the browser send. The adapters ask that a request that changes something comes from your own page (see [Behind a gateway: the signed assertion](#behind-a-gateway-the-signed-assertion)). Use it for `ExternalJWTStrategy` behind a gateway.
- `credential_source="client"`: the client sends the header on purpose, such as `X-API-Key`. A page of another site cannot add it without a CORS check, so nothing is asked.

There is no default: a header backend with no `credential_source` raises `AuthSetupError` ("say credential_source=gateway or client"), so a gateway header never loses its cross-site check by a guess. HTTP Basic is always a gateway kind of credential; a cookie and a bearer token take no setting, and giving one raises `AuthSetupError` too.

### The Session challenge

A 401 has a `WWW-Authenticate` header. Beanie takes the scheme from the first backend that has one: `Bearer`, then `Basic`. An app that has only a Beanie cookie, or only a header that a client sends on purpose, has no standard scheme to name, so the answer is 401 with `WWW-Authenticate: Session`. `Session` is the scheme of this package, not a registered one: it says "sign in to get a session", with the way to do it up to your app (a login page, a route). FastAPI and Starlette, and the link routes of the OAuth service, take the value from the same helper and always give the same answer for the same backends.
