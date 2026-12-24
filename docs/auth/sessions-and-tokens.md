# Passwords & Sessions

This guide covers user identifiers, password hashing and brute-force throttling, session and token policies, token limits, account deactivation, and signed reset/verification/magic links.

For initial `Auth` setup and settings, see [Auth Overview & Quick Start](../batteries/auth.md). For JWT access tokens, asymmetric signing keys, JWKS, external JWTs, API gateways, and custom transports and strategies, see [JWT & API Tokens](tokens.md).

## Users and how they log in

A user has no required login field. How a person is recognised is kept beside the user as **identifiers**. One user can have several.

| Kind | Stored as | Rules |
|---|---|---|
| `Identifiers.email()` | trimmed and lowercased | must look like an address and contain no Unicode control (`Cc`) or format (`Cf`) characters after trimming |
| `Identifiers.username(min_length=3)` | case folded | letters a to z, digits and `. _ -` |
| `Identifiers.phone()` | `+` and digits | international, 8 to 15 digits |
| `IdentifierKind(...)` | yours | a function that normalises and a function that checks; raise `ValueError` or `IdentifierError` for a bad identifier: a plain `ValueError` becomes an `IdentifierError` (the login is refused, `register` answers 422 with your text), a pydantic `ValidationError` is not translated |

```python
auth = Auth(
    user_model=Account,
    identifiers=[Identifiers.username()],
    mfa=MFARealm.disabled(),
)
```

`authenticate` tries the text you give against every kind that this `Auth` knows, so a person can type a username or an e-mail in one box.

Previously accepted email identifiers with embedded control or format characters can no longer be used for email lookup. Review and update any affected identifiers before relying on email login.

