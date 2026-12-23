# SSO & OIDC Overview

Sign users in with Google, Google Workspace, GitHub, Microsoft Entra ID, Okta, Auth0, Keycloak, or any OpenID Connect (OIDC) identity provider.

All provider classes live in `beanie.auth.oauth`. `Auth` handles the account linking, session issuance, and role synchronization, while the provider class handles the redirect, PKCE challenge, authorization code exchange, and ID token verification.

For step-by-step console setup, environment variables, and runnable Beanie code for each provider, see [Provider Setup Guides](sso-providers.md). For initial `Auth` setup, see [Auth Overview & Quick Start](../batteries/auth.md).

## Install

Install the base OAuth/OIDC extra for `Google`, `GitHub`, and generic `OIDC`:

```shell
pip install "beanie[auth-oauth]"
```

For enterprise provider presets that verify ID tokens using each provider's official SDK, install the matching extra:

| Provider | Class | Extra | Verification library |
|---|---|---|---|
| Google | `Google` | `beanie[auth-oauth]` | Built-in OIDC (`joserfc`) |
| Google Workspace | `GoogleWorkspace` | `beanie[auth-google]` | `google-auth` |
| GitHub | `GitHub` | `beanie[auth-oauth]` | GitHub REST API (`httpx2`) |
| Microsoft Entra ID | `Entra` | `beanie[auth-entra]` | `msal` + built-in OIDC |
| Okta | `Okta` | `beanie[auth-okta]` | `okta-jwt-verifier` |
| Auth0 | `Auth0` | `beanie[auth-auth0]` | `auth0-python` |
| Keycloak | `Keycloak` | `beanie[auth-keycloak]` | Built-in OIDC (`joserfc`) |
| Any OIDC provider | `OIDC` | `beanie[auth-oauth]` | Built-in OIDC (`joserfc`) |

## OIDC discovery and client behavior

See [Provider Setup Guides](sso-providers.md) for complete setup instructions for Google, Google Workspace, GitHub, Microsoft Entra ID, Okta, Auth0, Keycloak, and generic `OIDC`.

There is no `trust_email` argument on any preset: a person is always linked by the stable `(provider, subject)` identifier of the provider, never by an e-mail address alone.

The issuer of an `OIDC` provider is checked against a configured value, never against the discovery document itself. With the standard address (ending in `/.well-known/openid-configuration`) the issuer is the address without that ending. With another address you must give `issuer="https://..."`, or the setup is refused. The keys of the provider are fetched again after an hour, and when a token names an unknown key.

Beanie caches a valid discovery document for an hour and shares one discovery fetch among concurrent lookups for the same provider instance. If discovery fails, Beanie reports the provider error during a short retry pause. The next lookup after that pause retries discovery.

Beanie form-encodes the client id and secret separately before building the HTTP Basic header, as specified in RFC 6749 section 2.3.1. When the provider lists `client_secret_post` without `client_secret_basic`, Beanie sends the credentials as fields in the request form. The requests to the provider use the proxy of the environment (`HTTPS_PROXY`, `NO_PROXY`), read at most one million bytes, and take at most 30 seconds each.

## Login with a provider

`Auth` has the part of social login that does not depend on the provider. A provider module does the round trip (the redirect, the code) and says who the person is as a `ProviderIdentity`. `OAuthService.begin(name)` gives a `Begun`: the redirect `url`, the `cookie` to set and its `max_age`. `OAuthService.finish(...)` gives a `Finished` (from `beanie.auth.oauth`, a frozen model built by name): the `user`, the `issued` login (`None` when an account was linked), the `next_url`, `linked` and the `policy`. A provider is any object with a `name` and `async identify(proof)`, and the markers `redirect` and `logout` when it has `start` or `logout_request`.

```python
issued = await auth.login_with("google", proof, policy="web")
```

