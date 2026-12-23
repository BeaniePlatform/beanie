# Admin panel: configuration file & flags

This page covers configuring the [admin panel](admin.md) with `beanie-admin.toml`, CLI flags, `AdminConfig`, TLS/reverse-proxy settings, operational limits, and health endpoints. For running server mode, roles, users, sessions, and embedding the panel in your own FastAPI site, see [Server mode and your site](admin-server.md).

## The config file

A shared deployment is best set up in a file, not in a long command. Write a TOML file and give it with `--config` (or the environment variable `BEANIE_CONFIG`). One file can be shared with `beanie mcp`: each command reads its own sections and keys and ignores the other's while still refusing unknown keys, unknown sections, secrets, and invalid values.

=== "beanie.toml"

    ```toml title="beanie.toml"
    run = "server"
    mode = "full"
    models = ["myapp.models"]  # (1)!

    [policy]
    service_collection = "_beanie_admin"

    [server]
    proxy_headers = true
    forwarded_allow_ips = "10.0.0.5"  # (2)!

    [tls]
    allow_hosts = ["admin.example.com"]

    [admin]
    title = "Shop admin"
    session_idle_timeout = "PT30M"  # (3)!
    session_absolute_timeout = "PT10H"
    notebook = "off"  # "off", "local" or "container"
    assistant = true  # needs beanie[admin-chat]
    ```

    1. Required: every collection shown in the panel must have a Beanie model.
    2. Trusted reverse-proxy IP(s); defaults to `127.0.0.1` only.
    3. Unified session defaults across server and embedded modes: 30 minutes idle, 10 hours absolute.

    ```shell
    beanie admin --config beanie.toml --connection-string-env MONGODB_URI
    ```

=== "CLI"

    ```shell
    beanie admin \
      --run server \
      --mode full \
      --models myapp.models \
      --connection-string-env MONGODB_URI \
      --proxy-headers \
      --forwarded-allow-ips 10.0.0.5 \
      --allowed-hosts admin.example.com \
      --title "Shop admin" \
      --session-idle-timeout PT30M \
      --session-absolute-timeout PT10H \
      --notebook off
    ```

=== "Python"

    ```python
    from datetime import timedelta
    from beanie import Document
    from beanie.platform.access import RunMode
    from beanie.platform.admin import (
        AdminConfig,
        SessionSettings,
        create_admin_app,
    )


    class Product(Document):
        name: str


    class Order(Document):
        total: float

    config = AdminConfig(
        run=RunMode.SERVER,
        secret=PANEL_SECRET,
        title="Shop admin",
        session=SessionSettings(
            idle=timedelta(minutes=30),
            absolute=timedelta(hours=10),
        ),
        assistant=True,
    )
    app = create_admin_app(config, uri=MONGODB_URI, models=[Product, Order])
    ```

A complete annotated `beanie-admin.toml` showing all available sections and keys:

```toml title="beanie-admin.toml"
run = "server"                     # "local" or "server"
mode = "full"                      # "read-only", "no-delete", or "full"
models = ["myapp.models"]          # required: modules defining Beanie models

[server]
host = "0.0.0.0"                   # bind address
port = 8080                        # listen port
proxy_headers = true               # trust X-Forwarded-For / X-Forwarded-Proto
forwarded_allow_ips = "10.0.0.5"   # trusted proxy IP(s); default "127.0.0.1"

[policy]
service_collection = "_beanie_admin"  # min 3 chars; hides matching prefixes
history = true                        # enable edit log
history_ttl = "P90D"                  # edit-log retention duration
history_memory_entries = 1000         # in-memory edit-log cap (local mode)

[tls]
cert = "/etc/ssl/admin.crt"        # TLS certificate path
key = "/etc/ssl/admin.key"         # TLS private key path
allow_hosts = ["admin.example.com"]
insecure_cookies = false           # allow cookies over plain HTTP (risky)

[admin]
title = "Shop admin"               # header and browser tab title (non-empty)
session_idle_timeout = "PT30M"     # ISO 8601 idle timeout (server mode)
session_absolute_timeout = "PT10H" # ISO 8601 max session span (server mode)
secret_env = "BEANIE_SECRET"       # env var holding the deployment secret
mcp_url = "https://mcp.example.com/mcp"
analysis_max_rows = 10000          # row cap for Analysis

assistant = true                   # enable AI assistant (beanie[admin-chat])
assistant_auto_limit = 10          # max docs Auto mode changes without asking
assistant_chat_ttl = "PT1H"        # ISO 8601 TTL for unused assistant chats

notebook = "container"             # "off", "local", or "container"
notebook_uri_env = "BEANIE_NOTEBOOK_URI"  # env var for read-only login
notebook_timeout = 600             # cell timeout in seconds
# Container notebook runner & storage keys (see container setup & image docs):
# notebook_runner, notebook_runners, notebook_gateway,
# notebook_runner_token_env, notebook_gateway_token_env,
# notebook_folder, store_sensitive_outputs, output_retention_days,
# notebook_image
```

