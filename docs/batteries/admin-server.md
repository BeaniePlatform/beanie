# Admin panel: server mode and your site

This page is for running the [admin panel](admin.md) for more than one person: a shared server with logins, roles and tokens, or the panel mounted inside your own site. For one person on one machine, the [quick start](admin.md#quick-start-define-your-admin-app) is enough.

## Server mode: a shared deployment

```shell
export BEANIE_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"

beanie admin --connection-string mongodb://... user create root --role admin --password
beanie admin --run server --connection-string mongodb://... --host 0.0.0.0 --config beanie.toml
```

with `[tls] cert`, `key` and `allow_hosts` in `beanie.toml` (see [Configuration file & flags](admin-config.md#the-config-file)).

In the server mode people log in. Users, roles, tokens and sessions are kept by the auth core (`beanie.auth`) in collections of their own, `_beanie_admin_users`, `_beanie_admin_identifiers`, `_beanie_admin_roles` and `_beanie_admin_tokens` (named after the service collection), apart from the users of your own application. The panel can never read or change them: they are always on its deny list. The edit log is a collection of its own too, `_beanie_admin_journal`; the service collection itself keeps the saved queries.

The connection options (`--connection-string`, `--connection-string-env`, `--connection-string-file`, `--database`) go before the subcommand, as in `beanie admin --connection-string mongodb://... user list`. Below they are left out of the examples to keep them short.

- The secret (at least 32 characters) belongs to the deployment. Every instance that shares it accepts the same sessions.
- `mcp_url = "https://mcp.example.com/mcp"` in the `[admin]` section is the public address of your MCP server. The page "My tokens" shows it in the snippet that comes with a new token, so a person can paste the snippet into Claude Desktop or an editor as it is. Without it the snippet has the placeholder `YOUR-MCP-SERVER`.
- For the full `beanie-admin.toml` reference, CLI flags, TLS and reverse-proxy rules (`allow_hosts`, `proxy_headers`, `forwarded_allow_ips`), operational limits, and `/health` / `/ready` checks, see [Configuration file & flags](admin-config.md).

### Roles

A role is the most a person may do and see. It is an `AccessRole` (`from beanie.platform.access import AccessRole`): a name and

- how it chooses its collections, once for the whole role: all collections, all collections without sensitive data (`non_sensitive`), or selected collections that you name;
- a mode, the ceiling of the role on the collections it allows: `read-only`, `no-delete` or `full`;
- the rights it holds (View, Query, Export, History, Add, Change, Delete, and the rights that are not about data: the assistant, the direct notebook, Manage users, Manage roles, Manage tokens, Approve accounts);
  Add, Change and Delete work only together with View: a role or a token that lists one of them without View is refused when it is made, and a write on a collection whose View the person does not hold is refused in the panel and in the MCP tools alike;
- the collections it never reaches (exclusions).

A collection is named by `Name("orders")` (that collection only) or `Prefix("orders")` (every collection whose name starts with `orders`). There is no star and no pattern: a `*` is an ordinary character. An exclusion is given the same way. Selected collections need at least one name; a list of names with `all` or `non_sensitive` is refused with a hint. A role has no field to hide individual fields of a collection: marking a field `Sensitive[T]` excludes the whole collection from `Collections.NON_SENSITIVE` (see [Sensitive](../odm/sensitive.md#the-collections-of-a-role-all-non-sensitive-selected)), and to hide specific fields from a role you must grant a MongoDB view without those fields instead of the collection.

There is no built-in role besides `admin`. It is the one built-in object `ADMINISTRATOR` of `beanie.auth`, and it may do everything. `viewer`, `editor`, `analyst`, `guest` and `read-only-strict` are presets: a starting point that makes an ordinary role of your own (`beanie admin role create NAME --preset viewer`). Nothing remembers the preset; a role that you changed afterwards is simply custom.

Create a role from the command line starting from a preset or explicit flags:

```shell
beanie admin role create NAME --preset analyst --notebook-login analysts
beanie admin role create NAME --mode read-only --collections all
```

- `--mode`: Sets the ceiling of the role (`read-only`, `no-delete`, or `full`).
- `--replace`: Overwrites an existing role (otherwise a taken name is refused with `"the role ops already exists"`).
- `--collections all|non-sensitive|selected`: Picks the collection scope (matching the **Collections** dropdown). With `selected` (or `--preset guest`), pass repeatable `--select-name NAME` and `--select-prefix PREFIX`. In every mode, exclude collections with repeatable `--exclude-name NAME` and `--exclude-prefix PREFIX`.
- `--right NAME`: Adds a right by exact enum value (for example `--right '$admin:approve'`, `--right '$admin:users'`, or `--right '$tools:notebook-direct'` paired with `--notebook-login NAME`).
- `--for-tokens`: Allows the role to be used when creating API tokens.

#### The role form

Open **Roles and users -> Roles -> New role** to configure a role in the UI:

- **Collections dropdown**: Pick **All collections**, **All non-sensitive collections**, or **Selected collections** (a list of names or prefixes). Beside each entry the form shows how many collections match in this database and warns if none match.
- **Validation**: **Selected collections** without an entry is refused (the form shows an error with **Save** disabled; `Accounts.create_role` raises `AccessError` with a hint).
- **Exclusions**: Add names and prefixes under **Excluded collections** that the role can never reach.
- **Mode and rights**: Pick the mode ceiling and tick rights. A right above the role's ceiling has no effect (for example, Delete in a read-only role is never held).

The preset buttons (viewer, editor, guest, analyst, read-only-strict) fill the form; a role you change afterwards shows as custom. The sentences under the form say in words what the role can do. You can give only what you hold: the form says which right, mode or collection you cannot give and why, and Save stays off until it is fixed. Every part of a role that a save changes (`role_rights`, `role_collections`, `role_extras`, `role_for_tokens`) is one entry of the edit log with the value before and after.

A right of a role means what it says and nothing more: View is only a read. Export, History and the assistant are held by a role only when it lists them. A role that lists nothing holds nothing.

A role can only lower what the panel's `--mode` and the database user allow - it can never raise them.

- **Managing users (`Manage users`)**: Grants access to the Users page, where a person can only give what they hold. They can assign an existing role only if every collection, mode, right, and exclusion it grants is within their own roles. They cannot edit, delete, or reset the password of a user whose roles exceed theirs.
- **Managing roles (administrators only)**: **Roles are created, changed, and deleted only by an administrator** (someone holding the built-in `ADMINISTRATOR` role). The Roles page and its buttons return `403` (`"Only an administrator can create, change and delete roles."`) to everyone else, including users with Manage users. What a role means is for administrators to decide; Manage users only assigns existing roles.
- **No custom administrator role**: The role form, `beanie admin role create`, and `Accounts.create_role` refuse any other role that holds every right on every collection (`"the full set of rights belongs to the built-in role admin"`, with a hint to remove at least one right or use `admin`). A role with all but one right is allowed, and the name `admin` is reserved. Only the `ADMINISTRATOR` object makes a person an administrator.
- **CLI and reserved rights**: CLI commands are run by an operator with database access and do not require panel rights. The `Manage roles` right is reserved for future use, unlocks nothing on its own, and is not offered in the role form.

#### Several roles, one person

A person has a list of roles, the same in the core, the panel and the commands: `Accounts.create_user(name, roles=["support", "auditor"])` and `Accounts.set_roles(name, [...])` (which replaces the whole list) take role names (`str`), the role field of the Users page is a multi-select, and `beanie admin user create --role A --role B` and `beanie admin user role NAME A B` take every name. A bare string (`roles="support"`), `Role` objects (`roles=[support]`), non-strings, empty names, and an empty list are refused with `AccessError` and a hint; a role named twice in the list is refused too, and the error names it. A person who signs in through a provider may hold several roles from their groups, and the Users page shows all of them.

What the person may do is ONE merge of their roles (see [Roles and merging](roles.md) for the full mode table, worked examples, narrowing warning and SSO group-sync details):

1. Each role allows a set of collections. The person reaches the union of these sets.
2. Every exclusion of any role is taken away. An exclusion wins over all the roles.
3. The mode of a role is its ceiling on the collections that role allows. Where two roles allow one collection, the higher ceiling counts.
4. A data right counts on a collection only through a role that allows that collection, lists the right, and whose ceiling includes it. The ceiling of one role never lifts the rights of another.
5. A right that is not about data (the notebook, the assistant, Manage users and the rights of your own application) is the union of the roles.
6. A token only narrows (see below), and never carries the direct notebook.
7. The administrator is the object `ADMINISTRATOR` and nothing else. A role that lists every right is not one. The administrator is not cut by the exclusions of another role.

An example. `analysts` is read-only on the collections without sensitive data, excludes `Salary` and everything that starts with `audit`, and lists View, Query, Export and the notebook. `support` is no-delete on `Customer` and every collection that starts with `Order`, and lists View, Add and Change. Ann holds both: she may change `Customer` and the orders (no-delete there, as `support` says), read the invoices (read-only, as `analysts` says), and never reach `Salary` or `audit_log`. She has the notebook, because that right is the union. She cannot export `Customer`: only `analysts` lists Export, and `analysts` does not allow `Customer`.

A person whose role was deleted gets no session and no token (the log `beanie.platform.access` has one warning that names the person). A stored role that cannot be read (a right that no enum of the `Auth` has) is left out of the list of roles and logged; the other roles work.

### Approving new accounts

A person who signs in through a provider and is not let in yet can wait for approval instead of being refused or let in at once. A waiting person has no rights, no session and no token: nothing exists to log in with. Who may decide is a right of a role, **Approve accounts** (stored as `$admin:approve`, next to the rights to manage users, roles and tokens). It is given by name: a token does not hold it. The built-in `admin` role holds it, and so does any role you tick it for (`beanie admin role create NAME --preset viewer --right $admin:approve`). A role without it gets the answer "You need the right Approve accounts" on the page, and no menu entry.

The menu of a person who holds the right has the entry **Approvals**, with the number of people who wait. The page lists the people who wait (provider, e-mail, when they asked, until when they wait) with **Approve** and **Reject**. Approve takes a role: the list offers only the roles you could give yourself (a role above yours is not offered and is refused if sent), and the role named by `approval_default_role` is chosen first. Reject keeps a record so that the same person cannot ask again for 30 days, then the record is removed; **Restore** in the list of rejected people brings it back to waiting. Nobody can decide their own request (by account id or by the e-mail the provider says), and another person who holds the right must do it.

Every decision is one entry of the edit log (`approve_account`, `reject_account`, `restore_account`), with the provider, the e-mail the provider asserted, the role given and who decided, written before the change; if the edit log cannot be written nothing is decided. A request that ran out is removed when the list is read, with an entry of the user `system` (`expire_account`) that is written before the request is removed; when the entry cannot be written the request stays where it is and is not listed. No token or secret of the provider is kept anywhere.

| Setting (`[admin]` in the config file, field of `AdminConfig`) | What it does | Default |
| --- | --- | --- |
| `max_waiting` | The most people that can wait for one provider. When the list is full a new request is refused ("try later") and nobody who waits is displaced. | no limit |
| `approval_days` | A request that waits longer than this is removed. | no limit |
| `approval_rejected_days` | How long a rejection blocks a new request from the same person. | 30 |
| `approval_default_role` | The role offered first when you approve (a role of your own: no role is built in besides `admin`, so make `viewer` with `--preset viewer`). | `viewer` |

A rule that decides who may be created at all (a domain, a group, a list) belongs to the provider and is not made here; approval does not trust a domain rule on its own. The MCP server has no approval tool: a person decides, not an agent. In the embedded panel the host site decides who signs in, so the panel keeps no waiting list and has no Approvals page; the right can still be read from the role of the host, but the decision on new accounts is made in the host site.

### Users and tokens

```shell
beanie admin user create ann --role editor --password
beanie admin user role ann viewer editor
beanie admin user password ann
beanie admin user list
beanie admin user delete ann
```

The panel and the commands `user role` and `user delete` never leave the server with nobody who can manage users: the last administrator cannot be given a lower role or be deleted ("this is the last administrator"). An administrator counts only when the person can sign in: active, with a password or an active token (a linked provider account counts too where the application has a social login, which the panel does not). An administrator who cannot sign in is not protected and protects nobody. For the same reason a token cannot be revoked when it is the last way in of the last administrator ("this is the last way in of the last administrator"): give the person a password or another token first.

`--password` asks for the password on the terminal, so it does not end up in your history. A user can also change their own password in the panel (the Account page asks for the current password; the Users page refuses it), which ends their other sessions. Wrong tries on that page are counted by name, cleared by a right password, and a block answers 429 with `Retry-After`. On the Users page a person cannot remove themselves under any spelling of the name, and a user whose role cannot be read counts as needing the rights of the administrator role.

A token is for a program that works for a user, such as an MCP client. It is shown once and belongs to one user. A token only narrows its user: it carries a ceiling of the mode, the data rights it names and, optionally, the collections it may reach, and what it may do is what that limit says AND what its user holds now. If the roles of the user lose a right, the token loses it at once, and never more than the token named. A token with no limit is the same as its user. A token holds data rights only: never the direct notebook, never Manage users, and a token of an administrator is not an administrator.

A person gives only what they hold. A token that names a right, a collection or a mode above what the person holds is refused when it is made, with a hint (`Prefix("Cust")` would reach more than `Name("Customer")`, so it is refused for a person who holds only `Customer`).

```shell
beanie admin token create ann --name laptop --scope read-only --scope read --scope aggregate --select-prefix Order --expires 90d
beanie admin token list ann
beanie admin token revoke ann laptop
```

`--scope` is repeatable and takes at most one mode (`read-only`, `no-delete` or `full`) and exact data right names (`read`, `aggregate`, `export`, `history`, `insert`, `update`, `delete`). `--select-name` and `--select-prefix` narrow the collections the token may reach. There is no comma list, no `--role`, and no rights file: a different right for each collection is two roles for the person, not one token.

People make and revoke their own tokens on the page My tokens: they choose the same as theirs or a list of rights they tick, choose an expiry, and the token is shown once. A person whose role holds the right Manage tokens also sees the page Tokens, with the tokens of everyone, and can revoke any of them; they never see a secret. The panel never shows a token again after it was made.

An administrator also sees the **Security log** page (`/admin/security`), which lists edit-log entries for people, rights, and history management (account changes, approvals, notebook rights, and `history retain` runs), newest first (showing the newest 200) with timestamp, actor, entry point ("door"), action, and detail:

- **Permanent retention**: Security-log entries never expire and `history retain` never removes them, so the page reaches back as far as the service collection does.
- **Stable user identity**: The log stores the user's ID, so "who" here and in a document's History tab displays the person's current name (or the stored ID itself if the user was deleted).
- **Administrator-only**: Non-administrators, even those who manage users, roles, tokens, or approvals, receive `403` and see no menu entry.

### Sessions

#### Session cookies

Browsers scope cookies by host name, not port, so the panel derives a `<tag>` (a short hash of the database name and service collection) to keep separate deployments on the same host from signing each other out while allowing instances of the same panel to share sessions:

| Cookie name | When used | Security & scoping |
| --- | --- | --- |
| `__Host-beanie_admin_session_<tag>` | Server mode at host root (`/`) with secure cookies (default) | Requires `Secure`, `Path=/`, and no `Domain`. Sibling subdomains cannot plant or shadow it, and plain-named cookies are ignored. |
| `beanie_admin_session_<tag>` | Server mode behind a path prefix (e.g. `/admin`) or with `secure_cookies = false` | Browser forbids the `__Host-` prefix here. A sibling subdomain or another app on the same host can plant this cookie to sign a user out or in under the planted session. |
| `beanie_admin_<port>` | Local mode on loopback (`0` if the socket has no port, e.g. Unix socket) | Keeps multiple local panels separate. Another local app on the same host can still shadow it, which can only sign the user out. |

!!! note "Same-host staging and production"
    Because `<tag>` hashes only the database name and service collection, two deployments with the same database name and service collection on the same host name (for example staging and production on separate clusters) share a cookie name and will sign each other out. Give them different database names or service collections.

#### Session lifecycle and database health

- **Server-side rows**: Each session is a row in the database; the cookie holds only its secret.
- **Expiration**: A session ends after 30 minutes of inactivity, after 10 hours at most, on logout, or when the user's password changes.
- **Immediate revocation**: Every request looks up the session and the user's current roles, so deleting/deactivating a user or deleting a role takes effect on the very next request.
- **Fast failure on outage**: When the database is unreachable, the panel caches the failed connect attempt for 3 seconds so concurrent requests fail immediately instead of stacking timeouts.

#### Login throttling

- **Limits**: 5 failed attempts per username and 30 per IP address in a fixed 15-minute window starting at the first wrong password (not sliding). A wrong username and a wrong password return the same error.
- **Shared store**: Counts live in `_beanie_login_throttle` so limits hold across all panel instances. Pass a custom `limiter=` to `create_admin_app` (`LoginThrottle` for single-process counts, or `MongoThrottle` for custom thresholds).
- **Reverse proxies**: Turn on `proxy_headers` behind a reverse proxy; otherwise every user shares the proxy's IP and 30 wrong passwords from anyone lock out everyone.

The chats of the assistant need no sticky session: in the server and the embedded run they are rows of the service collection (`<service_collection>_chats`) that every machine reads, per person, and they run out after `assistant_chat_ttl` (see [where the chats are kept](admin-assistant.md#where-the-chats-are-kept)). Every page works on any machine.

## Inside your own site (embedded mode)

The host site decides who is logged in. You give the panel a function of the request that returns a `Principal`, or `None` when nobody is logged in.

```python
from fastapi import FastAPI

from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Principal,
    Right,
    RunMode,
)
from beanie.platform.admin import AdminConfig, create_admin_app

READER = AccessRole(
    name="reader",
    mode=Mode.READ_ONLY,  # the most this person may do
    collections=Collections.NON_SENSITIVE,
    rights=frozenset({Right.READ, Right.QUERY}),
)


def who(request):
    user = request.session.get("user")  # your site's own login
    if user is None:
        return None
    return Principal(
        name=user["name"],
        user_id=str(
            user["id"]
        ),  # required stable id, e.g. user_id="u-123"
        roles=(READER,),  # Role objects: what this person may do
    )


site = FastAPI()
site.mount(
    "/admin",
    create_admin_app(
        AdminConfig(run=RunMode.EMBEDDED, secret=PANEL_SECRET),
        uri="mongodb://localhost:27017/mydb",
        auth=who,
        models=[Product, Order],
    ),
)
```

`PANEL_SECRET` is a secret of at least 32 characters that belongs to the panel alone. Never use your site's own secret. The panel uses it to make the anti-forgery token of each person. The resolver may be `async`. Give a `uri`, or a `database` that you opened yourself (then the notebook is not available, because it needs to connect by itself).

The argument `auth=` belongs to this mode only: `create_admin_app(config, auth=...)` with any other `run` raises `AdminSettingsError` with `auth= is for run="embedded"` and the hint `Give AdminConfig(run=RunMode.EMBEDDED, secret=...) with auth.`

### Mounting the panel in your site

Starlette does not run the lifespan of an app that is mounted, so a panel mounted with `site.mount("/admin", panel)` would never open its notebook store and never close the connection it made from `uri=`. Call `admin_lifespan(panel)` in the lifespan of your own app:

```python
from fastapi import FastAPI
from beanie.platform.admin import admin_lifespan, create_admin_app

panel = create_admin_app(config, uri=URI, auth=who, models=[Product, Order])
site = FastAPI(lifespan=lambda app: admin_lifespan(panel))
site.mount("/admin", panel)
```

`create_admin_app` still returns a plain FastAPI app: served on its own it runs the same lifespan itself.

### The session of the panel in your site

Your site says who the person is, while the panel keeps its own per-browser session for the anti-forgery token and browser state:

- **Cookie name & scope**: `beanie_panel_sid_<tag>` (where `<tag>` hashes the database and service collection so two panels on one host stay separate), scoped to your site's host and mount path only (two panels on one site do not see each other's cookies).
- **Attributes**: `HttpOnly`, `SameSite=Lax` (or `Strict` via `SessionSettings(same_site="strict")`), no `Domain`, and `Secure` when the request arrives over HTTPS (your reverse proxy must forward the request scheme; server mode's `secure_cookies` does not control this).
- **Disclosure & sibling risk**: Mention this cookie in your site's cookie notice. Like server mode's plain cookie, a sibling app or subdomain that plants `beanie_panel_sid_<tag>` for your host can sign a person out or in.

The id is random (256 bits) and means nothing. The state is a document in the collection `<service_collection>_panel_sessions` with a TTL index, so every process of the panel sees it, and the cookie holds only the id (the document keeps a hash of it). What the site last said about the notebook right of a person is kept in `<service_collection>_panel_notebook_rights`. The anti-forgery token belongs to the session: two browsers of one person have two tokens, and a token made from the name alone is refused.

#### Timeouts, logout, login redirects, and API tokens

- **Timeouts**: Sessions end after 30 minutes idle and 10 hours at most (matching `RunMode.SERVER`). Customize both with `AdminConfig(session=SessionSettings(idle=timedelta(minutes=15), absolute=timedelta(hours=4)))`.
- **Automatic rotation & end**: A session ends immediately when `auth` returns `None`, and is rotated (new ID and CSRF token) whenever the user's name or permissions change.
- **Explicit logout helpers**:
  - `await end_panel_session(panel_app, request)` -> `bool`: Ends the single session in the `beanie_panel_sid` cookie (`True` if sent, `False` otherwise; because the cookie is scoped to the mount path, a host `/logout` outside `/admin` will not receive it).
  - `await end_panel_sessions(panel_app, user_id=...)` -> `int`: Ends all panel sessions and notebook-right records for that user from any host route, returning the count removed.
- **Unauthenticated redirect (`login_url`)**: Pass `AdminConfig(login_url="/login")` to redirect browsers instead of returning `401`:

| Request type | Response when unauthenticated |
| --- | --- |
| HTML page | `303` with `Location: /login?next=...` |
| HTMX request | `200` with `HX-Redirect: /login?next=...` |
| `/api/...` or JSON | `401` (unchanged) |

- **Bearer tokens**: A request carrying a bearer token and no cookie is treated as an API client (no cookie, no panel session, and no CSRF check). Your `auth` resolver must actually validate the bearer token - ignoring the header and trusting a site cookie would let a caller bypass CSRF checks by adding a header.

**If your site has a session of its own.** Give its id in `Principal(name="pat", user_id="u-123", roles=[READER], session=site_session_id)`. The panel then sets no cookie and keeps no row of its own: the anti-forgery token and the key of the browser state are derived from your id with the secret of the panel (the id itself is never used as a key). The session then ends when your site ends it. Leave `session` out and the panel keeps its own.

**What is kept for a person.** Everything is keyed by the person's **`user_id`** (in both server and embedded modes), never by name:

- **Renames are safe**: A renamed person keeps their notebooks, saved queries, typed keys, chats, and edit-log entries (the log stores the ID; pages display the name).
- **Multi-process shared state**: Assistant chats live in `<service_collection>_chats` ([where the chats are kept](admin-assistant.md#where-the-chats-are-kept)), and typed provider keys live as sealed rows in the service collection ([The assistant and keys](admin-assistant.md)), so every process sees the same state.
- **Notebook-right sync**: Each answered request (panel cookie, site session, or bearer token) records whether `auth` granted the notebook right, and the notebook checks that record. The record expires after the idle timeout (30 minutes by default) if not renewed, closing the notebook until the next request. Ending a panel-cookie session (`auth` returns `None` or `end_panel_session`) removes the record immediately; with a site session or bearer token it expires after the idle timeout. Lowered rights take effect across all processes at once.

### With `beanie.auth` on your site

If your site uses `beanie.auth`, you do not have to write the function. `resolver_from_auth` identifies the request with your own `Auth` and turns what the person may do into the mode and the collections of the panel:

```python
from beanie.platform.access import RunMode
from beanie.platform.admin import AdminConfig, create_admin_app
from beanie.platform.admin.embedded import resolver_from_auth

create_admin_app(
    AdminConfig(run=RunMode.EMBEDDED, secret=PANEL_SECRET),
    uri="mongodb://localhost:27017/mydb",
    auth=resolver_from_auth(auth),
    models=[Product, Order],
)
```

The authorizer of your `Auth` must list its roles (a `roles` mapping of name to role, as the built-in one does). One that only answers `can` and `is_administrator` is refused when `resolver_from_auth(auth)` is called, with `AdminSettingsError` and a hint to write your own resolver or to give the authorizer a `roles` mapping; the panel never guesses roles from the shape of an object. `resolver_from_auth` returns a `Principal` for each authenticated request (with the person's roles and the limit of their token, if any). `name_of` turns the user into the name the panel shows; the default is the id of the user.

A `Principal` carries the caller's identity and effective rights into the panel:

- **Identity**: `name`, `user_id` (required in embedded mode, e.g. `Principal(name="pat", user_id="u-123")`; omitting `user_id` raises `AdminSettingsError` with a hint), and optional `session`. Blank `name`, `user_id`, or `session` raise `AccessError` with a hint. Pass `name_of=lambda user: user.name` to `resolver_from_auth` to customize the displayed and logged name.
- **Roles & tokens**: `roles=[...]` holds `AccessRole` objects merged using the same rules as server mode (see "Several roles, one person"), and optional `limit=TokenLimit(...)` narrows rights for token requests. Only `ADMINISTRATOR` in `roles` grants admin privileges (never a host string). Direct notebook access requires `NOTEBOOK` by name and is never carried by a token.
- **Redacted `repr()`**: Keys, secrets, session IDs, and connection strings are omitted from `repr()` on `Principal`, `AdminConfig`, and `AdminState`, and connection strings with credentials never expose the login as a host.

## Security checklist

Before you run a shared panel:

- [ ] Use HTTPS (`cert` in `[tls]`, or a proxy with `proxy_headers` and `forwarded_allow_ips` in `[server]` set to the proxy). Never `insecure_cookies` on the internet.
- [ ] Use a long random secret, kept outside your code. Use a different one per deployment.
- [ ] Set `allow_hosts` in `[tls]` to your real host name.
- [ ] Give the database user of the panel only the rights it needs. For a look-only panel, a read-only database user and `--mode read-only`.
- [ ] Make few administrators. Give everyone else a role of your own that allows only what the person needs (start from a preset such as `viewer` or `editor`).
- [ ] Leave the notebook off, unless administrators really need it. If they do, prefer the [container mode](admin-notebook-security.md) to `local`.
- [ ] Turn the assistant on only if you accept that questions and query results go to the provider. Prefer a local model for sensitive data.
- [ ] Keep provider keys in the environment of a service account. Do not share one key between many people.
- [ ] Read the edit log (the `_beanie_admin_journal` collection) from time to time.
- [ ] Put the panel behind your usual protection (VPN, SSO proxy) if you have one. The panel is one more layer, not the only one.

What the panel does by itself:

- Every response carries a strict Content-Security-Policy (only its own scripts and styles, no inline script), `X-Frame-Options: DENY`, `nosniff`, no referrer, and `Cache-Control: no-store`. The scripts and styles are served from the package, with no outside requests.
- Pages are Jinja2 templates with autoescape. Data is never put into a page as HTML.
- Every request that changes something needs a same-origin check and the CSRF token of the person (a different token per session in the server mode).
- Local mode needs the start key and answers to loopback host names only. The server mode checks host names when you give `allow_hosts` in `[tls]`.
- Everything is read and written through the data service, so limits and database privileges apply. Changes are written to the edit log before they are made; if the log cannot be written, nothing changes.
- Every change to people, roles, and tokens writes an edit-log entry before executing and closes it with the result (detail includes `target`, plus `before`/`after` names only - never secrets):
    - **Verbs**: `user_add`, `user_roles`, `user_password` (name only, never a password), `user_delete`, `token_revoke` (token name in `before`), `role_delete`, plus per-section role entries (`role_rights`, `role_collections`, `role_extras`, `role_for_tokens`) and `grant`/`revoke` for the direct notebook right.
    - **CLI parity**: `user`, `role`, and `token` CLI commands write the same entries with `by: command line` and no user.
    - **History required**: With `AdminConfig(history=False)` (or `history = false`), **every account change in the panel is refused** with a hint to enable history (nothing changes). CLI commands always log and ignore `history = false`.
- A request body larger than 2 MB is refused.
- Errors are answered without details.

### Sensitive fields

Mark a field in the model and the object keeps it out of `repr`, `str`, logs and dumps. The panel shows it as it is, like any other field:

```python
from beanie import Document
from beanie.fields import Sensitive


class Customer(Document):
    name: str
    email: Sensitive[str]
```

A field of type `Sensitive[T]` protects the object, not the query. The panel does not mask it, does not refuse a filter, a sort or a group on it, and has no button or right to reveal it. To keep a field from a role, grant the role a view of the collection without that field. When you make or change a role on a collection with such fields, the role form warns once and names the fields.
