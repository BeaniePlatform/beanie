# Web Frameworks & Migration

Wire `beanie.auth` into FastAPI or Starlette with built-in CSRF, WebSocket, and origin protection, or migrate existing user databases from `fastapi-users-db-beanie` and other systems.

For initial `Auth` setup, see [Auth Overview & Quick Start](../batteries/auth.md).

## FastAPI

```shell
pip install "beanie[auth-fastapi]"
```

`FastAPIAuth` wraps your `Auth` for FastAPI. Make it once, call its factories once (at module level) and use the results with `Depends`:

```python
from typing import Annotated

from fastapi import Depends, FastAPI

from beanie.auth.fastapi import FastAPIAuth
from beanie.fastapi import add_beanie_error_handlers

fa = FastAPIAuth(auth)
current_user = fa.current_user()
can_edit = fa.require(Post.UPDATE)

app = FastAPI()
add_beanie_error_handlers(
    app
)  # the routers raise errors, this answers them
app.include_router(fa.router(), prefix="/auth")


@app.get("/posts")
async def posts(user: Annotated[Account, Depends(current_user)]):
    return {"hello": user.company}


@app.put("/posts/{post_id}")
async def edit(
    post_id: str, user: Annotated[Account, Depends(can_edit)]
): ...
```

| Factory | Gives | When nobody is logged in |
|---|---|---|
| `fa.current_user()` | the user | 401 |
| `fa.current_user(optional=True)` | the user or `None` | `None` |
| `fa.current_principal()` | the `AuthResult` (user, limit, token) | 401 |
| `fa.require(Post.UPDATE)` | the user, if the roles and the limit of the token allow it | 401, or 403 for a wrong person |

`require` checks the right only. A rule that needs the object runs in your handler: `auth.can(principal, Post.UPDATE, post)`.

The dependencies read the credentials that the `backends` of your `Auth` name (cookie, Bearer, Basic, header), so the lock button of `/docs` shows the same ways. They work with every FastAPI from 0.133, with no upper limit.

A 401 tells a missing token from a bad one. With no credential the answer has `WWW-Authenticate: Bearer`. When a Bearer token was sent but is not valid (unknown, ended or revoked), it is `WWW-Authenticate: Bearer error="invalid_token"` (RFC 6750 section 3.1), so a client knows it should refresh the token. Nothing of the token or of the reason is repeated. The same holds for `requires` of the Starlette adapter.

### WebSockets

`fa.current_user()`, `fa.current_principal()`, and `fa.require(...)` accept Starlette's `HTTPConnection`, so the same dependencies work directly on `@app.websocket(...)` routes with `same_origin` checks enabled:

```python
from fastapi import WebSocket

@app.websocket("/ws/feed")
async def feed(
    websocket: WebSocket,
    user: Annotated[Account, Depends(current_user)],
):
    await websocket.accept()
    ...
```

When `add_beanie_error_handlers(app)` is registered, an `AuthRefusedError` or `AuthServiceUnavailableError` raised during a WebSocket connection closes the socket with code `1008` (Policy Violation) instead of returning an HTTP response.

### The routes

`fa.router()` gives these routes (under the prefix you choose):