Every key can also be set via a CLI flag (field name with dashes), alongside `--config`, `--open`, and connection options (`--connection-string-env`, `--connection-string-file`, `--database`):

| Section / Key | CLI flag | Default | Purpose |
| --- | --- | --- | --- |
| `run` | `--run` | `local` | Run mode (`local` or `server`). |
| `mode` | `--mode` | `full` | Panel ceiling (`read-only`, `no-delete`, `full`). Unlike `beanie admin`, `beanie mcp` has no top-level `mode` key (`[mcp.local]` defaults to `read-only`; server mode uses token scopes). |
| `models` | `--models` | *(required)* | Modules declaring Beanie models (repeatable). |
| `[server] host`, `port` | `--host`, `--port` | `127.0.0.1`, `8080` | Bind address and port (same section as `beanie mcp`). |
| `[server] proxy_headers`, `forwarded_allow_ips` | `--proxy-headers`, `--forwarded-allow-ips` | `false`, `127.0.0.1` | Trust `X-Forwarded-*` headers only from listed proxy IPs. |
| `[policy] service_collection` | `--service-collection` | `_beanie_admin` | Prefix for internal collections (min 3 characters). |
| `[policy] history`, `history_ttl`, `history_memory_entries` | `--history`, `--history-ttl`, `--history-memory-entries` | `true`, unset, `1000` | Edit-log toggle, retention, and local in-memory cap. |
| `[tls] cert`, `key` | `--tls-cert`, `--tls-key` | unset | TLS certificate and private key paths. |
| `[tls] allow_hosts`, `insecure_cookies` | `--allowed-hosts`, `--insecure-cookies` | unset, `false` | Allowed `Host` names and opt-in for plain-HTTP cookies. |
| `[admin] title` | `--title` | `"Beanie admin"` | Title shown in the panel header and browser tab (never empty). |
| `[admin] session_idle_timeout` | `--session-idle-timeout` | `PT30M` | Server-mode idle timeout (ISO 8601 duration). |
| `[admin] session_absolute_timeout` | `--session-absolute-timeout` | `PT10H` | Server-mode maximum session duration (ISO 8601 duration). |
| `[admin] secret_env` | `--secret-env` | `BEANIE_SECRET` | Environment variable name holding the deployment secret. |
| `[admin] mcp_url` | `--mcp-url` | unset | Public MCP server URL shown in the My tokens snippet. |
| `[admin] analysis_max_rows` | `--analysis-max-rows` | `10000` | Maximum rows processed by Analysis. |
| `[admin] assistant`, `assistant_auto_limit`, `assistant_chat_ttl` | `--assistant`, `--assistant-auto-limit`, `--assistant-chat-ttl` | `false`, `10`, `PT1H` | Assistant toggle, Auto-mode doc limit, and unused-chat TTL (ISO 8601). |
| `[admin] notebook`, `notebook_uri_env`, `notebook_timeout` | `--notebook`, `--notebook-uri-env`, `--notebook-timeout` | `off` (server), `BEANIE_NOTEBOOK_URI`, `600` | Notebook kind, dedicated login env var, and cell timeout. |
| `[admin] notebook_runner`, `notebook_runners`, `notebook_gateway`, `notebook_runner_token_env`, `notebook_gateway_token_env`, `notebook_folder`, `store_sensitive_outputs`, `output_retention_days`, `notebook_image` | `--notebook-runner`, `--output-retention-days`, etc. | *(see container docs)* | Container notebook runner and storage settings (see [Set up the container notebook](admin-notebook-container.md) and [Notebook image](admin-notebook-image.md)). |