Your own fields go on a subclass of `User`. A user has `is_active`, `roles` (the names of the roles), `created_at`, `last_login` and an optional `password_hash` (`Sensitive[str] | None`, redacted in `repr()`, `str()`, and JSON dumps; call `.reveal()` for the raw hash). There is no superuser flag: a person is an administrator when they hold the built-in role `ADMINISTRATOR` (see [Roles and rights](../batteries/auth.md#roles-and-rights)). A person who only uses a provider such as Google has no password.

You can also use any concrete `id` type on your `User` subclass (`UUID`, `str`, `int`, or a custom type) - `User`, `Identifier`, `Token`, `SocialAccount`, and `MFA` all normalize and store `user_id` using that type. Declaring `id: Any` is refused at `init_beanie()` with `ModelError`:

```python
from uuid import UUID, uuid4
from pydantic import Field
from beanie.auth import User


class Account(User):
    id: UUID = Field(default_factory=uuid4)
    company: str | None = None
```

`register` checks every identifier, checks the password, and makes the user. If anything is wrong nothing is left behind: it raises `IdentifierError`, `IdentifierTakenError` or `WeakPasswordError`. Two registrations of the same address at the same moment make one user.

Several collections are written by one call (the user and its identifiers, login token rows, or back-channel logout rows). Because Beanie works on a standalone MongoDB without multi-document transactions, each flow uses a fixed write order and rolls back on any failure (not just duplicate keys):

- **`register`:** deletes the identifier rows and the user it just wrote.
- **`login`:** revokes the newly stored tokens if the last-login write or `on_login` hook fails.
- **Back-channel logout:** ends sessions first and consumes the `jti` afterwards, so a provider retry after a failure is not refused.

Crash limits: if the process is killed mid-call, cleanup cannot run. A crashed `register` can leave an orphan user with no identifiers (it cannot log in, and the address remains free to register). A crashed `login` can leave an undelivered stored token that expires on its own, or an unstored JWT that remains valid until `exp` unless the deny list is enabled. The caller always receives the original error; any cleanup failure is only logged.

Select the fields your application accepts from the request and pass them explicitly to `Auth.register`. The application can also supply trusted user-model fields as keywords. In this example, the request supplies the e-mail, password and company, and the application assigns the `viewer` role.

```python
# run db
initial_roles = ["viewer"]
user = await auth.register(
    identifiers={"email": request_data["email"]},
    password=request_data["password"],
    company=request_data.get("company"),
    roles=initial_roles,
)
```

`Auth.register` manages `password_hash` internally and raises `AuthSetupError` from `beanie.exceptions` if you pass it as a keyword argument. Use `password=` to set the user's password.

## Passwords

Passwords are hashed with scrypt from the standard library, in threads, so a login does not block your event loop. The default cost is the one current guidance asks for (N=2**17, r=8, p=1): about half a second and 128 MB for each login check, so ten logins at once use about 1.3 GB. `PasswordHasher.verify(password, stored)` answers with a `Verification`: `ok` says whether the password is right, and `needs_rehash` says that the stored hash is right but was made with other settings or by another system, so it should be replaced. Hashes made with a lower cost are replaced at the next right login. On a small machine, pass `PasswordHasher(scrypt_n=2**15)` (about 32 MB). A password must have 10 to 1024 characters. You can change the policy:

```python
from beanie.auth import Auth, MFARealm, PasswordHasher

auth = Auth(
    user_model=Account,
    hasher=PasswordHasher(min_length=12),
    mfa=MFARealm.disabled(),
)
```

If the name is unknown, `authenticate` still does one hash check, so the time it takes tells nothing about which names exist.

Too many wrong passwords lock that `(name, address)` pair or address and make `authenticate` raise `TooManyAttemptsError` (with the wait time in seconds):

- **Per-pair lock:** scoped to `(name, address)`, so an attacker targeting your administrator only locks their own address while the admin can still log in from elsewhere. When `authenticate` gets no `address`, the name itself is the key.
- **Distributed slow-down:** after `per_user` failures from any addresses, the name is not locked but delayed by `slow_delay` seconds (2 by default) after each wrong guess.
- **Reset on success:** a valid password clears the name and all its pairs.

By default, counters live in the user model's database (`MongoThrottle`, created on first login - call `init_beanie` first) and are shared across workers. For a single process, you can count in memory instead:

```python
from beanie.auth import Auth, LoginThrottle, MFARealm, MongoThrottle

auth = Auth(
    user_model=Account, throttle=LoginThrottle(), mfa=MFARealm.disabled()
)  # one process only
auth = Auth(
    user_model=Account,
    throttle=MongoThrottle(database, per_user=5),
    mfa=MFARealm.disabled(),
)
```

The check and the count of one try are one step (`attempt`), so ten parallel requests with a wrong password cannot pass the limit of `per_user`: exactly `per_user` of them are checked, the others get `TooManyAttemptsError`. The second factor and the password for starting an enrollment are counted the same way. Two instances on one database share the count: five wrong passwords from one address on either one lock that pair on both, and a right login on either one clears it.

Behind a reverse proxy, the client address is the proxy's address unless your application server is configured to trust it. Beanie reads only the connection address supplied by the server and never reads forwarded headers directly, so clients cannot spoof their address.

With uvicorn (and `beanie mcp`, which accepts the same flags), trust only your proxy's IP:

```bash
uvicorn app:app --proxy-headers --forwarded-allow-ips=10.0.0.2
```

Uvicorn then rewrites the client address from `X-Forwarded-For` only for requests arriving from a listed proxy. Without this, every user behind the proxy shares one `per_address` counter (30 by default), and 30 wrong passwords lock all logins for the window. When an address hits its limit, Beanie logs a warning on `beanie.auth` naming both options.

| | `LoginThrottle` (one process, by choice) | `MongoThrottle` (default) |
|---|---|---|
| Counts in | process memory | collection `_beanie_login_throttle` (`collection=` changes it) |
| Instances | each its own | all share |
| Window | sliding: old failures drop out one by one | fixed: starts with the first failure, ends `window` seconds later |
| Cost | none | a few database calls per login |
| Old entries | dropped when their window ends | removed by the time-to-live index |

Before lookup, a built-in email identifier uses the same trimmed, lowercased address for lookup and counting. Email spellings stored as distinct identifiers have separate counters. Older email counters expire at the end of their existing window. Other names are folded with NFKC and case folding, so `Alice`, `ALICE` and the full-width spelling are one name, and `straße` and `strasse` count together.

A wrong password is counted on the account that was found, however its name was typed, so five wrong passwords from one address lock that account for that address, and from any address they slow it down. An address counts as one with its IPv4 form (`::ffff:10.0.0.5` is `10.0.0.5`) and an IPv6 address counts by its /64 network (a holder of a /48 has 65 536 such networks, so the address limit slows one machine, not a large network of them; the limit per name stays). A name longer than 254 characters is refused before it is folded and counts as one wrong try of the address.

Use `LoginThrottle` for one process, `MongoThrottle` for several. A time-to-live index removes finished windows. You can pass your own object (for example on Redis) that follows the `Throttle` protocol, each method plain or `async`:

```python
from beanie.auth import AttemptAllowed, AttemptDeferred


class MyThrottle:
    def attempt(
        self, user, address
    ):  # check the limit and count one try, in one step
        return (
            AttemptAllowed()
            if free(user, address)
            else AttemptDeferred(seconds=30)
        )

    def failed_address(
        self, address
    ): ...  # one wrong try of an address, no name
    def wait(
        self, user, address
    ): ...  # seconds to wait, 0 when free (read only)
    def failed(
        self, user, address
    ): ...  # count one try (a registration, say)
    def succeeded(self, user): ...  # a right password: give the tries back
```

`attempt` must be atomic across your workers (a conditional update, a script): two requests that ask for the last try must not both get `AttemptAllowed()`. A throttle without these methods is refused when `Auth` is made, with a hint. The admin panel takes the same objects through `create_admin_app(..., limiter=...)`.

To change a password use `await auth.set_password(user, "a new long password")`. When a signed-in user changes their own password, confirm their presence first so a borrowed session cannot take over the account:

```python
await auth.confirm_presence(
    user,
    current_password,
    principal=principal,
)
fresh = await auth.set_password(
    user,
    "a new long password",
    keep=session_secret,
)
```

`password` is required when the account has one; for a passwordless account, `principal=` checks that the session itself logged in within the last 10 minutes.

What `set_password` revokes:

- **Stored credentials:** ends all sessions and stored access/refresh tokens of the user.
- **JWT access tokens:** a JWT access token is not stored, so `set_password` moves the user's `tokens_valid_after` boundary to now (whole seconds). Any JWT issued in an earlier second is rejected, while one issued in the same second as the change still works because `iat` has one-second resolution. Disabling MFA or regenerating recovery codes moves `tokens_valid_after` the same way.
- **Keeping the current device (`keep=`):** pass the caller's session, access, refresh, API token, or JWT secret as `keep` to keep that login (and its refresh token) alive while ending all other logins (matching Django and allauth with `LOGOUT_ON_PASSWORD_CHANGE = False`). Because `tokens_valid_after` moves past an existing JWT, `set_password` returns a new `Issued` JWT (same limit, policy, and expiry) for the caller to send back; for any other secret it returns `None`. An invalid `keep` raises `TokenError` and changes nothing. Omit `keep` for an admin reset so every login ends.
- **API tokens:** kept by default; pass `revoke=(SESSION, ACCESS, REFRESH, API)` to end them too. The admin panel and MCP password pages expose this as "Also end my API tokens" (off for self-service changes, on by default for admin resets).

## Sessions and tokens

Everything that can be ended is a row of one collection, `Token`. The row keeps only the SHA-256 of the secret, so a copy of the database cannot be used to log in. A policy says what a login hands out:

```python
from datetime import timedelta

from beanie.auth import (
    AccessRefresh, Auth, Bearer, MFARealm, Session, TokenSettings,
)

auth = Auth(
    user_model=Account,
    tokens=TokenSettings(
        policies={
            "web": Session(
                idle=timedelta(hours=2), absolute=timedelta(days=14)
            ),
            "script": Bearer(ttl=None),
            "mobile": AccessRefresh(
                access_ttl=timedelta(minutes=15),
                refresh_ttl=timedelta(days=30),
            ),
        },
    ),
    mfa=MFARealm.disabled(),
)
```

| Policy | What `login` gives | Use it for |
|---|---|---|
| `Session` | a random secret for a cookie. The end moves on at every request, up to the absolute limit | browsers |
| `Bearer` | a long lived token, with a name, shown once. `ttl=None` means no end | scripts and services |
| `AccessRefresh` | a short access token and a long refresh token | mobile apps and single page apps |

`Auth.login` returns `Issued` on success or `LoginRefused` when it deliberately refuses a login, such as for an inactive user. Both types are available from `beanie.auth`. Check the result before using the credentials. An override can return `LoginRefused()` to decline a login without supplying any account or credential details. Application hook exceptions propagate. The real MFA challenge still raises `SecondFactorRequiredError` with the pending login.

```python
from beanie.auth import Issued

issued = await auth.login(user, policy="mobile")
assert isinstance(issued, Issued)  # the example expects success
issued.token            # the access token
issued.refresh_token    # the refresh token
issued.expires_at       # when the access token ends

issued = await auth.refresh(old_refresh_token)    # the old one is used up
```

The refresh token changes at every use. If a refresh token that was already used comes again, somebody holds a stolen copy. `refresh` then raises `TokenReusedError` and ends every token of that login.

`refresh` can also return a `RefreshRetry`, with no data in it. It means: the token is valid, but the storage was so slow that the new JWT access token had run out before the pair could be handed over. No pair was issued and the same refresh token works again, so wait a little and send it again:

```python
issued = await auth.refresh(token)
if isinstance(issued, RefreshRetry):
    ...  # try again with the same token after a short wait
elif issued is None:
    ...  # the token is wrong, ended or the person is not active
```

A login that was ended on its own while the rotation ran (by `logout`, a password change or `revoke_all`) is never brought back: `refresh` returns `None` then. If the write that gives the token back fails too (the process stops, the network is gone), the token stays used up, the next try ends the login as a reuse and the person signs in again.

Other things you can do with tokens:

```python
await auth.logout(
    secret
)  # end one token; an access or refresh token ends its whole login
await auth.revoke_all(user)  # end all of a user
await auth.revoke_all(user, kinds=["session"])
await auth.tokens(user)  # the active ones, for a list of devices
```

If you set no `policies`, `Auth` has three: `web` (a session), `api` (a bearer token) and `mobile` (access and refresh). Policy durations must be positive `timedelta` values. A session's idle timeout must be at most its absolute limit. `Bearer(ttl=None)` has no expiry, and `AccessRefresh` accepts `"opaque"` or `"jwt"` as its `access_format`.

For a `Bearer` policy, pass a future, timezone-aware `datetime` as `expires_at` to set an explicit end time in `await auth.login(user, policy="script", expires_at=...)`. When both `ttl` and `expires_at` are set, the token ends at the earlier time.

Secrets start with a prefix that tells what they are, so that a leak is easy to find: `bns_` for a session, `bna_` for an API token, `bnt_` for an access token, `bnr_` for a refresh token. You can choose your own nonempty text prefix for a kind, for example `Auth(tokens=TokenSettings(prefixes={"api": "myapp_"}))`. When JWT is configured, a prefix with exactly two dots is refused because it shares the JWT form. A secret with another prefix is not looked up at all.

### The limit of a token

A token may carry a limit. A limit only narrows: what a request may do is what the person may do, cut down to what the limit names. A limit is a `TokenLimit`: a ceiling of the mode (`read-only`, `no-delete` or `full`), the rights it names, and, optionally, a list of collections it may reach (see [Roles & Access](../batteries/roles.md) for `Name` and `Prefix`). A token with no limit narrows no data rights, and a token is never an administrator (administrator rights are exercised only by a session). A limit that names no right holds nothing.

```python
from beanie.platform.access import Mode

secret = await auth.create_token(
    user,
    mode=Mode.READ_ONLY,
    rights={Post.READ},
    collections=None,        # or [Prefix("Order")]: only these collections
    name="reports",
    policy="script",         # defaults to "api"
)
```

`create_token` uses `policy="api"` by default (matching the default `TokenSettings` policies); if you defined custom `policies` without `"api"`, pass `policy=...` (such as `policy="script"` above) or define an `"api"` policy. `create_token` returns the secret once. Before creating an API token on behalf of a signed-in user, call `await auth.confirm_presence(user, current_password, principal=principal)` so a borrowed session cannot mint a long-lived token that outlives a password change. A person gives only what they hold: a right the person does not hold is refused at once with `AuthSetupError` and a hint; a right the person loses later is taken away from the token when it is read. A token never carries the right to the direct notebook (the notebook is opened by the person), and it never makes its person an administrator: a token of an administrator holds the rights it names and nothing more.

`login` takes the same limit (`auth.login(user, policy="mobile", limit=TokenLimit(...))`). At the edge, in the stored row of the token and in the claims of a JWT, the limit is written as one text and one list:

```json
{"scope": "read-only post.read", "collections": [{"prefix": "Order"}]}
```

The text starts with the mode and goes on with the names of the rights, sorted, so the same limit is always the same text. The list of collections is written only when there is one: `[]` means no collection at all, a missing key means the collections of the person. A word that no enum of the `Auth` has is refused with the way out (see [Why `right_types`](../batteries/auth.md#why-right_types)); a legacy wildcard or colon pattern is refused with a hint that collections go in an `AccessRole`.

### When a person leaves: what ends, and when

Set `is_active` to false on the user. The person is read on every request, so from the next request nothing of theirs works: a session, an API token, an opaque access token, a refresh token (it gives nothing), a JWT access token (even with the deny list off, though it still has minutes of life), a password login and HTTP Basic. A new login is refused too.

```python
await user.set(
    {User.is_active: False}
)  # the next request of the person is refused
await auth.revoke_all(user)  # and every stored credential is ended for good
```

Do both when the leaving is final. Without `revoke_all`, a credential that is still in its life works again when the person is enabled, because disabling is not revoking. A JWT access token is the exception in the other direction: `revoke_all` cannot end it (it is not stored), so it stops at once only while the person is disabled, and after enabling it works until its own end (or until it is on the deny list).

The same holds for a signed assertion of a gateway checked with `ExternalJWTStrategy` (it reads the person on every request), and a disabled person gets no password reset link and no magic link either: both check `is_active`.

What stays is the provider side. Beanie cannot know that your identity provider disabled someone until that person, or the provider, tells it. Until then a valid session of that person lives as long as its policy says. So choose short lives for a company, for example:

```python
Auth(
    ...,
    tokens=TokenSettings(
        policies={
            "web": Session(
                idle=timedelta(minutes=15), absolute=timedelta(hours=8)
            ),
            "mobile": AccessRefresh(
                access_format="jwt", access_ttl=timedelta(minutes=5)
            ),
        },
    ),
    mfa=MFARealm.disabled(),
)
```

With these numbers a person who is disabled at your identity provider, and not yet in your app, loses the web session within 15 minutes of the last use and at most 8 hours after the login, and a JWT access token within 5 minutes (a minute more for the difference of clocks).

## Links: reset, verify, magic link

Signed links are not stored. They need `Secrets` (see [Secrets and their rotation](../batteries/auth.md#secrets-and-their-rotation)), each secret at least 32 bytes.
Omit `secrets` to leave signing unconfigured. An empty or too-short secret raises `AuthSetupError` when you construct `Auth`.

```python
from beanie.auth import Auth, LinkSettings, MFARealm, Secrets

auth = Auth(
    user_model=Account,
    secrets=Secrets(current="a secret of at least 32 bytes"),
    links=LinkSettings(
        on_reset_requested=lambda user, link: send_mail(user, link),
    ),
    mfa=MFARealm.disabled(),
)

await auth.request_reset(
    "ann@example.com"
)  # calls your function, if the user exists
user = await auth.reset_password(
    link, "a new long password"
)  # None if the link is no good
```

- `request_reset` always returns `None`, so nobody learns which names exist. Beanie sends no e-mail, you do it in `on_reset_requested`. A reset link binds to the current password state using a stamp keyed by the `Auth` secret.
- `reset_password` requires a password-bound link. For direct issuance, use `issue_link(user, "reset", ttl=ttl, bind="password")`. Reissue any outstanding unbound reset links through `request_reset` or direct issuance with `bind="password"`.
- A password change invalidates links bound to the previous password state. A weak new password raises `WeakPasswordError` and leaves the link as it was.
- A reset ends the sessions, the access and refresh tokens, the JWT access tokens and, by default, the API tokens of the person: `reset_password(link, password, revoke_tokens=False)` leaves the API tokens. The links to providers (social accounts) are not touched.
- If two requests redeem the same reset link at the same time, one succeeds and the other returns `None`: the new password hash is written only if the old one is still stored, so the second request writes nothing and ends no login.
- The write that tells the winner from the loser needs a collection of users that answers a write. The new password hash and the boundary `tokens_valid_after` that ends the JWT access tokens are written together in one write (`set_password` does the same), so the `Update` actions of your user model run once per change and a write that fails changes neither. With a write concern of `w=0` `reset_password` raises `UsageError` (before the password is hashed) and writes nothing. A write to the row of the user at the same moment, also with `use_revision`, does not stop a good reset, and a user who is deleted at that moment makes it return `None`.
- `on_verify_requested`, `request_verification(user, "email")` and `verify_identifier(link)` do the same for confirming an e-mail address: `verified_at` is set on the identifier.
- `issue_link(user, "magic", ttl=..., bind="last_login")` makes a link of your own purpose. `bind="last_login"` ends it at the next login, `bind="password"` at the next password change.

### Delivery of reset and verification messages

`request_reset` and `request_verification` wait for your hook: when they return, `on_reset_requested` or `on_verify_requested` has finished. A hook that sends mail takes hundreds of milliseconds for a known name and nothing for an unknown one, so a public endpoint that calls them directly lets a caller tell the names apart by the time of the answer. Beanie does not schedule the delivery for you. Put the request in your own queue first, answer at once, and let your worker call `request_reset`. The worker owns the delivery and the retries:

```python
@app.post("/reset")
async def reset(body: ResetBody):
    await queue.enqueue("reset", email=body.email)
    return {"status": "accepted"}   # the same answer for every name


async def worker(job):
    await auth.request_reset(job["email"])   # calls your hook; retry here
```

A success answer of the endpoint means that your app accepted the job, not that a mail was sent.

`Signer.peek(token, purpose, now)` reads such a value without using it up: it gives a `LinkPayload` (`purpose`, `subject`, `expires_at`, `data`, and the `bind` and `stamp` of a bound link), or `None` when the value is wrong, of another purpose or expired.

`issue_link` and `issue_state` raise `AuthSetupError` if the signed value is longer than 2048 characters. Pass less data to keep the signed value within the limit.