| Route | What it does |
|---|---|
| `POST /login` | body `{"identifier": "ann", "password": "..."}`. With the policy `web` (the default, and the only policy offered unless you opt in via `fa.router(policies=...)`) it answers 204 and sets the session cookie. When the router opts in (`fa.router(policies=("web", "api"))` or `("web", "mobile")`), `?policy=api` or `?policy=mobile` answers 200 with a token |
| `POST /login/mfa` | only when the `Auth` has `MFA`. Body `{"pending": "...", "code": "123456"}`: the `pending` of the answer of `POST /login` and the code of the app (or a recovery code). The answer is the same as a login without a second factor (204 with the cookie, or 200 with a token, for the policy the first step named). A wrong code, used or expired `pending` value, or refusal during final sign-in gives 401 with the configured `WWW-Authenticate` challenge |
| `POST /refresh` | body `{"refresh_token": "..."}`, gives a new pair and uses up the old refresh token |
| `POST /logout` | ends the session or the token that identified the request, clears the cookies, answers 204. A request with a refused key, Basic password or bearer token is answered 401 (429 or 503 for a limit or an unavailable provider): nothing is ended and no cookie is cleared. A request whose only credential is a stale cookie is answered 204 and the cookie is cleared |
| `GET /me` | the public fields of the user: `id`, `is_active`, `roles`, `created_at`, `last_login`. Fields of your own model are shown only when you name them: `FastAPIAuth(auth, public_fields=("company",))` |
| `POST /register` | only with `fa.router(register=True)`: body `{"identifiers": {"email": "..."}, "password": "..."}`, answers `202 {"status": "received"}` whether the identifier was free or not, so the answer does not tell who has an account (to tell the person, send an e-mail). The answer holds no user, so the client logs in after registering; a confirmation e-mail is a separate feature you build on the hook `on_registered`. Every try counts against the attempt limit of the address, and `429` with `Retry-After` follows. Roles are never taken from the body |

A person who has a second factor does not get a session from `POST /login`. The answer is `403` with the body `{"error": "mfa_required", "pending": "..."}` and no cookie. It is not 401 (that asks for a `WWW-Authenticate` header) and not 200 (a client takes it for a success). The client asks for the code, then calls `POST /login/mfa` with the `pending` value and the code. The `pending` value works once and for five minutes, and it names the policy of the first step, so the second call does not choose it again. The same gate, `Auth.login`, is used by every way in, so the login with a provider asks for the second factor too.

A token answer follows RFC 6749 (section 5.1) and carries `Cache-Control: no-store`:

```json
{"access_token": "bnt_...", "token_type": "bearer", "expires_in": 900, "refresh_token": "bnr_..."}
```

A refresh token that is wrong, ended or used before gets `400` with `{"error": "invalid_grant"}`. When a used token comes again, the whole login is revoked. A valid token whose new pair could not be handed over in time (`RefreshRetry`) gets `503` with `{"error": "temporarily_unavailable"}`: nothing is issued, nothing about the token is in the body, and the same token works on the next try.

A wrong password or `LoginRefused` gives 401 with the configured `WWW-Authenticate` challenge. Too many tries give 429 with `Retry-After`. By default `fa.router()` allows only `policies=("web",)` (matching `oauth_router`); pass `fa.router(policies=("web", "api"))` or `fa.router(policies=("web", "mobile"))` to opt in to token login on `/login`.

### CSRF

The session cookie is `HttpOnly`, `Secure` and `SameSite=Lax` (the default of `BrowserSettings.cookie_samesite`; `strict` and `none` are the other words, and `none` is refused with `csrf=False` or with `cookie_secure=False`). Besides, login sets a second cookie, `beanie_csrf`, that your page script can read. On every request that changes something (not GET, HEAD, OPTIONS), a request whose credential came in a cookie must send the same value in the header `X-CSRF-Token`, or it gets 403:

```javascript
const csrf = document.cookie.split("; ").find(c => c.startsWith("beanie_csrf="))?.split("=")[1];
await fetch("/posts", {method: "POST", credentials: "include", headers: {"X-CSRF-Token": csrf}});
```

The transport decides, not the kind of credential. A session, an API token or a JWT access token that came in a cookie (`Backend(CookieTransport("sid"), TokenStrategy(...))`, `JWTStrategy()`) is sent by the browser on its own, so it needs the header like a session does. A credential in a header that the browser does not add by itself (`Authorization: Bearer`, `HeaderTransport`) has no cookie to forge and needs no CSRF header, also when the request carries an unrelated cookie.