!!! note "Config precedence, validation, and secret safety"
    - **Precedence**: CLI flags override the config file, and the config file overrides defaults. Unknown keys, wrong types, or typos fail at startup and name the offending key.
    - **No secrets in files**: **The connection string and the secret are refused in the file** and have no CLI flag that accepts raw values. Keep them in the environment (`--connection-string-env`, `--connection-string-file`, `BEANIE_SECRET` / `--secret-env`) so `beanie-admin.toml` can live safely in your repository.
    - **`service_collection` minimum length**: Must have at least three characters because the policy hides every collection that starts with it. A shorter name (such as `ab`) stops `beanie admin` and every `user`, `role`, `token`, and `history` command with `service_collection: String should have at least 3 characters` and writes nothing.
    - **Session timeout checks**: Leaving out either timeout keeps its default. An idle span longer than the absolute span (explicit or default) stops startup naming both keys. Local mode has no sessions and refuses both keys and both flags.

In your own code, `AdminConfig(hasher=PasswordHasher(...))` gives the accounts of the panel a password hasher of your own (for example a cheap one in a test); the default is the policy of the accounts (at least 10 characters, scrypt). It is a Python argument only, there is no key for it in the file.

When the panel is part of your own site, the same switches are fields on `AdminConfig` (`notebook`, `notebook_uri`, `notebook_timeout`, `assistant`, `assistant_auto_limit`, `assistant_chat_ttl`, `notebook_limits`). Per-collection rules (`run_hooks`, `history_ttl`) are set via `[collections.NAME]` TOML tables or on each model's `ModelAdmin`.

`AdminConfig` and `Principal` are frozen Pydantic models that accept settings by name and reject unknown keys:

- A wrong type or unknown key raises Pydantic's `ValidationError` naming the field.
- A Beanie rule violation (such as an unknown mode or empty name) raises a `BeanieError` (`AdminSettingsError` or `AccessError`) with a hint.
- To modify a config, make a copy with `config.model_copy(update={"title": "Mine"})` (note that `model_copy` does not re-run validation).

### Notebook limits

Notebook resource limits live under `[admin.notebook_limits]` in TOML (or `AdminConfig.notebook_limits` with `from beanie.notebook import NotebookLimits`), and every key also has a matching CLI flag:

```toml title="beanie-admin.toml"
[admin.notebook_limits]
max_cells = 100               # default 60, max 500
notebook_import_parallel = 4  # default 4, max 8 (excess gets "import busy")
```

- Each key is an integer from `1` up to its maximum; omitted keys keep their defaults (see [the notebook page](admin-notebook.md) for what each key limits).
- Supported keys: `max_notebooks`, `max_cells`, `max_code`, `max_notebook_title`, `max_text`, `max_stream`, `max_stream_slack`, `max_rows`, `max_columns`, `max_cell_text`, `max_cell_value`, `max_column_name`, `max_source_name`, `max_error_name`, `max_error_message`, `max_failed_message`, `max_reason`, `max_upload`, `max_file_compressed`, `max_cell_output`, `max_import_title`, and `notebook_import_parallel`.
- An out-of-range value stops startup naming the key, for example: `[admin.notebook_limits] max_cells must be from 1 to 500, got 501`.

## TLS and reverse-proxy settings

- The panel refuses to start without at least one user, and refuses plain HTTP on a network address unless you give a certificate (`cert` and `key` in `[tls]`), say that a proxy ends TLS (`proxy_headers` in `[server]`), or accept the risk with `insecure_cookies` in `[tls]`.
- `allow_hosts` in `[tls]` limits the host names the panel answers to.
- `proxy_headers` (in `[server]`) makes the panel believe the `X-Forwarded-For` and `X-Forwarded-Proto` headers, but only from the addresses in `forwarded_allow_ips`. The default is `127.0.0.1`: a proxy on the same machine. A proxy on another host, or in a container network, must be listed (`forwarded_allow_ips = "10.0.0.5"` or several, separated by commas). Without that list the panel would believe any client that can reach the port, and a client could fake its address in the logs and the lockout, or send `X-Forwarded-Proto: https` to pass the secure-cookie check. `*` believes every client; it prints a warning and is only right when nothing but the proxy can reach the port.
- The panel compares the page that sends a change (the `Origin` header) with its own scheme, host and port, the same rule as `beanie.auth`: an `Origin` that does not match is accepted only when the browser says `Sec-Fetch-Site: same-origin` or `none`. Behind a proxy that ends TLS the panel sees `http` unless `proxy_headers` is on, so a client that sends no `Sec-Fetch-Site` (an old browser) is refused with 403 when its page is `https`. In embedded mode the server of your site must pass the scheme on in the same way.

## One policy for the whole panel

