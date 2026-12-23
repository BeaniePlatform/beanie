# Auth

Give your application users, logins, sessions, tokens, SSO, MFA, passkeys, roles, and rights using Beanie documents and plain Python, configured in one object: `Auth`.

This module is for the **end users of your application**. Database operator accounts for the [admin panel](admin.md) are configured separately (though both share the same underlying `Auth` and `AccessRole` primitives).

!!! warning "Behind a reverse proxy, set the client address first"
    Wrong passwords are counted by the address of the client. A proxy that does not pass the address on makes every client one address, and 30 wrong passwords from anyone lock every login for 15 minutes. Run the application server with `--proxy-headers` and `--forwarded-allow-ips` set to the address of the proxy (see [Passwords](../auth/sessions-and-tokens.md#passwords)). Beanie logs a warning when an address is locked, and when five users in a row log in from the same address.

```mermaid
flowchart LR
    C["Browser / API Client"] -->|"Cookie / Bearer / Header"| T["Transport & Strategy"]
    T --> A["Auth.identify()"]
    A --> P["Principal (User + Roles + TokenLimit)"]
    P --> Z["Authorizer.can(principal, right)"]
```

## Auth Guides

| Guide | What it covers |
|---|---|
| [Passwords & Sessions](../auth/sessions-and-tokens.md) | Identifiers, scrypt passwords, login throttling, sessions, token policies and limits, account deactivation, password reset, email verification, and magic links. |
| [JWT & API Tokens](../auth/tokens.md) | ES256/RS256/Ed25519 JWTs, JWKS, key rotation, early revocation, external JWTs & signed gateway assertions, token lifecycles, and custom transports & strategies. |
| [SSO & OIDC Overview](../auth/sso-oidc.md) | How OAuth2/OIDC works in Beanie, account linking, PKCE cookies, group-to-role sync, back-channel logout, provider MFA assurance, and the auth error tree. |
| [Provider Setup Guides](../auth/sso-providers.md) | Step-by-step console setup, environment variables, and runnable Beanie code for Google, Google Workspace, GitHub, Microsoft Entra ID, Okta, Auth0, Keycloak, and generic OIDC. |
| [MFA & Passkeys](../auth/mfa-passkeys.md) | `MFARealm`, TOTP authenticator apps, recovery codes, and WebAuthn passkeys (registration, login, and management). |
| [Roles & Access](roles.md) | Application `Role` vs `AccessRole`, merging rules across multiple roles and SSO groups, modes (`read-only`, `no-delete`, `full`), and worked examples. |
| [Web Frameworks & Migration](../auth/frameworks.md) | `FastAPIAuth` routes, dependencies, WebSockets, CSRF, `StarletteBackend`, `BrowserSettings`, and migrating users from `fastapi-users-db-beanie` or other systems. |

## Install

```shell
pip install --pre "beanie[auth]>=3.0.0b1"
```

The core `beanie.auth` package has no extra dependencies beyond `beanie` itself. Add optional extras only for the features you use:

| Extra | Command | Used for |
|---|---|---|
| Core | `pip install "beanie[auth]"` | Users, identifiers, scrypt passwords, sessions, opaque tokens, roles, TOTP MFA |
| FastAPI | `pip install "beanie[auth-fastapi]"` | `FastAPIAuth`, dependencies, auth router, OAuth router |
| Starlette | `pip install "beanie[auth-starlette]"` | `StarletteBackend`, `requires`, `oauth_routes` |
| JWT | `pip install "beanie[auth-jwt]"` | Signed JWT access tokens (ES256, Ed25519, RS256, HS256), JWKS, external JWTs |
| OAuth / OIDC | `pip install "beanie[auth-oauth]"` | Google, GitHub, and generic `OIDC` login |
| Enterprise SSO | `pip install "beanie[auth-google]"` / `auth-entra` / `auth-okta` / `auth-auth0` / `auth-keycloak` | Provider-specific SDK presets ([SSO, OAuth & OIDC](../auth/sso-oidc.md)) |
| Passkeys | `pip install "beanie[auth-passkeys]"` | WebAuthn passkey registration and login |
| Legacy hashes | `pip install "beanie[auth-compat]"` | Verifying bcrypt and argon2 hashes during migration |

## Quick start

```python
from enum import StrEnum

from beanie import init_beanie
from beanie.auth import (
    Auth,
    Identifiers,
    Issued,
    MFARealm,
    RequestInfo,
    RightsSettings,
    Role,
    User,
)


class Post(StrEnum):
    READ = "post.read"
    UPDATE = "post.update"
    DELETE = "post.delete"


class Account(User):
    company: str | None = None


auth = Auth(
    user_model=Account,
    identifiers=[Identifiers.email(), Identifiers.username()],
    right_types=[Post],
    rights=RightsSettings(
        roles=[
            Role(name="viewer", rights=frozenset({Post.READ})),
            Role(name="editor", rights=frozenset({Post.READ, Post.UPDATE})),
        ],
    ),
    mfa=MFARealm.disabled(),
)

# once, when the program starts: the documents of Auth (plus any of your own)
await init_beanie(database=database, document_models=[*auth.models])

user = await auth.register(
    identifiers={"email": "ann@example.com", "username": "ann"},
    password="a long password",
    roles=["editor"],
    company="Acme",
)

user = await auth.authenticate("ann", "a long password")
assert user is not None  # the example uses the registered user
issued = await auth.login(user, policy="web")
assert isinstance(issued, Issued)  # the example expects success
# give issued.token to the browser as a cookie

found = await auth.identify(
    RequestInfo(cookies={"beanie_session": issued.token})
)
assert found.principal is not None
auth.can(found.principal, Post.UPDATE)  # True
auth.can(found.principal, Post.DELETE)  # False
```

A right is a member of a `StrEnum`, not a text: `Auth` builds a `RightRegistry` from `right_types` and finds a misspelled right when it is built, not when somebody is refused. See [Why `right_types`](#why-right_types).

`Auth` makes no web pages and no routes. It answers questions: who is this, may they do that. A web framework hands it the request and sets the cookie (see [Web Frameworks & Migration](../auth/frameworks.md)).

## The settings of Auth

`Auth(...)` takes the models, a few single objects, and five setting groups. There is one way to give a setting: the group it belongs to (`Auth(secret=...)`, `Auth(policies=...)` and other flat names do not exist).

| Where | Parameter | What it holds |
|---|---|---|
| top level | `user_model`, `identifier_model`, `token_model`, `identifiers` | the documents and the kinds of login name |
| top level | `right_types` | the enums whose members are the rights of this `Auth` (see [Why `right_types`](#why-right_types)) |
| top level | `hasher`, `throttle`, `clock`, `authorizer`, `mfa` | one object each |
| top level | `secrets=Secrets(current, previous=())` | the secrets (see [Secrets and their rotation](#secrets-and-their-rotation)) |
| `tokens=TokenSettings(...)` | `policies`, `prefixes`, `cookie_name`, `jwt`, `jwt_revoked_model`, `backends` | how a login becomes a credential and how a request shows it |
| `links=LinkSettings(...)` | `reset_ttl`, `verify_ttl`, `on_reset_requested`, `on_verify_requested` | reset and verification links |
| `hooks=Hooks(...)` | `on_registered`, `on_login`, `on_provider_email_changed` | what the app wants to know |
| `social=SocialSettings(...)` | `social_model`, `logout_jti_model`, `authenticators`, `link_policy`, `social_fields` | login through a provider |
| `rights=RightsSettings(...)` | `role_model`, `roles` (a list of `Role`), `rules` (a map from a right to a function), `roles_ttl` | the roles and rules of the built-in authorizer |

The groups are frozen Pydantic models with keyword fields, and each field has the default the flat parameter had. A group of another class raises `AuthSetupError` with a hint.

```python
from datetime import timedelta

from beanie.auth import (
    Auth,
    Hooks,
    LinkSettings,
    MFARealm,
    RightsSettings,
    Role,
    Secrets,
    Session,
    TokenSettings,
)

auth = Auth(
    user_model=Account,
    secrets=Secrets(current="a secret of at least 32 bytes"),  # (1)!
    tokens=TokenSettings(policies={"web": Session()}),  # (2)!
    right_types=[Post],
    rights=RightsSettings(
        roles=[Role(name="editor", rights=frozenset({Post.UPDATE}))]
    ),  # (3)!
    hooks=Hooks(on_login=audit),
    links=LinkSettings(reset_ttl=timedelta(minutes=30)),
    mfa=MFARealm.disabled(),
)
```

1. Master secret(s) used to derive purpose-specific signing and sealing keys; pass `previous=(...,)` during rotation.
2. Token policies, cookie name, prefixes, JWT settings, and credential transports.
3. Static or DB-backed roles and object-level rules for the built-in authorizer.

## Roles and rights

A right is a member of a `StrEnum`, and a role is a name with a set of rights. There is no pattern, no star, no deny and no inheritance: a person holds a right when a role of theirs lists that member.

```python
from enum import StrEnum

from beanie.auth import Auth, Role, User


class Post(StrEnum):
    READ = "post.read"
    UPDATE = "post.update"
    DELETE = "post.delete"


class Account(User):
    company: str | None = None


roles = [
    Role(name="viewer", rights=frozenset({Post.READ})),
    Role(name="editor", rights=frozenset({Post.READ, Post.UPDATE})),
    Role(
        name="moderator",
        rights=frozenset({Post.READ, Post.UPDATE, Post.DELETE}),
    ),
]
```

- A `Role` is frozen and takes `name`, `rights` and an optional `description`. A role with the field `allow`, `deny` or `inherits` is refused ("Extra inputs"). A right given as a text (`rights={"post.read"}`) is refused: give the member.
- A role is a value. A person stores the names of their roles (`user.roles`), and `Auth` finds the objects by name. A person may hold several roles; they hold every right any of them lists.
- A user who is not active may do nothing.
- A name is given once: two roles of one name, or a role named `admin`, are refused when `Auth` is built.

```python
auth.can(principal, Post.UPDATE)  # a user, or the AuthResult of a request
auth.is_administrator(principal)  # True only for the built-in role
```

`can` takes a member of one of the enums of the `Auth`, never a text. A text, or a member of an enum that `right_types` does not list, raises `AuthSetupError` with a hint, so a typo is a mistake you see, not a silent "no".

### The administrator

The only built-in role is `ADMINISTRATOR` (`from beanie.auth import ADMINISTRATOR`). A person who holds that object may do everything, and nothing else makes a person an administrator: not a role of another name that lists many rights, not a flag on the user. Its name `admin` is reserved. Give the role by name like any other: `await auth.register(..., roles=[ADMINISTRATOR.name])`.

A token of an administrator does not make the token an administrator. A token only narrows (see [The limit of a token](../auth/sessions-and-tokens.md#the-limit-of-a-token)): it holds the rights it names, never the power to do everything.

### Why right_types

`Auth(right_types=[Post])` lists the enums whose members are the rights of this `Auth`. The right of the panel and the MCP server (`Right`) and the rights of the auth itself (`Authority`) are always there; you add your own.

Why an enum member and not a text like `"post.read"`:

- A misspelled right is a name error in your editor and at import, not a "no" for ever. With a text, `auth.can(user, "post.raed")` is quietly false.
- The `Auth` has one registry of its rights. A right stored in the database by name (a role saved from an admin page, the scope of a token) is turned back into a member through it. The name has one meaning.
- A name can be defined once. If two enums define the same name (`Post.READ` and `Blog.READ`, both `"post.read"`), `Auth(...)` raises `AuthSetupError` when it is built and names both enums.
- A right is one word, as the scope of a token is a text of words: a name with a space, or a name spelled like a mode (`read-only`, `no-delete`, `full`), is refused when `Auth` is built, with a hint to rename it.

What happens when a stored name has no enum any more (a typo, a right removed in a newer version of your code, a legacy wildcard or colon pattern): that one role is refused when the roles are loaded. It is logged with the way out, and the other roles work. Reading that role by name raises `AuthSetupError`:

```text
the role 'accountant' holds the right 'post.raed', which no enum of this Auth has.
  hint: Add the enum that defines it: Auth(right_types=[...]). Known rights: ..., post.delete, post.read, post.update.
```

An old text with `*`, `?` or `:` also gets a sentence that collections are not rights of the auth: they go in an `AccessRole` of the admin panel and the MCP server (see [the roles of the panel](admin-server.md#roles)).

### Roles that choose collections

`beanie.auth.Role` knows nothing about data. The admin panel and the MCP server use `beanie.platform.access.AccessRole`, a role with the collections it reaches, a ceiling of the mode and its rights. It is a `Role`, so you can give one to `RightsSettings(roles=[...])`; the rules of how several of them merge, the three modes, worked examples and the SSO multi-group case are in [Roles & Access](roles.md) (and [the admin server page](admin-server.md#several-roles-one-person)).

### Rules on the object

Some rights depend on the thing itself. Give a function per right:

```python
auth = Auth(
    user_model=Account,
    right_types=[Post],
    rights=RightsSettings(
        roles=roles,
        rules={Post.UPDATE: lambda user, post: post.author_id == user.id},
    ),
    mfa=MFARealm.disabled(),
)

auth.can(
    principal, Post.UPDATE, post
)  # the role allows it and the rule says yes
```

The rule runs only when you give an object; omitting `obj` checks the role only. Passing `None` explicitly (`auth.can(principal, Post.UPDATE, None)`) raises `UsageError` when an object rule is registered so a missing lookup fails closed. A rule can narrow, never widen. A rule that is async needs `await auth.acan(...)`.

### Roles in the database

Roles in code are enough for many programs. If someone has to change roles while the program runs, keep them in the database too:

```python
from beanie.auth import Auth, MFARealm, RightsSettings, Role, StoredRole

auth = Auth(
    user_model=Account,
    right_types=[Post],
    rights=RightsSettings(role_model=StoredRole, roles=roles),
    mfa=MFARealm.disabled(),
)
# put StoredRole in init_beanie: it is in auth.models

await auth.create_role(Role(name="support", rights=frozenset({Post.READ})))
await auth.save_role(
    Role(name="support", rights=frozenset({Post.READ, Post.UPDATE}))
)
await auth.delete_role("support")
```

A role of the database beats a role in code of the same name, except `ADMINISTRATOR`, which is never stored and never changed: `create_role`, `save_role` and `delete_role` refuse its name. The rights are stored by name, and every right passed to `create_role` or `save_role` must belong to an enum in `right_types` (a stored role with a name that no enum of the `Auth` has is refused alone; see [Why `right_types`](#why-right_types)). `create_role` and `save_role` work at once in this process. Other processes see a change within `roles_ttl` (30 seconds by default).

`create_role` is atomic and insert-only: it inserts a new role document relying on the unique index on `name` and raises `RoleConflictError` (a `RoleDefinitionError`, code `role_conflict`, with `DuplicateKeyError` as `__cause__`) if a role with that name already exists in the database, without overwriting it. Use `save_role` to create or update a role.

Two edits of the roles at the same moment (two processes, or two calls in one) could each write over the other. `save_role` and `delete_role` therefore take a guard before they read or write anything: one small document in the collection `<roles collection>_guard`, taken with one atomic write. The edit that holds the guard writes and releases it, also when it fails. An edit that starts meanwhile gets `RoleConflictError` at once (a `RoleDefinitionError`, code `role_conflict`) and has written nothing: wait a moment and repeat it. Nothing is ever written and taken back.

Limits: the guard has a lease of 60 seconds, so that a process that died while holding it does not block the roles for ever. Until the lease ends, edits get `RoleConflictError`. An edit that runs longer than the lease could overlap with another one, so keep roles edits short. An edit that is cancelled or whose release fails leaves the guard until the lease ends. A write that is interrupted by a crash is not rolled back; call `load_roles()` after such a crash to see the roles as they are stored. The lease uses the clock of the process (`Auth(clock=...)`), so processes should have clocks that agree within a few seconds. The collection `<roles collection>_guard` appears at the first edit; nothing else needs a migration.

### Your own authorizer

`Auth(authorizer=...)` takes any object that follows the `Authorizer` protocol: `can(subject, right, obj=None)` says yes or no, and `is_administrator(subject)` says whether the person may do everything. Use it to plug in Casbin, OPA or your own code. Sessions, tokens and the rest work the same. The built-in authorizer is `RoleBased` (roles, the limit of a token and the rules on the object, as above).

## Secrets and their rotation

`Auth(secrets=Secrets(current=..., previous=(...,)))` holds every secret in one object. Each secret must be at least 32 bytes (bytes, not letters). `previous` is a list or tuple, never a single string, and secrets are never shown in `repr`.

```python
from beanie.auth import Auth, Secrets

auth = Auth(
    user_model=User,
    secrets=Secrets(
        current=read_secret("auth-current"),
        previous=(read_secret("auth-old"),),
    ),
)
```

Keys are derived from a secret and its purpose, so no key is shared across features. New items are always signed or sealed with `current`:

| Feature | Reads from `previous`? | Behavior on rotation |
| --- | --- | --- |
| Reset, verification & magic links | Yes | Links made before rotation keep working while their secret stays in `previous`. |
| Second step (`MFA`) | Yes | Reads factors and recovery codes sealed with `previous`, and re-seals a factor with `current` at the next valid code. |
| Admin panel (`AdminConfig(secret=Secrets(...))`) | No | Keys (CSRF form tokens, login form, embedded panel tokens) come from `current` only. An already-open page is refused once with the CSRF error and the user reloads it. |

Panel sessions are database rows with random IDs and hold no key, so nobody is logged out by a rotation.

To rotate a secret:

1. Move the old secret to `previous` and set the new secret as `current`.
2. Deploy and wait until nothing made with the old secret is needed.
3. Remove the old secret from `previous`. Once removed, any link or factor still sealed with it becomes unreadable.

`MFA(previous_secrets=...)` is gone: pass `Secrets(previous=...)` to `Auth` instead.