| Credential | Where it comes | CSRF header on a change |
| --- | --- | --- |
| session | cookie | needed |
| API token | cookie | needed |
| JWT access token | cookie | needed |
| API token | header | not needed |
| JWT access token | Bearer | not needed |

A page on a sibling subdomain (`blog.example.com` next to `app.example.com`) can set a cookie for the parent domain and send two cookies with the same name. The server then reads one of them, letting the sibling subdomain plant its own session.

If your sites share a parent domain, prefix the cookie name with `__Host-` and leave `cookie_domain` empty:

```python
from beanie.auth import Auth, TokenSettings

auth = Auth(
    user_model=User,
    secrets=secrets,
    tokens=TokenSettings(cookie_name="__Host-sid"),
)
```

- The browser isolates a `__Host-` cookie from every other site and subdomain.
- Beanie refuses settings that violate the prefix (`cookie_secure=False`, a `cookie_domain`, or a `cookie_path` other than `/`).
- Both `__Host-` and `__Secure-` are checked case-insensitively (matching browser rules) for the login cookie and `csrf_cookie_name`, preventing silent browser drops that would break login without a message.

The value is made from the secret in the cookie (`beanie.auth.csrf.csrf_token(secret)`), so a value taken from another session does not work. Login sets the `beanie_csrf` cookie for a session. If you put another credential in a cookie yourself, set the second cookie with `csrf_token(issued.token)` the same way. `FastAPIAuth(auth, browser_settings=BrowserSettings(csrf=False))` turns the check off, and `BrowserSettings(cookie_secure=False)` allows the cookie over plain HTTP for local work.

### Shared browser settings

`BrowserSettings` holds cookie, CSRF and origin settings for `FastAPIAuth`, `StarletteBackend` and `oauth_routes`. For Starlette OAuth, pass one immutable object to the backend and routes so they issue and verify cookies under the same settings.

=== "FastAPI"

    ```python
    from fastapi import FastAPI
    from beanie.auth import BrowserSettings
    from beanie.auth.fastapi import FastAPIAuth
    from beanie.fastapi import add_beanie_error_handlers

    settings = BrowserSettings(
        csrf_cookie_name="app_csrf",
        csrf_header_name="x-app-csrf",
        cookie_samesite="strict",
    )
    fa = FastAPIAuth(auth, browser_settings=settings)
    app = FastAPI()
    add_beanie_error_handlers(app)
    app.include_router(fa.router(), prefix="/auth")
    ```

=== "Starlette"

    ```python
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.middleware.authentication import AuthenticationMiddleware

    from beanie.auth import BrowserSettings
    from beanie.auth.starlette import (
        StarletteBackend,
        add_beanie_error_handlers,
        on_error,
    )
    from beanie.auth.starlette.oauth import oauth_routes

    settings = BrowserSettings(
        csrf_cookie_name="app_csrf",
        csrf_header_name="x-app-csrf",
        cookie_samesite="strict",
    )
    backend = StarletteBackend(auth, browser_settings=settings)
    routes = oauth_routes(
        auth, base_url="https://app.example.test", browser_settings=settings
    )
    app = Starlette(
        routes=routes,
        middleware=[
            Middleware(
                AuthenticationMiddleware, backend=backend, on_error=on_error
            )
        ],
    )
    # The routes raise errors; this answers them.
    add_beanie_error_handlers(app)
    ```

FastAPI applications can pass the same type as `FastAPIAuth(auth, browser_settings=settings)`. `BrowserSettings` is the only way to set the cookie, CSRF and origin policy: the adapters have no single keywords for it. Without `browser_settings`, an adapter uses `BrowserSettings()`. Configure the name of the session cookie on `Auth`.

With the defaults, CSRF and same-origin checks are enabled and `allowed_origins` is empty. The CSRF cookie and header default to `beanie_csrf` and `x-csrf-token`. Cookies default to `Secure`, `SameSite=Lax`, path `/`, and no `Domain`.

