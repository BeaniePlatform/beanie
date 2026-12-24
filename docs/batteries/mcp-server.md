# Server Mode, Roles & Config

This guide covers local and server-mode rights, `[policy]` limits, audit journal retention, `beanie.toml` configuration, and shared HTTP deployments with roles, users, and API tokens.

For installation, local quick start, and client setup, see [Overview & Quick Start](mcp.md). For queries, saved queries, and writes, see [Queries, Writes & Saved Queries](mcp-tools.md).

## How much may it do: the rights

The MCP is a tool of a person and has no rights of its own. A client may do what its rights say, and the database user's own privileges are the ceiling. `beanie mcp` has no `--mode` CLI flag, and it ignores top-level `mode` in a shared `beanie.toml` (which belongs to `beanie admin`). Local rights come from `[mcp.local]` (or `McpConfig(local_role=...)`), and server rights come from tokens.

In the server mode the rights of a client are the rights of its token (see below). In the local mode (stdio, or HTTP on loopback) there is no login and no token, so the rights are an `AccessRole` that you give to `McpConfig`:

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Prefix,
    Right,
)
from beanie.platform.mcp import McpConfig

config = McpConfig(
    local_role=AccessRole(
        name="local",
        mode=Mode.NO_DELETE,
        collections=Collections.SELECTED,
        select=(Prefix("orders"),),
        rights=frozenset({Right.READ, Right.QUERY, Right.EDIT}),
    ),
)
```

It is the same object as a role of a person: how it chooses its collections, a ceiling of the mode, the rights it lists, and exclusions. A collection the role does not allow is not visible. Rights of administration and the notebook are never held by the local run. Export and History may be listed because the panel uses them; the MCP server has no tool for export or history in 3.0, so they change nothing here.

Without it the local MCP only reads: View and Query on every collection (all collections, `read-only`), because a language model is the one asking. Give it more only when you want the model to change data. The setting is for the local run; with `--run server` it is refused, because there the token holds the rights.

What the database user may do lowers the rights further. Nothing can raise them.

## What it may see and how much it may read

These are keys in the `[policy]` section of the [config file](#a-config-file-and-your-models).

| Key | What it does |
| --- | --- |
| `select_names` | Exact collection names that stay visible. Empty together with `select_prefixes` means all. |
| `select_prefixes` | Collection name prefixes that stay visible. Empty together with `select_names` means all. |
| `exclude_names` | Exact collection names to hide. Exclusions always win over selection. The collections that start with `system.` and the service collection are always hidden. |
| `exclude_prefixes` | Collection name prefixes to hide. Exclusions always win over selection. |
| `default_limit` | Rows returned when the client gives no limit. Default 20. |
| `max_limit` | The most rows one answer may have. Default 200. |
| `max_time_ms` | Time limit for every query. Default 10000. |
| `max_scan_docs` | Refuse a query that would read all of a collection larger than this. |
| `max_affected` | The most documents one write may change. Default 100. |
| `allow_hard_delete` | Let `hard: true` remove rows of a soft delete collection for good. Off by default. |

Every one of these is also a flag of the command, the key with dashes (`--max-limit 50`, `--select-names orders --select-names customers`, `--allow-hard-delete` / `--no-allow-hard-delete`), and a field of `McpConfig` in Python. The three ways give the same value and are checked by the same field (`--max-limit 0` and `max_limit = 0` in the file say the same thing). A flag beats the file; a setting nobody gives keeps its default. The same holds for `service_collection`, `history` (`--history` / `--no-history`), `history_ttl` (`--history-ttl P90D`) and `history_memory_entries` (`--history-memory-entries 10000`), which are keys of `[policy]` too.

Fields that a model marks `Sensitive[T]` are not hidden or changed in an answer: the type protects the object (`repr`, `str`, logs and dumps), not a query. A role that may read a collection reads all its fields. To keep a field from a role, give the role the collections without sensitive data (`non_sensitive`), or name only the collections it needs (see [Sensitive fields](../odm/sensitive.md)). The `describe` tool names the fields a model marks `Sensitive[T]` (`sensitive: true`), so a client knows where the values are. Granting a role on a collection with such fields shows a warning once, when the role is made or changed. The database user can still read everything its rights allow, so give it only the rights the server needs.

## The journal of changes

In server mode, every agent write is logged to `<service_collection>_journal` (`_beanie_admin_journal` by default) **before** the write runs and closed **after** it completes:

- **What is recorded:** who (user and token name, never the token value), door (`mcp`), action, collection, document IDs, and outcome (`done`, `failed`, or `failed_partial_unknown` if a multi-document write broke off mid-way). An entry left unclosed by a process crash appears in history as `unknown`, not `failed`. Dry runs and refused requests write no entry.
- **No field values logged:** entries store only the names and shape of filters, updates, or pipelines (values are replaced with `...`), plus `changes` and `removed` field names (up to 100). Single-document deletes also record field names under `document` (no values), and the admin panel history tab displays changed fields regardless of which door made the change.
- **Fail-closed journaling:** if the journal entry cannot be written, the change is not executed (the database user must have write privileges on `<service_collection>_journal`). The MCP client receives the same message as the admin panel, while driver details stay in server logs.
- **Error redaction:** clients see the message and hint of `AccessError`, `QueryError`, `ToolArgumentError`, `ToolError`, and `JournalError` with connection strings and provider keys redacted and truncated to 500 characters. Database refusals (`database_failed`) return only a short fixed message, never raw driver text.

### How long the journal is kept

Two keys of `[policy]`, the same in `beanie admin` and `beanie mcp`:

```toml
[policy]
history = true          # false: no journal at all; the panel then refuses every change of people, roles and tokens
history_ttl = "P365D"   # ISO 8601 duration ("P12W", "PT24H"), or "forever"
```

A `history_ttl` longer than 36500 days (`P36500D`) is refused when the server starts: write `forever` to keep the journal without expiry.

Each journal entry gets an `expires_at` timestamp, and MongoDB removes expired entries automatically via a TTL index (`journal_expiry`) created on the first entry:

- **Missing index privileges:** if the database user cannot create indexes, entries are still written, a warning is logged once, index creation is retried on the next entry, and entries do not expire until the index exists.
- **Security entries never expire:** entries for users, roles, tokens, approvals, and `history retain` have `security: true`, carry no `expires_at`, and are never modified by `history retain`.
- **Interrupted & failed reads:** a stopped call closes its entry as `interrupted` (failures to close are logged). An unreadable history always returns an error, never an empty list.
- **Storage by mode:** one shared factory configures both MCP and Admin. Server and embedded runs store history in the journal collection (default 365 days, `timedelta(days=365)`). Local runs keep history in memory (lost on exit, user `None`, capped at `history_memory_entries`, 10,000 by default, dropping oldest entries of any kind first). `history = false` disables journaling, and an invalid duration halts startup.
- **Per-model override:** in Python, set `history_ttl = timedelta(days=3)` or `Keep.FOREVER` on the model's `ModelAdmin`.

The span of one collection can be written in the config as a table named after the collection, the same in `beanie admin` and `beanie mcp`:

```toml
[collections.payments]
history_ttl = "P2555D"
```

`[collections.NAME]` tables are read once at startup and shared by both `beanie admin` and `beanie mcp` (each entry holds `run_hooks` and `history_ttl` for both doors; in the admin panel, `ModelAdmin` can also set them):

- **Unknown collection name:** logged once per connection as a warning (`table [collections.Orders] matches no collection in shop` on `beanie.platform.access`), and startup continues.
- **Unknown key:** halts startup and lists the valid keys (`history_ttl`, `run_hooks`). Passing `soft_delete` fails with a hint to set `Settings.use_soft_delete = True` on the model.
- **Duplicate configuration:** setting the same key for a model in both Python (`ModelAdmin`) and `beanie.toml` is a startup error (`"keep one"`).

A changed `history_ttl` only reaches NEW entries. To apply a value to the entries already written, run the command at a terminal (it is the same under `beanie admin` and `beanie mcp`, and it is not reachable from the panel, an API or a tool):

```
beanie admin history retain --ttl P90D --dry-run
beanie admin history retain --ttl P90D
beanie admin history retain --ttl forever
beanie admin history retain --collection payments --ttl P2555D
```

`history retain` sets `expires_at` to each entry's timestamp plus the given TTL (`forever` clears `expires_at`; `--only-missing` skips entries that already have one):

- **Preview & safety:** first reports counts (matched, would be stamped, unchanged, skipped due to per-collection `[collections.NAME]` `history_ttl` unless targeted with `--collection`, and would be deleted now). If any entries would be deleted, it prompts you to type the count (non-interactive runs require `--yes`). `--dry-run` changes nothing.
- **TTL index & deletion:** creates `journal_expiry` if missing (stopping with a hint if denied). MongoDB deletes newly expired entries within about a minute.
- **Audited & resumable:** writes its own `history_retain` (`via: cli`) journal entry first (pass `--operator NAME` to override the OS user) and aborts if the journal is unwritable. Runs in batches so re-running finishes an interrupted job; backups are untouched.

## A config file and your models

Settings live in a TOML file sharing the same format and keys as `beanie admin`. CLI flags override the config file; connection strings and encryption keys are never read from `beanie.toml`.

| Config section | Keys |
| --- | --- |
| Top level | `run`, `models` |
| `[server]` | `host`, `port`, `proxy_headers`, `forwarded_allow_ips` |
| `[policy]` | `select_names`, `select_prefixes`, `exclude_names`, `exclude_prefixes`, `default_limit`, `max_limit`, `max_time_ms`, `max_scan_docs`, `max_affected`, `allow_hard_delete`, `service_collection`, `history`, `history_ttl`, `history_memory_entries` (shared with `beanie admin`) |
| `[mcp]` | `transport` |
| `[mcp.local]` | `mode`, `collections`, `select_names`, `select_prefixes`, `exclude_names`, `exclude_prefixes`, `rights` (or `McpConfig(local_role=...)` in Python) |

CLI-only and connection flags: `--config`, `--run`, `--host`, `--port`, `--transport`, `--models`, `--keys-file`, `--keys-env` (defaults to `BEANIE_KEYS`), `--proxy-headers` / `--no-proxy-headers` (off by default), `--forwarded-allow-ips`, matching flags for each `[policy]` key (`--max-limit`, `--history-ttl`, ...), and `--connection-string`, `--connection-string-env`, `--connection-string-file`, `--database`, `--connect-timeout-ms`.

In your own code `McpConfig` and `open_session` come from the package (`from beanie.platform.mcp import McpConfig, open_session`; the module is experimental). `McpConfig(hasher=PasswordHasher(...))` gives the accounts of the server a password hasher of your own; the default is the policy of the accounts. It is a Python argument only, there is no key for it in the file.

```toml
# beanie.toml
models = ["myapp.models"]