If the person is known, they log in. If not, the **link policy** decides. By default both switches are off (`LinkPolicy()` has `create=False` and `link_by_email=False`), so an unknown person is refused until the application turns them on by name:

```python
from beanie.auth import LinkPolicy, MFARealm, SocialSettings

auth = Auth(
    user_model=Account,
    social=SocialSettings(
        authenticators=[google],
        link_policy=LinkPolicy(create=True, link_by_email=True),
    ),
    mfa=MFARealm.disabled(),
)
```

- `create` (default `False`): make a new user.
- `link_by_email` (default `False`): attach the provider account to an existing user when both verified the same e-mail. If linking is enabled and the matching local e-mail is unverified, `login_with` raises `IdentityConflictError`.

Every OAuth/OIDC provider (`OIDC`, `GitHub`, `Google`, `GoogleWorkspace`, `Entra`, `Okta`, `Keycloak`, `Auth0`) also accepts a per-provider `link_by_email: bool | None = None` override: `None` (the default) inherits `Auth`'s `LinkPolicy.link_by_email`, `False` disables automatic e-mail linking for that provider, and `True` enables it for that provider while still requiring both the provider e-mail and the local e-mail to be verified.

A user who is logged in can `link_account(user, identity)` and `unlink_account(user, "google")`. The last way to log in cannot be removed.

## The routes

| Route | What it does |
|---|---|
| `GET /oauth/{provider}/login` | sends the person to the provider. `?next=/orders` is where to go after |
| `GET /oauth/{provider}/callback` | where the provider sends the person back. This is the address you register at the provider |
| `POST /oauth/{provider}/link` | for a signed in person: link one more account. Body `{"password": "..."}`; the answer is `{"url": "..."}`, the address of the provider to send the person to |
| `POST /oauth/{provider}/unlink` | for a signed in person: remove a linked account |
| `POST /oauth/{provider}/backchannel-logout` | for the provider: it ends a session (only with `Auth(social=SocialSettings(logout_jti_model=...))`) |

If a valid local return path makes the signed OAuth state too large, the login and link routes respond with HTTP 400 and a hint to shorten the return path. They leave the flow cookie unset and skip the redirect to the provider. Direct callers of `OAuthService.begin()` can catch `UsageError` for this input error.

The address you register at the provider is `base_url + /oauth/{provider}/callback`, for example `https://app.example.com/oauth/google/callback`. It is built from `base_url`, never from the request, so a forged `Host` header cannot change it. Change the start of the path with `oauth_router(prefix="/auth/social")`, and include the router without another prefix, or the registered address will not match.

For Starlette the same thing is `oauth_routes(auth, base_url=...)` from `beanie.auth.starlette.oauth`. It needs `AuthenticationMiddleware` with `StarletteBackend`, as the rest of the Starlette adapter does, and the Starlette app mounting `oauth_routes(...)` must call `add_beanie_error_handlers(app)` from `beanie.auth.starlette` so domain refusals and other Beanie errors serialize as structured JSON error responses (`{"detail": {"message", "hint", "code"}}`).

The provider name is part of the route and is stored with every linked account. `Google` is `google`, `GoogleWorkspace` is `google-workspace`, `GitHub` is `github`, `Entra` is `entra`, `Okta` is `okta`, `Auth0` is `auth0`, `Keycloak` is `keycloak`, and `OIDC` needs a name you choose. Never rename it after launch: the stored accounts would no longer match. To change a built-in name from the start, pass `name="gmail"`.

## SAML: use an OIDC broker

Beanie does not speak SAML. A SAML response is XML with a signature inside it, and checking that signature needs a native library (xmlsec) and has a long history of wrapping and canonicalization bugs in every implementation. Beanie does the sign-in flows it can check completely and simply, and for the rest it asks you to put a broker in front.