`BrowserSettings` validates SameSite combinations and allowed origins when it is created; a wrong value raises a pydantic `ValidationError` that names the field. Adapters check the configured names of the cookies when they are built. Browser policy attributes such as `adapter.csrf` are read-only after construction. Assigning to one raises `AttributeError`. To change the policy, build a new adapter with the new settings.

## Starlette

For a Starlette application (or any framework built on it) `beanie.auth.starlette` gives a backend for the standard `AuthenticationMiddleware`:

```shell
pip install "beanie[auth-starlette]"
```

```python
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware

from beanie.auth.starlette import (
    StarletteBackend,
    acan,
    add_beanie_error_handlers,
    on_error,
    requires,
)

app = Starlette(
    routes=[...],
    middleware=[
        Middleware(
            AuthenticationMiddleware,
            backend=StarletteBackend(auth),
            on_error=on_error,
        )
    ],
)
add_beanie_error_handlers(
    app
)  # `requires` raises errors, this answers them


@requires(Post.UPDATE)
async def edit(request):
    request.user.display_name  # the id of the user, or what name_of gives
    request.user.user  # the document of your own user model
    request.user.user.company  # a field of your own user model
    request.auth.principal  # user, limit of the token, token, method
    ...


@requires(Post.READ, redirect="login")  # a page: nobody goes to the login
async def page(request):
    if await acan(request, Post.DELETE):  # ask the core inside a handler
        ...
```