[policy]
select_names = ["orders", "customers"]
max_limit = 200
```

```bash
beanie mcp --connection-string-env BEANIE_URI --config beanie.toml
```

The file can also be named by the environment variable `BEANIE_CONFIG`.

`--models myapp.models` (or `models` in `beanie.toml`) is required and registers your Beanie models with the server:

- **Model-only visibility:** collections without a model are omitted from `describe`, cannot be read or modified, and cannot be targeted by `$lookup` or `$unionWith` (refused with a hint to add the model). At startup, skipped collections are logged as a warning on `beanie.platform.access`: `collections without a model are not shown in shop: tmp_import (add their models to --models to see them)`.
- **Missing `--models`:** startup halts and points to `beanie generate models` and `beanie generate app` (see [why](admin-models.md)). Your project directory must be importable (see [Your project must be importable](admin.md#your-project-must-be-importable)).
- **Embedded vs CLI initialization:** `beanie mcp --models` initializes models automatically without touching indexes. When embedding via `open_session(..., models=[...])`, call `init_beanie` yourself first - uninitialized models are refused with a hint. Code queries know the models, and links are resolved.

One shared `beanie.toml` file can hold settings for both `beanie admin` and `beanie mcp` (including `mode`, `[admin]`, `[admin.notebook_limits]`, `[tls]`, `[mcp]`, and `[mcp.local]`): each command reads its own settings and ignores the other's while still refusing unknown keys, unknown sections, secrets, and invalid values.

## Server mode: a shared deployment

For a team, run one server over HTTP with a user for each person and a token for each client:

```shell
beanie mcp --connection-string-env BEANIE_URI --database shop role create viewer --preset viewer
beanie mcp --connection-string-env BEANIE_URI --database shop user create ann --role viewer
beanie mcp --connection-string-env BEANIE_URI --database shop token create ann --name laptop --expires 90d

