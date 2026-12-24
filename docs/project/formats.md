# Formats and compatibility

Some texts and numbers that Beanie writes are read by another program: the names in the documents of the database, the values of an enum that a queue stores, the codes of a protocol. A change to one of them can break a program that is not Python and is not under your eye, so Beanie keeps them stable across 3.x.

## What is promised

A format is a constant in an enum: a `StrEnum` for text, an `IntEnum` for numbers. In 3.x:

- **the value of a member is the promise.** `State.CREATED` is stored as `"CREATED"`; the value does not change inside 3.x.
- **the name of a member is internal.** Code that reads the enum may find the name changed; the stored value does not move.
- a new member may be added in a minor release.

Any intentional breaking change to a wire format, stored key, or CLI command is documented in the [changelog](changelog.md).

## The command line

The commands and options of `beanie` (`beanie migrations run`, `--connection-string`, and the rest - including parameter kinds, required flags, and environment variables) follow the same compatibility promise across 3.x. New commands or options may be added in minor releases; existing ones are never renamed or removed without deprecation and a [changelog](changelog.md) entry.

## Shared configuration file (`beanie.toml`)

`beanie admin` and `beanie mcp` share one TOML configuration schema (passed via `--config` or `BEANIE_CONFIG`). Each command validates the shared file and ignores sections that belong only to the other command; unknown keys are refused at start. Most keys correspond to CLI flags, while some use a different flag name (for example `[tls] cert` -> `--tls-cert`, `[tls] allow_hosts` -> `--allowed-hosts`) or exist only in the file (`[collections.<name>]`).

| Section | Applies to | Keys |
|---|---|---|
| `(top level)` | Admin & MCP | `run`, `models`, `mode` (Admin only) |
| `[policy]` | Admin & MCP | `allow_hard_delete`, `default_limit`, `exclude_names`, `exclude_prefixes`, `history`, `history_memory_entries`, `history_ttl`, `max_affected`, `max_limit`, `max_scan_docs`, `max_time_ms`, `select_names`, `select_prefixes`, `service_collection` |
| `[server]` | Admin & MCP | `forwarded_allow_ips`, `host`, `port`, `proxy_headers` |
| `[collections.<name>]` | Admin & MCP | `history_ttl`, `run_hooks` |
| `[admin]` | Admin | `analysis_max_rows`, `approval_days`, `approval_default_role`, `approval_rejected_days`, `assistant`, `assistant_auto_limit`, `assistant_chat_ttl`, `max_waiting`, `mcp_url`, `notebook`, `notebook_folder`, `notebook_gateway`, `notebook_gateway_token_env`, `notebook_image`, `notebook_runner`, `notebook_runner_token_env`, `notebook_runners`, `notebook_timeout`, `notebook_uri_env`, `output_retention_days`, `secret_env`, `session_absolute_timeout`, `session_idle_timeout`, `store_sensitive_outputs`, `title` |
| `[admin.notebook_limits]` | Admin | `max_cell_output`, `max_cell_text`, `max_cell_value`, `max_cells`, `max_code`, `max_column_name`, `max_columns`, `max_error_message`, `max_error_name`, `max_failed_message`, `max_file_compressed`, `max_import_title`, `max_notebook_title`, `max_notebooks`, `max_reason`, `max_rows`, `max_source_name`, `max_stream`, `max_stream_slack`, `max_text`, `max_upload`, `notebook_import_parallel` |
| `[tls]` | Admin & MCP | `allow_hosts`, `cert`, `insecure_cookies`, `key` |
| `[mcp]` | MCP | `transport` |
| `[mcp.local]` | MCP | `collections`, `exclude_names`, `exclude_prefixes`, `mode`, `rights`, `select_names`, `select_prefixes` |

## Covered wire formats

Beanie currently locks the wire format for five areas:

| Area | Format | Details |
|---|---|---|
| `queue` | Enum values | Queue states, task priorities (`Priority`: `LOW=1`, `MEDIUM=2`, `HIGH=3`), and dependency types |
| `stored` | Document keys | Stored service keys of a document (`_revision_id`, `_deleted_at`, `_class_id`, etc.) |
| `env` | Env var names | Environment variables that Beanie reads |
| `auth` | Cookie & hash prefixes | Default cookie names (`beanie_session`, `beanie_csrf`, `beanie_oauth`) and stored password hash prefix (`beanie_scrypt`) |
| `cache` | Cache entry & version keys | Entry keys and version key names for network cache backends. Key layout: `{namespace:scope}:key` for Redis/Valkey (braces are cluster hash tags) and `namespace:hash-of-scope:key` for Memcached; scope version is stored under the key with the `version` part. |

The notebook protocol, MCP server tools and addresses, and admin panel routes and codes are experimental and not yet locked to a stable wire format.