- Whoever the backends of your `Auth` identify (cookie, bearer, basic, header) is `request.user`. Nobody is the anonymous user of Starlette (`is_authenticated` is false).
- `requires` is not the `requires` of Starlette. It asks the core (`auth.can`) with a member of a right enum, and the limit of a token narrows the answer. Nobody gets 401 (or a redirect to the named route in `redirect`, with the original path and query in `next`). A person without permission gets 403. Guarded functions need a parameter named `request`. This naming rule also applies to WebSocket handlers. Set `redirect` to a route name that resolves without path parameters.
- `request.auth.scopes` holds the names of the rights of the limit of the token and `authenticated`, not every right of the user.
- CSRF works as in the FastAPI section: any state-changing request (anything except GET, HEAD, OPTIONS, TRACE) using a session cookie needs `X-CSRF-Token` set to `beanie.auth.csrf.csrf_token(secret)`. Tokens in `Authorization` need nothing. Disable the check with `StarletteBackend(auth, browser_settings=BrowserSettings(csrf=False))`.
- On a bad CSRF token or same-origin refusal, `StarletteBackend` raises `CSRFRejectedError` (a subclass of `CSRFError` and Starlette's `AuthenticationError`). `AuthenticationMiddleware` routes it to `on_error`, which returns 403 with `{"detail": {"message", "hint", "code"}}` (without `on_error`, Starlette returns 400).
- Call `add_beanie_error_handlers(app)` from `beanie.auth.starlette` (no FastAPI required; FastAPI apps may import it from `beanie.fastapi`) so `requires` and `oauth_routes` return structured error responses.
- With `same_origin=True`, a WebSocket authenticated by a cookie must send one `Origin` that matches the app or an exact entry in `allowed_origins`. For a separate UI at `https://ui.example.test`, use `StarletteBackend(auth, browser_settings=BrowserSettings(allowed_origins=("https://ui.example.test",)))`. Native clients that use a session cookie must also send an accepted `Origin`. This check applies even with `csrf=False`. Use `same_origin=False` only if your gateway already enforces the origin policy. When `add_beanie_error_handlers(app)` handles `AuthRefusedError` or `AuthServiceUnavailableError` on a WebSocket, it closes the connection with code `1008` (Policy Violation).
- For provider sign-in, use `oauth_routes` as shown in [SSO, OAuth & OIDC](sso-oidc.md#the-routes). For a password login, call `auth.authenticate` and `auth.login` in your own Starlette handlers, or use the FastAPI router in a FastAPI application.
- Requires `starlette>=1.3.1` (`beanie[auth-starlette]`).

## Move users from another system

For the users of `fastapi-users-db-beanie`:

```shell
pip install "beanie[auth-compat]"
```

```python
from beanie.auth import fastapi_users_records, import_users

documents = await database["users"].find().to_list()
report = await import_users(auth, fastapi_users_records(documents))
print(
    report.created, report.skipped, report.failed
)  # failed: ImportRowFailure items
```

The ids are kept, so references from other collections stay valid. The old password hashes keep working: Django, bcrypt and argon2 hashes are verified as they are and replaced by scrypt at the next login (bcrypt and argon2 need `beanie[auth-compat]`). An argon2 hash that asks for more work than time cost 3, memory 65536 KiB or parallelism 4 is refused as a wrong password, because the cost is set by whoever wrote the hash and a login must not be made to spend it. A second run skips what is already there.

`import_users` returns an `ImportReport` summarizing created, skipped, and failed rows. A row that cannot be imported goes to `report.failed` as an `ImportRowFailure(source_id=..., code=..., message=...)` (a frozen pydantic model built by keyword), and the import continues. `fastapi_users_records` yields an `ImportRowFailure` for any unreadable document, and `import_users` forwards those items straight into `report.failed`.

| Failure `code` | Meaning |
| --- | --- |
| `missing_email` | The source row has no e-mail address, or it is not text. |
| `invalid_identifier` | An identifier value is malformed. |
| `identifier_taken` | The e-mail or identifier belongs to a different user, so it is not a repeat. |
| `unsupported_hash` | The password hash cannot be verified (see below). |
| `import_failed` | Another row-level failure, including a race (`DuplicateKeyError`) on the same user ID. |

Key failure rules:

- **Unverifiable password hashes** are refused at import with the reason in `message` - for example, an argon2 hash above the cost ceilings (such as PHP's default time cost 4 or Django's memory cost 102400 with parallelism 8), an unknown hash kind, or a missing optional package. Convert the hash first, or import the user without a hash so they reset their password.
- **No secrets in messages:** `message` never contains a stored hash, raw row, or credential.
- **Concurrent imports:** a race on the same user ID fails with `import_failed`; a race on an identifier of the same record counts as skipped.

A failure of the database (a lost connection, a timeout) is not a bad row. The import stops there and raises `ImportInterruptedError`. Its `report` holds what was done before, its `source_id` names the record that was being written (its rows may be partly written: look at it), and the rows after it were not tried. Fix the cause and run the import again: what was done is skipped. Nothing stays half made by a record that fails for its own reason. `import_users` takes any list of `ImportedUser`, so you can bring users from other places too.

With `keep_ids=True` (the default), a second import of the same user is skipped even if the source uses a different representation of the same ID that the user model's ID field accepts. For example, the default ID field accepts an ObjectId and its 24-character hexadecimal string. If the identifier belongs to a user with a different ID, the record still goes to `report.failed`.

```python
# run db
from bson import ObjectId

from beanie.auth import ImportedUser, import_users

source_id = ObjectId()
identifiers = {"email": "person@example.com"}
await import_users(
    auth,
    [ImportedUser(id=source_id, identifiers=identifiers)],
    keep_ids=True,
)
report = await import_users(
    auth,
    [ImportedUser(id=str(source_id), identifiers=identifiers)],
    keep_ids=True,
)
print(report.created, report.skipped, report.failed)  # 0 1 []
```

If you keep `fastapi-users-db-beanie` and its documents for now, add `strict_settings=False` to `init_beanie`. The package puts `email_collation` into the `Settings` of its user document, and Beanie v3 rejects `Settings` attributes it does not know:

```python
await init_beanie(
    database=database,
    document_models=[User, AccessToken],
    strict_settings=False,
)
```