beanie mcp --connection-string-env BEANIE_URI --database shop --models myapp.models \
    --run server --transport http --host 0.0.0.0 --port 8765 --proxy-headers
```

The connection options go before the subcommand and are left out of the examples below.

`--run server` needs `--transport http` and at least one user. The server speaks plain HTTP and refuses to bind a non-loopback address without `--proxy-headers` (or `proxy_headers = true` in `[server]`): a token travels in a header, so **put a proxy with TLS in front of it** and never expose the port to the internet without one.

A client sends the token as a header:

```json
{
  "mcpServers": {
    "shop": {
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer <token>"}
    }
  }
}
```

### Roles, users and tokens

A role is the most a person may do and see (see [the roles of the panel](admin-server.md#roles) for what a role is made of). The only built-in role is `admin`, which may do everything. `viewer`, `editor`, `guest`, `analyst` and `read-only-strict` are presets: they make an ordinary role of your own.

```shell
beanie mcp role create viewer --preset viewer
beanie mcp role create support --mode read-only --collections all
beanie mcp role list
beanie mcp role delete support
```

`--preset NAME` starts from a preset. `--mode` is the ceiling of the role, `--collections all|non-sensitive|selected` chooses its collections (with repeatable `--select-name` / `--select-prefix` for `selected`, and `--exclude-name` / `--exclude-prefix` in every mode), `--right NAME` adds a right by its exact enum value, and `--for-tokens` allows the role to be used when creating API tokens. A role has one mode and one list of rights for all its collections: a different right for each collection is two roles for the person, which merge (see [several roles, one person](admin-server.md#several-roles-one-person)). `role list` shows the preset a role equals, or `custom`.

Add, Change and Delete (and restoring) need View on the same collection: a role or a token that lists one of them without View is refused with a hint that names View, and the `change` tool is offered only to a client that holds a write together with View.

| Preset | What it holds on every collection |
| --- | --- |
| `viewer` | View, Query, Export, History; the assistant; read-only |
| `editor` | what `viewer` holds, plus Add and Change; no-delete |
| `guest` | View, only on the collections you name (at least one) |
| `analyst` | View, Query, Export, History; the assistant; the notebook with direct database access (read what it says on the form first); nothing that changes data |
| `read-only-strict` | View and Query only: no export, no history, no assistant |

There is no `admin` preset: administrator access belongs exclusively to the built-in `admin` role, and creating a custom role with every right on every collection is refused (`"the full set of rights belongs to the built-in role admin"`). Only `analyst` includes the direct notebook.

For soft-delete collections, both soft and hard deletes require the `Delete` right (there is no separate hard-delete right), and hard deletes also require `allow_hard_delete` on the server. Because a soft delete updates `_deleted_at`, the required MongoDB privilege for `Delete` on a soft-delete collection is `update`, not `remove`. A database user with only `remove` is refused for both soft and hard deletes, while a user with only `update` passes the right check and then fails at MongoDB on a hard delete.

A user has a list of roles. `--role` is repeated for each one, and `user role` replaces the whole list with the names after it:

```shell
beanie mcp user create ann --role support --role viewer
beanie mcp user role ann viewer editor
beanie mcp user list
beanie mcp user delete ann        # deletes the tokens too
```

A person with several roles holds the merge of them (see [several roles, one person](admin-server.md#several-roles-one-person)). A role named twice in the list of roles is refused with `AccessError`, which names the role.

A token is for one client of one user, a laptop or a script. It is shown once, when it is made, and cannot be read again:

```shell
beanie mcp token create ann --name laptop --scope read-only --scope read --scope aggregate --expires 90d
beanie mcp token list ann
beanie mcp token revoke ann laptop
```

A token only narrows its user, and it is never an administrator: a token of an administrator holds the data rights it names and nothing else.

A new password does not end the API tokens of a person by itself: API tokens end only with the box "Also end my API tokens" on the password page of the panel (off when a person changes their own password, on by default when an administrator resets the password of another person). After a suspected compromise tick the box, also when you change your own password: by default your tokens stay. A token can always be ended by name with `token revoke`.

`--expires` takes a day that is not before today and at most 36500 days away; a date in the past or too far away is refused and no token is made.

A token carries a `TokenLimit` that intersects with what its user currently holds:

- **Mode & data rights (`--scope`, repeatable):** at most one mode (`read-only`, `no-delete`, `full`) and exact data right names (`read`, `aggregate`, `export`, `history`, `insert`, `update`, `delete`). Omitting `--scope` grants the user's data rights only - tokens are never administrators (administrator rights are session-only).
- **Collections:** optional `--select-name` and `--select-prefix` to narrow reachable collections.
- **No escalation:** requesting a mode, right, or collection above the user's roles is refused at creation with a hint. Comma-separated lists, `--role`, and rights files are not accepted.
- **Expiry (`--expires`):** accepts `90d`, `12w`, `1y`, `never`, or an ISO date like `2027-01-31` (defaults to `90d`).

When the mode of a token is lowered by the roles, the server writes a `WARNING` on the logger `beanie.platform.mcp` with the user, the token and the reason, and the `describe` answer for `policy` carries the same text as `mode_note`. Because a token is never an administrator, MCP token clients never see the names of closed collections (`denied_collections`) in that answer.

What a client may do is the narrowest of three things: the roles of the user, the limit of the token, and the rights of the database user. The collections the server hides are hidden for everyone. If the roles of the user choose collections and the server sets `select_names` or `select_prefixes` too, only what both cover stays.

A role that holds no right about data at all (only the notebook, or nothing) reads nothing: the server and the admin panel give it no collection.

A changed role, revoked token, or expired token takes effect within about 5 seconds with no restart. Active streams re-check their token on the same cadence and close if the token is revoked or its policy changes. A request whose token is revoked before the response has started gets `401`.

Unknown tokens receive `401` and are rate-limited over a 10-second window (returning `429` with `Retry-After` and zero database reads when exceeded):

| Scope | Limit per 10 seconds |
| --- | --- |
| One source IP + one token prefix | 30 |
| One source IP (all unknown tokens) | 300 |
| Whole server | 3,000 |

Protection for legitimate clients:

- **Known-good token exemption:** any token seen valid within the last 10 minutes is never counted against or blocked by these limits, and the server-wide cap never blocks a source that sent a valid token in the last 10 minutes. Brand-new tokens wait only while their own source is over limit.
- **IP normalization:** IPv4-mapped addresses share their IPv4 bucket (`::ffff:10.0.0.5` -> `10.0.0.5`); IPv6 addresses are bucketed by `/64` prefix so per-source limits target one machine rather than an entire `/48`.
- **Reverse proxies:** without `--proxy-headers` and `--forwarded-allow-ips`, all clients share the proxy's source bucket, letting an unknown-token flood delay new clients behind the proxy.

Behind a reverse proxy, every client appears to come from the proxy's IP unless forwarded headers are enabled. `beanie mcp` uses the same proxy flags as uvicorn and `beanie admin`:

- **`--proxy-headers` (`[server].proxy_headers`, off by default):** reads the client address from `X-Forwarded-For` only for requests arriving from trusted proxies.
- **`--forwarded-allow-ips` (`[server].forwarded_allow_ips`):** comma-separated trusted proxy IPs (requires `--proxy-headers`; defaults to `127.0.0.1` when enabled; use `*` only when nothing except your proxy can reach the port). If five distinct tokens arrive from one address, the server logs a warning naming both options.
- **`--allowed-hosts` (`[tls].allow_hosts`, repeatable):** required when running `beanie mcp --transport http` on a loopback address behind Caddy, Traefik, or nginx. List the public hostnames clients send; otherwise loopback binds accept only loopback `Host` and `Origin` headers and refuse others with `421` / `403`.

The HTTP server keeps no session: every request carries its own token and is answered on its own, and the server sends no `Mcp-Session-Id`. You can run several instances behind one address with no sticky routing: a request may land on any of them, whatever instance answered the one before. A client that sends an `initialize` still gets the answer, a client may call a tool with no `initialize` first, and an `Mcp-Session-Id` that a client sends is ignored. The server cannot start a message of its own to a client (no notification, no resumed stream), and the toolbox sends none. The counts that shape a flood of unknown tokens are kept in each instance, so with several instances the ceilings are per instance.

The same users, roles and tokens are used by the [admin panel](admin.md) when it runs in its server mode, if both point at the same service collection.

### Health and ready checks

Both products answer two paths for a container or a load balancer. They are open to everyone, need no login or key, and say nothing about your data.

```shell
# the MCP server listens on 8765 (the admin panel on 8080) unless you set --port
curl -i http://localhost:8765/health   # 200 {"status":"ok"}
curl -i http://localhost:8765/ready    # 200 {"status":"ok"} or 503 {"status":"unavailable"}
```

`/health` says the process is alive. It never asks the database, so a slow database does not get the container killed. `/ready` pings the database and waits up to 2 seconds (the answer is kept for 1 second, so a caller that asks in a loop does not load the connection pool): 503 means the database did not answer in time (or at all), so stop sending traffic here, but do not restart. Use `/health` as the liveness probe and `/ready` as the readiness probe.

### The database user of a server

In the server mode the server keeps its users, roles and tokens in the database, in the service collection (`_beanie_admin` by default, change it with `service_collection` in `[policy]` of the config file or with `--service-collection`; the name must have at least three characters, a shorter one is refused with `service_collection: String should have at least 3 characters`) and the collections named after it: `_beanie_admin_users`, `_beanie_admin_identifiers`, `_beanie_admin_roles` and `_beanie_admin_tokens`. They are created on the first write. The clients can never read or change them: they are always hidden.

Give the database user of the server **read on the data, and write only on these collections**. Then even a mistake in the rights of a token cannot change your data. In `mongosh`:

```javascript
db.getSiblingDB("admin").createRole({
  role: "beanieMcp",
  roles: [{role: "read", db: "shop"}],
  privileges: ["", "_users", "_identifiers", "_roles", "_tokens"].map(s => ({
    resource: {db: "shop", collection: "_beanie_admin" + s},
    actions: ["find", "insert", "update", "remove", "createIndex"]
  }))
})
```

If the rights you give (the local role, or the rights of a token) change data, the database user needs the matching privileges on the data as well.

`beanie mcp user` and the other management commands need the same rights. If the database user may not write the service collection, they say so.