Most providers speak OIDC directly (Entra, Okta, Auth0, Google, Keycloak), so use that. For a provider that offers SAML only, run an **OIDC broker** between the two: Keycloak or Dex talks SAML to the provider and OIDC to your application. In Beanie it is an ordinary `OIDC(...)` provider, with the address of the broker as the discovery address, and groups arrive as a claim you map to roles as below. The broker, not Beanie, then holds the SAML trust. An optional extra for SAML may come later, only if customers ask for it.

## Roles from the groups of the provider

The groups of a person at the provider (the claim `groups`) can become roles of the user. Give the provider a map of group to role. It is plain data:

```python
OIDC(
    "okta",
    discovery_url="https://example.okta.com/.well-known/openid-configuration",
    client_id="...",
    client_secret="...",
    group_roles={"admins": ADMINISTRATOR, "engineering": DEV},
)
```

The values are `Role` objects (here `DEV = Role(name="dev", rights={Post.READ})`, and the built-in `ADMINISTRATOR`). A text such as `"admin"` is refused with a hint: the claim of the provider carries no rights, so a group can only name a role you defined. The user keeps the names of the roles (`user.roles`), so the roles must exist in your `RightsSettings` or in the database. When several groups match, the person holds all matched roles, and their data rights merge as described in [Roles & Access](../batteries/roles.md#sso-group-sync).

The same two arguments exist on `Create` for tokens of another service: `Create("idp", group_roles={...})`. `groups_claim="roles"` reads another claim (Okta, Cognito, Auth0 and Keycloak name it differently; the provider needs a groups claim configured).

What the provider reads from the groups goes into `ProviderIdentity(...)` as a `RoleSync`: `managed` are the roles the map can give (only these are ever changed by a login) and `granted` are the managed roles the person has now.

The rules, all of them:

- Only the roles that are values of the map are managed. A role you set by hand under another name is never touched. A role set by hand under a name of the map is managed: the name decides.
- At every login (for `Create`, at every request) the managed roles are replaced by what the groups say. A person removed from a group loses the role at the next login. Roles of a session already issued do not change until the next login, so end the sessions of a person you removed (`auth.revoke_all(user)`).
- No claim, or an empty list, means no managed roles. The claim is read only from the verified `id_token` (or from the verified token for `Create`), never from the userinfo address.
- A claim that is not a list of text, a list of more than 500 groups, and the marker of an overage are errors, never a guess. Entra sends `_claim_names` instead of the list when a person has more than 200 groups: the login is refused with a text that says so. Give the application only the groups it needs at Entra.
- Group names are compared exactly, upper and lower case are different names. Entra sends the object id of a group, so put the id in the map.
- With `keep_last_administrator=True` on `OIDC`, `Create`, or the `RoleSync`, the last administrator who can sign in keeps the role (see below).

**The last administrator.** A sync does not look at it unless `keep_last_administrator=True` is set on `OIDC`, `Create`, or the `RoleSync` (off by default; the admin panel and the MCP server own their accounts and keep the last administrator themselves). With it on, a sync never leaves the application with nobody who can administer it. 

A user counts as an administrator if the user holds the built-in role `ADMINISTRATOR`, is active and can sign in: has a password, a linked provider account or an active token. When a login would take an administrator role from a user and no other such administrator exists, the role **stays**. The login is not refused, the other managed roles still change, and Beanie writes one warning on the logger `beanie.auth`:

```text
the groups of user 66a1... no longer give the administrator role(s) admin, kept because this is the last administrator
```

The role stays until another administrator who can sign in exists. It is then taken at the next login of this user, like any other managed role. What to do when you see the warning: either the person really left the administrator group at the provider by mistake, so put the person back in the group, or the removal is intended, so first make another person an administrator (put another person in the administrator group at the provider, or give the role `ADMINISTRATOR` by hand to an emergency account), and the role goes at the next login. Fix it in the groups of the provider, not in the database: the next login would overwrite a hand edit of a managed role.

## What happens after the callback

The default is a browser: the library sets the session cookie and redirects to `next` (an own path, `/` by default). Only paths of your own site are accepted in `next`: `//evil.example`, a full address or a path with a backslash become `/`.

For a single page app or a mobile app you can ask for a token answer. Allow the policy and call the login with it:

```python
app.include_router(
    fa.oauth_router(base_url=..., policies=("web", "mobile"))
)
```

```text
GET /oauth/google/login?policy=mobile
-> the callback answers 200 with {"access_token": "...", "token_type": "bearer", "refresh_token": "..."}
```

Which one to use:

- **web** (a session cookie and a redirect): your pages are on the same site as the API.
- **mobile or another token policy** (a JSON answer): the client is an app, or a page on another site that holds the token itself. By default only `web` can be asked for.

The policy travels inside the signed cookie of the login, so the callback cannot be asked for a different one.

## Why a cookie, and what it protects

When a login starts, the library makes three random values: `state`, `nonce` and a PKCE verifier. They have to be kept until the person comes back from the provider, which can be on another process. They go into one cookie, `beanie_oauth`, signed with your `secret`, valid for 10 minutes. It is `HttpOnly`, `Secure` and `SameSite=Lax`, and its path is the prefix of the routes.

- **Why a cookie and not a database row.** Nothing is stored on the server, so any process can finish a login that another one started, and there is nothing to clean up.
- **Why `SameSite=Lax`.** The provider sends the person back with a normal link click (a top level GET). `Lax` cookies are sent on that, `Strict` ones are not, so with `Strict` every login would fail. `Lax` still keeps the cookie out of requests made by other sites in the background.
- **What the three values do.** `state` ties the callback to the browser that started it (a forged callback has no matching cookie). `nonce` ties the ID token to this login. The PKCE verifier means a stolen code is useless without it.
- **The cookie is signed, not encrypted.** The person can read their own cookie, nobody else can change it. That is fine for these values because they only work together with the provider's code.
- **It is not single use.** The cookie holds `state` and `nonce` and there is no "once" kept on the server: the same cookie can be sent again until it ends in 10 minutes. What stops a replay of the callback is that the provider's code works only once (RFC 6749 section 4.1.2), so the replay gets a `provider_error`. This depends on the provider following that rule. The cookie is deleted after every outcome.
- **Behind a proxy.** The cookie is `Secure`, so the browser must reach the app over https. If a proxy ends https and talks plain http to your app, that is fine for the cookie, but `base_url` must still be the https address the person sees. For local work over plain http, use `base_url="http://localhost:8000"` and `FastAPIAuth(auth, browser_settings=BrowserSettings(cookie_secure=False))`.

## Errors

A failed login always ends in one of four codes, the constants `CANCELLED`, `SESSION_EXPIRED`, `PROVIDER_ERROR` and `ACCESS_DENIED` of `beanie.auth.oauth` (`CODES` is the tuple of the four). The web answer is a redirect to `error_url` with `?error=CODE` (for example `/login?error=cancelled`), the token answer is JSON `{"error": "CODE"}`. The reason is written to the log of the server and never sent to the client. No text from the provider is put into the address.

| Code | Reason | What to do |
|---|---|---|
| `cancelled` | the person pressed cancel at the provider | show the login page again, nothing is wrong |
| `session_expired` | the cookie is missing, older than 10 minutes or does not match the callback | ask the person to start again (cookies off, a second tab, a slow login) |
| `provider_error` | the provider answered with an error, or its answer failed a check | try again later; a repeat points to a wrong client secret or redirect address, see the log |
| `access_denied` | your own rules said no: no account may be made, the e-mail belongs to an unverified account, the user is switched off | show a general message. The reason is only in the log, so nobody can find out which e-mails have accounts |

`access_denied` has one HTTP status (403 in the token answer) whatever the reason. The error page must not need a sign in, it is the page of a person who is not signed in.

### Who is to blame: the error tree

Every error of `beanie.auth` says who is to blame, by its parent class:

| Parent | Who | Examples | What to do |
|---|---|---|---|
| `AuthSetupError` (a `UsageError`) | you, the operator | a wrong setting, a double enrollment of a secret, `UnsupportedHashError` | fix the code or the settings |
| `AuthRefusedError` | the person or the client | `WrongCodeError`, `BadCredentialsError`, `BadSecondStepError`, `UnauthenticatedError`, `NotAllowedError`, `ReauthenticationRequiredError`, `TooManyAttemptsError`, `IdentifierTakenError`, `IdentifierError`, `WeakPasswordError`, `TokenError`, `UnknownProviderError`, `UnknownPolicyError`, `LastSignInMethodError`, `MFAStateError`, `PasskeyError`, `OAuthError` | answer the client with `status`, `public_text` and `public_hint` |
| `AuthServiceUnavailableError` (an `ExternalError`) | a service outside, for example a provider key set, or the database in the middle of an import | `JWKSUnavailableError`, `ImportInterruptedError` | try again later: the answer is a 503 with a fixed text and `Retry-After` when the wait is known |

What a person or a client sent wrong is a refusal, never a setup error: a wrong second-factor code is a `WrongCodeError`, a weak password is a `WeakPasswordError`, and none of them is a `UsageError`, so `except ValueError` no longer catches them, and an `IdentifierKind` of your own turns a plain `ValueError` of its functions into an `IdentifierError` (a pydantic `ValidationError` is left as it is).

A refusal has these members: `status` (the HTTP status, for example 429 for `TooManyAttemptsError`, 409 for `LastSignInMethodError`, 403 for a wrong code), `public_text` and `public_hint`, fixed texts that are safe to show to the client, and `response_headers()` (`Retry-After` for `TooManyAttemptsError`, `WWW-Authenticate` for a refused login). `AuthServiceUnavailableError` has the same four members (`status` is 503, `retry_after` is the wait in seconds when it is known, for example the pause between two fetches of a key set). 

A refusal that has no fixed status takes it as the argument `status` (`NotAllowedError(404)`). The text of the exception itself is for the log and can name a person or a row, so a web answer never uses it. A few refusals are made with a text for the client (the CSRF checks, a weak password, a login name that is not valid, a wait): their own text and hint are the public ones.

The routers and the guards of `beanie.auth` (`fa.router()`, `fa.oauth_router()`, `fa.current_user()`, `fa.require()`, `requires()`, `oauth_routes()`) do not answer a refusal themselves: they raise the error, and the handler of `add_beanie_error_handlers(app)` answers it, the same way in FastAPI and in Starlette. A Starlette app imports it from `beanie.auth.starlette` (it needs Starlette only, no FastAPI); `beanie.fastapi` re-exports the same function. Call it once on the app that includes them, or a refusal reaches the server as an unhandled error. The body is `{"detail": {"message": ..., "hint": ..., "code": ...}}`, and the status is the one of the class:

| Error | Status | `code` | When |
|---|---|---|---|
| `BadCredentialsError` | 401 and `WWW-Authenticate` | `bad_credentials` | a wrong password or a person who does not exist (the same answer for both) |
| `BadSecondStepError` | 401 and `WWW-Authenticate` | `bad_second_step` | a wrong code, a pending login that is over, or a person who may no more sign in. The first step that asks for the second factor is a 403 `{"error": "mfa_required", "pending": ...}`, which is not a refusal body: it carries `pending`, a client contract, so it stays as it is and a client tells the two apart |
| `UnauthenticatedError` | 401 and `WWW-Authenticate` | `unauthenticated` | nobody is signed in or the credential was not accepted |
| `NotAllowedError` | 403 (the `status_code` of `requires`) | `not_allowed` | the person is known and the rights do not allow this |
| `CSRFError` | 403 | `csrf` | a change with a cookie and no CSRF token, or a request from another origin |
| `UnknownPolicyError` | 400 | `unknown_policy` | `?policy=` names a policy the route does not offer |
| `NoSecondStepError` | 404 | `no_second_step` | `POST /login/mfa` on an `Auth` without `MFA` |
| `UnknownProviderError`, `AccountNotLinkedError` | 404 | `unknown_provider`, `account_not_linked` | the OAuth routes |
| `WeakPasswordError`, `IdentifierError` | 422 | `weak_password`, `identifier` | `POST /register` |
| `ReauthenticationRequiredError` | 403 | `reauthentication_required` | `POST /oauth/{provider}/link` without the right password, or without a login of the last minutes for a person who has none |
| `TooManyAttemptsError` | 429 and `Retry-After` | `too_many_attempts` | a lock |
| `PasskeyError` | 403 | `passkey_failed` | passkey (WebAuthn) registration or authentication verification failed (wrong origin, `rp_id`, challenge, user verification, signature, or cloned `sign_count`) |
| `JWKSUnavailableError`, `ImportInterruptedError` | 503 (`Retry-After` when known) | `jwks_unavailable`, `import_interrupted` | an outside service is gone |

Any other `BeanieError` that is not a refusal (a setup error, for example) is a 500 with a fixed text and the full text in the log `beanie.web`, so an operator error is never shown to a client. A handler of your own for a more exact class wins. If you write your own adapter, answer with `error.status`, `error.public_text`, `error.public_hint` and `error.response_headers()` and nothing else. To send the wait of a `TooManyAttemptsError` in your own `Retry-After` header, use `beanie.exceptions.retry_seconds(wait)`: it rounds the wait in seconds up to a whole number, at least 1, the same number as the text of the error.

## Who is who: accounts and e-mails

A person is known by the pair `(provider, subject)`, the number or id the provider gives. It is never the e-mail, because an e-mail can change hands. Every login refreshes the stored copy of the name and the e-mail, but your own identifiers do not change because the provider changed something. Use the hook to react:

```python
async def on_provider_email_changed(user, old, new):
    await notify(user, f"Your Google e-mail is now {new}")


auth = Auth(
    ...,
    hooks=Hooks(on_provider_email_changed=on_provider_email_changed),
    mfa=MFARealm.disabled(),
)
```

When a person logs in for the first time, the link policy (above) decides. Linking by e-mail only happens when the provider says the address is **verified**: Google gives `email_verified` in the ID token, GitHub gives the primary address that GitHub has verified (the public address of the profile is not trusted).

An old address can be given to a new owner by an e-mail provider. Someone who gets your former address and verifies it with a provider could then be linked to your account, if you used that address for linking. For an application where this matters (money, personal data), leave linking by e-mail off, which is the default. People then log in with the provider they used the first time and link the others by hand while signed in:

```python
Auth(
    ...,
    social=SocialSettings(link_policy=LinkPolicy(create=True)),
    mfa=MFARealm.disabled(),
)  # link_by_email stays off
```

When an app configures more than one provider with different trust levels (for example, corporate SSO alongside a partner or social provider), enabling `LinkPolicy(link_by_email=True)` globally would let an untrusted provider auto-link to an existing user by e-mail. Use the per-provider `link_by_email` override to turn automatic e-mail linking off for untrusted/partner providers (`link_by_email=False`), or leave `LinkPolicy.link_by_email=False` and opt in only for a trusted provider (`link_by_email=True`):

```python
from beanie.auth.oauth import Entra, OIDC

corporate = Entra(
    tenant="contoso.onmicrosoft.com",
    client_id="...",
    client_secret="...",
)
partner = OIDC(
    "partner",
    discovery_url="https://partner.example.com/.well-known/openid-configuration",
    client_id="...",
    client_secret="...",
    link_by_email=False,
)
```

## Link and unlink

`POST /oauth/{provider}/link` starts a login in link mode for the person who is signed in, and answers `{"url": "..."}`: the page sends the person there. It asks for the password again (`{"password": "..."}` in the body), like turning on an authenticator app does: a session that was only borrowed (a stolen cookie, a screen left open) must not add its own way to sign in. A person who has no password needs a login of the last ten minutes. 

A missing or wrong password answers 403 with the body of a refusal, `{"detail": {"message": "the password is needed again", "hint": ..., "code": "reauthentication_required"}}`, and wrong passwords are counted: too many answer 429 with `Retry-After`. If the provider account already belongs to another user, the browser callback clears the flow cookie and redirects to the configured error page with `error=access_denied`. A callback authenticated with an API token or started with a non-session policy receives JSON and status 409. Direct callers of `OAuthService.finish` receive `IdentityConflictError`.

`POST /oauth/{provider}/unlink` removes the accounts of that provider and answers 204. It asks for the same confirmation as the link (`{"password": "..."}` in the body, or a login of the last ten minutes for a person with no password), with the same 403 and 429 answers, because taking a way to sign in away from its owner is as bad as adding one. 

An unknown provider answers 404 before anything is asked; a provider the person has not linked answers 404 only after the confirmation, so nobody can find out the links of a person without the password. The last way to sign in cannot be removed: it answers 409. The unlink request is a change made with a session cookie, so it needs the CSRF header like every other change. Link and unlink need a browser session. A token (an API token, an access token) may do them only when its user holds the named right to link accounts in a role and the limit of the token names it, so a narrow token cannot take a way to sign in from its owner: it gets 403.

## Logout at the provider: back-channel logout

When a person signs out at the provider (or an admin ends their session there), the provider can tell your app with a signed request: OpenID Connect Back-Channel Logout 1.0. A provider that reads such a token has `logout_request(token)`, which gives a `LogoutRequest` (`subject`, `sid`, `jti`, `expires_at`): whose sessions end. Turn it on by giving `Auth` a place to remember the used tokens:

```python
from beanie.auth import Auth, MFARealm, SocialSettings, UsedLogoutToken

auth = Auth(
    ...,
    social=SocialSettings(logout_jti_model=UsedLogoutToken),
    mfa=MFARealm.disabled(),
)  # add UsedLogoutToken to init_beanie
```

Then the route `POST /oauth/{provider}/backchannel-logout` exists (without the setting it does not, and the provider gets 404). Register `base_url + /oauth/{provider}/backchannel-logout` as the back-channel logout URL of the client at the provider. The provider sends a form body `logout_token=<jwt>`. It is a call from a server, so there is no cookie and no CSRF token: if you put a CSRF check in front of the whole app, let this one path through. The token is checked like an `id_token` (signature, `iss`, `aud`, `iat`, `exp`) and by its own rules: the `events` claim names the logout event, there is no `nonce`, and `sub` or `sid` is there. An `id_token` is not accepted as a logout token.

Beanie revokes matching stored credentials, including sessions, opaque access tokens, and refresh tokens. The logout token determines the scope.

- With a `sid`, Beanie revokes the stored credentials for that provider login. Beanie stores the provider name in `Token.provider` and the ID token's `sid` in `Token.provider_sid`, including on credential rows created by refresh. When issuing credentials directly with `Auth.login`, pass `provider` and `provider_sid` for a provider login. The `sid` claim in an access JWT issued by Beanie identifies the credential family.
- With only a `sub`, Beanie revokes the stored credentials for that person from this provider.

The order inside the route is: the sessions and the stored tokens end (and, with the deny list, the state of the login for its JWT access tokens is written), and only then is the `jti` used up. With the deny list the state of the login is written before the stored tokens are revoked and once more after, and it lasts to the end of the last JWT of the login (a row is only moved later). 

A refresh that meets the logout cannot bring the login back: after it has stored its new pair it looks at that state, and if the login ended it revokes the pair and gives nothing. If a storage failure stops the logout in the middle, the `jti` is still free, so the provider's retry of the same token finishes the logout; a retry after a finished logout gets the 400 above.

A person or a session Beanie does not know ends nothing and the answer is still 200, so the route does not tell who has an account. A token that is not acceptable gets 400 `{"error": "invalid_request"}`. (Inside, a wrong claim raises `LogoutTokenError`, an `AuthError`; the route turns it into the 400.) Each `jti` works once: the same token a second time gets 400. The `jti` rows have a time to live (the token's `exp` plus five minutes) and go away alone.

With `AccessRefresh(access_format="jwt")`, the revoked refresh token can no longer renew access. What happens to the access JWTs already issued depends on the deny list:

- **With the deny list** (`Auth(tokens=TokenSettings(jwt_revoked_model=RevokedJWT))`): the logout also ends every JWT access token of the provider login it names, however many a refresh gave, and leaves a separate login of the same person alone. With only a `sub`, every login of the person at this provider ends. Beanie writes one row for the whole login (not one per JWT) and the check of a JWT looks at it beside the check of the single `jti`.
- **Retention of provider sign-in records:** when the deny list is on, the provider sign-in is remembered in its own collection (listed by `auth.models`) until the last JWT of the login would be refused anyway (`exp` plus the clock leeway). That can be later than the refresh token, so a logout arriving after the refresh token ended still stops the JWTs. The deadline of the refresh token is not moved, and a login made before the deny list was turned on has no such record (its JWTs end at `exp`).
- **Without the deny list**: nothing changes. The JWT works until its normal expiry (`exp` plus the configured clock leeway). Keep `access_ttl` short.

`auth.revoke_jwt(token)` still revokes a single access JWT before it expires. See [Revoke a JWT early](tokens.md#revoke-a-jwt-early).

For provider-specific back-channel logout console settings, see [Provider Setup Guides](sso-providers.md#back-channel-logout-provider-setup).

## The second factor at the provider

With single sign-on the person proves themselves at the provider, so the second factor is the provider's. The `id_token` says what was done, in claims of the standards: `amr` (the methods, a list like `["pwd", "otp"]`, RFC 8176) and `auth_time` (when the person last proved themselves, in seconds). Beanie reads them only from the `id_token` that passed every check, and only when you ask for a rule. Nothing asked, nothing changes.

You ask in one object, on the provider:

```python
from datetime import timedelta
from beanie.auth.oauth import Assurance, OIDC

OIDC(..., assurance=Assurance(factors=2, max_age=timedelta(minutes=15)))
```

What the object can ask, and how it counts:

- **`factors`.** `amr` must show that many kinds of proof (0, 1 or 2): knowledge (`pwd`, `pin`, `kba`), possession (`otp`, `sms`, `tel`, `hwk`, `swk`, `sc`) or inherence (`fpt`, `face`, `iris`, `retina`, `vbm`). Two methods of one kind are one factor, so `["pwd", "pin"]` is not enough for `factors=2`. The word `mfa` counts as two, because the provider counted them itself.
- **`max_age`.** `auth_time` must be at most that long ago (plus a minute for the difference of two clocks). A token without `auth_time` is refused, because the age is unknown.

The start of the login asks the provider with `max_age`, so a provider that supports it asks the person again. What counts is what the token says, not what was asked: a provider may ignore the request. A claim that is missing, has the wrong type or is in the future proves nothing, and the login is refused as `access_denied`. A wrong value in `Assurance(...)` raises `OAuthSetupError` when you build it.

What the providers send (check with a real token before relying on unconfirmed fields):

| Provider | `amr` | `auth_time` |
| --- | --- | --- |
| Okta | always in the `id_token`, values unconfirmed | always |
| Keycloak | not in the default token | present |
| Entra ID | documented for access tokens, not confirmed for the v2 `id_token` | not confirmed |
| Auth0 | not confirmed | not confirmed |
| Google | listed, values not confirmed | listed |

If a provider does not send the claim you need, a rule on it refuses every login. That is safe, and it tells you at the first test.
