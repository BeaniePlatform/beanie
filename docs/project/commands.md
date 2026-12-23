# The `beanie` command

Installing Beanie gives you one command, `beanie`. This page lists everything it can do, what each part is for, which page describes it, and what the exit code means.

This is not the page about writing your own command with Click or Typer: for that see [Click and Typer commands](../batteries/cli.md).

```shell
beanie --help             # the list of parts
beanie migrations --help  # the commands of one part
```

`beanie --help` loads none of the parts, so it is fast and works without the optional extras. A part is loaded when you use it; a part whose extra is not installed stops with a message that names the extra, for example `pip install 'beanie[admin]'`.

## The folder of your project

Commands that load your models (`--models myapp.models`) must find your module. Run the command from the root of the project, set `PYTHONPATH`, or give the folder to `beanie` itself, before the command:

```shell
beanie --root ./shop-project admin --models shop.models
```

`--root` is an option of the `beanie` command line only. See [Your project must be importable](../batteries/admin.md#your-project-must-be-importable).

## All commands

Commands are grouped the same way `beanie --help` displays them.

### Migrations

| Command | What it does | Page |
|---|---|---|
| `beanie migrations run` | Runs migrations forward or backward | [Migrations](../odm/migrations.md) |
| `beanie migrations new` | Writes a new migration file | [Migrations](../odm/migrations.md) |

### Database

| Command | What it does | Page |
|---|---|---|
| `beanie inspect` | Reads a live database and prints its structure as a JSON schema | [inspect, generate and diff](../odm/inspect-generate-diff.md) |
| `beanie generate models` | Writes model classes (and `DOCUMENT_MODELS`) from a database or from a saved schema | [inspect, generate and diff](../odm/inspect-generate-diff.md) |
| `beanie generate app` | Writes a runnable application folder (`models.py`, `admin.py`, `app.py`) from a database or saved schema | [inspect, generate and diff](../odm/inspect-generate-diff.md) |
| `beanie diff` | Compares your models with what the data looks like | [inspect, generate and diff](../odm/inspect-generate-diff.md) |
| `beanie sensitive` | Lists the fields marked `Sensitive[T]` in your models | [Sensitive fields](../odm/sensitive.md#the-report-of-the-sensitive-fields) |

### Servers

| Command | What it does | Page |
|---|---|---|
| `beanie admin` | Starts the admin panel | [Admin panel](../batteries/admin.md) |
| `beanie admin user`, `role`, `token`, `history retain` | Manages users, roles, tokens, and journal retention for the panel | [Admin panel: server mode](../batteries/admin-server.md#users-and-tokens) |
| `beanie mcp` | Serves a database to MCP clients | [MCP server](../batteries/mcp.md) |
| `beanie mcp user`, `role`, `token`, `history retain` | Manages users, roles, tokens, and journal retention for the MCP server | [Server Mode, Roles & Config](../batteries/mcp-server.md#roles-users-and-tokens) |
| `beanie embedding-worker` | Keeps the vectors of one model up to date | [Vector search](../odm/vector-search.md) |
| `beanie notebook-runner` | Runs the notebooks of the panel in containers | [Set up the container notebook](../batteries/admin-notebook-container.md) |
| `beanie notebook image describe` | Prints the description of your models, for the build of your own notebook image | [Your own notebook image](../batteries/admin-notebook-image.md#check-the-build-before-you-ship-it) |
| `beanie notebook image check` | Starts the image with no network and compares its models with yours | [Your own notebook image](../batteries/admin-notebook-image.md#check-the-build-before-you-ship-it) |
| `beanie notebook login-plan` | Prints the MongoDB commands that make a login which reads only some collections | [Set up the container notebook](../batteries/admin-notebook-container.md#a-login-that-reads-only-some-collections-beanie-notebook-login-plan) |

### Auth

| Command | What it does | Page |
|---|---|---|
| `beanie auth keys new` | Makes a signing key for JWTs | [Auth](../batteries/auth.md) |

### Upgrade

| Command | What it does | Page |
|---|---|---|
| `beanie compat check` | Checks the stored keys of 2.x data | [Migrating from 2.x](migrating-from-2x.md#upgrading-the-stored-keys-beanie-compat) |
| `beanie compat upgrade` | Writes a migration file that renames them; you run it with `beanie migrations run` | [Migrating from 2.x](migrating-from-2x.md#upgrading-the-stored-keys-beanie-compat) |

The old names `beanie migrate` and `beanie new-migration` still work. They are hidden from `beanie --help`, print a warning on standard error that says what to type instead, and run the same code. See [Deprecated in 3.0](deprecated.md).

## The connection options

The commands that open a database take the same four options: `--connection-string`, `--connection-string-env NAME`, `--connection-string-file PATH` and `--database`, plus `--connect-timeout-ms` for how long to wait for the server (every one of them except `beanie migrations run`). If no connection string is given, `BEANIE_URI` and its aliases are read; if no database is given, `BEANIE_DB` and its aliases, then the database in the connection string. Prefer the `-env` and `-file` forms: `--connection-string` shows the password in the process list. The file of `--connection-string-file` must be readable by you only (`chmod 600 PATH`), like the token files of the notebook runner: a file that others can read is refused.

For `beanie admin` and `beanie mcp` the connection options come **before** the subcommand: `beanie admin --connection-string-env MONGODB_URI user list`.

## Configuration file (`beanie.toml`)

`beanie admin`, `beanie mcp`, and `beanie notebook-runner` accept `--config PATH` (or the `BEANIE_CONFIG` environment variable) to load settings from a TOML file. `beanie admin` and `beanie mcp` can share a single `beanie.toml` file with sections `[policy]`, `[server]`, `[admin]`, `[admin.notebook_limits]`, `[tls]`, `[mcp]`, and `[mcp.local]`. Explicit command-line flags override values from the file. See [Formats and compatibility](formats.md#shared-configuration-file-beanietoml).

## Exit codes

| Code | Means |
|---|---|
| 0 | The command did what you asked. |
| 1 | The command stopped with a refusal. It printed one line that starts with `Error:` on standard error (and often a hint). Nothing was written unless the message says it was. Examples: no connection string, a module that cannot be imported, a user that does not exist, a migration folder that does not exist (`migrations run` and `migrations new` alike), a file that exists and `--force` was not given. |
| 2 | The command line itself is wrong: an unknown command or option, a missing required option, a value out of range, a value Click rejects (for example `--alg HS256`). The message is Click's usage message. |

Two commands also use code 1 to report what they found, so a script can stop on it:

- `beanie compat check` returns 1 when a collection waits for the upgrade or has a conflict, and 0 when the data is compatible.

- `beanie diff` returns 1 when a finding is at least as serious as `--fail-on` (default `error`); `--fail-on never` always returns 0 once the report is printed.

The same two steps are in Python, in the module `beanie.compat`: `await scan(database, models)` reads and returns a `CompatReport` (per collection and key: the rows under the old name, under the new name and under both), and `await rename(database, models, dry_run=False)` moves the keys; it writes nothing while `dry_run` is true (the default).

The servers (`beanie mcp`, `beanie admin`, `beanie embedding-worker`, `beanie notebook-runner`) run until you stop them. A start that is refused (a missing option, `--run server` without `--transport http`) returns 1.

`beanie notebook image` has its own codes, because it compares two things: `check` returns 0 when the models of the image are the models of the admin, 1 when they differ, 2 when the import of the models in the image was seen to reach the network or the `--expect` file is not a description, and 3 when the check could not run (the image did not start or its answer cannot be read). `describe` returns 2 when your models cannot be imported and 1 when they cannot be described. These commands print their reason without the `Error:` prefix; only a wrong option value (for example an `--expect` file that does not exist) is rejected by Click with its usage message and code 2.

A script should treat every non-zero code as a failure and read standard error for the reason. The text of the messages is meant for people and may be reworded; the codes above are the part to rely on.