The panel takes the same policy as the MCP server (`beanie mcp`), with the same words: both configs are built on the same limits class, so a limit has one name, one check (a whole number of 1 or more) and one default in both; only `max_affected` starts higher here. It applies to everyone who uses the panel, before their role is looked at, and to every page: the lists, the document pages, the export, the Query and Analysis pages, the schema and statistics, and the assistant.

| Setting (field of `AdminConfig`) | What it does | Default |
| --- | --- | --- |
| `select_names` | Only these exact collection names are visible. Together with `select_prefixes`, empty means all. | all |
| `select_prefixes` | Only collections whose name starts with one of these prefixes are visible. Together with `select_names`, empty means all. | all |
| `exclude_names` | Exact collection names to hide. Exclusions always win over selection. The collections that start with `system.` and the service collection are always hidden. | none |
| `exclude_prefixes` | Collection prefixes to hide. Exclusions always win over selection. | none |
| `default_limit` | How many documents a read returns when it names no limit. | 20 |
| `max_limit` | The most one read returns. Pages and exports are cut to it. | 200 |
| `max_time_ms` | The time limit of every query, in milliseconds. | 10000 |
| `max_scan_docs` | Refuse a query that reads all of a collection larger than this. | none |
| `max_affected` | The most documents one write may change. The panel is for a person who sees the count first, so its default is higher than the 100 of an agent. | 1000 |
| `allow_hard_delete` | Let the panel remove rows of a model with soft delete for good ("delete for good"). Without it such a model can only be marked as deleted. | off |

Each setting of this table is also a key of the `[policy]` section of the config file and a flag of `beanie admin` (the key with dashes: `--max-limit 100`, `--max-affected 500`, `--exclude-names payments --exclude-names audit`, `--allow-hard-delete`), the same ones as `beanie mcp`. `service_collection`, `history`, `history_ttl` and `history_memory_entries` are `[policy]` keys and flags in the same way. The three ways are checked by the same field of the config, a flag beats the file, and a setting nobody gives keeps its default.

```python
from beanie.platform.access import RunMode

create_admin_app(
    AdminConfig(
        run=RunMode.EMBEDDED,
        secret=PANEL_SECRET,
        exclude_names=("payments",),
        exclude_prefixes=("audit_",),
        max_limit=100,
    ),
    uri=...,
    auth=who,
    models=[Product, Order],
)
```

From the command line the same settings are the `[policy]` section of the config file, the same keys as in `beanie mcp`: `select_names`, `select_prefixes`, `exclude_names`, `exclude_prefixes`, `default_limit`, `max_limit`, `max_time_ms`, `max_scan_docs`, `max_affected` and `allow_hard_delete`.

```toml
[policy]
exclude_names = ["payments"]
exclude_prefixes = ["audit_"]
max_limit = 100
```

A role only adds to this. The mode of a role lowers the mode, and the collections of a role narrow the panel's selection (`select_names` / `select_prefixes`): a collection stays only if both cover it, so the result is never wider than either. A role can never show a collection the panel hides or raise a limit.

The pages that need a fixed number of rows (a page of the table, the analysis table, the statistics, the list of indexes) take the smaller of that number and `max_limit`, so a small `max_limit` makes them show less but never makes them fail. An action on selected documents runs on at most `min(100, max_limit)` documents at a time. A `default_limit` above `max_limit`, or a limit below 1, is an error when the panel starts.

The largest value of the `limit` step of an Analysis is a different thing from `max_limit` (see [Analysis](admin-data.md#analysis)): it cuts the rows before the later steps, and the table is cut to `max_limit` afterwards.

## When the database or a rule fails

A page that cannot reach the database answers as a page (HTTP 503 "The database cannot be reached"), a page that is refused by the access rules or a filter answers 400 with the words of the error, and a call to `/api/` answers the same as JSON. None of them shows the raw error of the driver. A number with more digits than a 64 bit integer in a condition on an integer field is a `FilterError`, not a crash.

## Health and ready checks

Both products answer two paths for a container or a load balancer. They are open to everyone, need no login or key, and say nothing about your data.

```shell
curl -i http://localhost:8080/health   # 200 {"status":"ok"}
curl -i http://localhost:8080/ready    # 200 {"status":"ok"} or 503 {"status":"unavailable"}
```

`/health` says the process is alive. It never asks the database, so a slow database does not get the container killed. `/ready` pings the database and waits up to 2 seconds: 503 means the database did not answer in time (or at all), so stop sending traffic here, but do not restart. Use `/health` as the liveness probe and `/ready` as the readiness probe.
