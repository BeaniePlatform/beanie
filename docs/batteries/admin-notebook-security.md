# Admin panel: the notebook with direct database access

The notebook is cells of Python on a page of the [admin panel](admin.md), written with the real Beanie. In **local mode** (`RunMode.LOCAL`) it connects directly to the panel's `--connection-string` without requiring a separate read-only login; in **container mode** (server and embedded modes) each role connects through a dedicated read-only MongoDB login generated with `beanie notebook login-plan`. This page says exactly what that gives a person, what protects the database, and what does not. Read it before you give the right to anybody. The [notebook](admin-notebook.md) page says how to use it, and [set up the container notebook](admin-notebook-container.md) says how to run it.

| Kind | Where it runs | Database connection | Default |
|---|---|---|---|
| `off` | Nowhere. | None. The notebook page is hidden. | Server and embedded modes |
| `local` | Child process on this machine (no isolation). | Connects directly to `--connection-string` (optional read-only `notebook_uri`). Refused in server/embedded modes. | Local run mode |
| `container` | Isolated container with no network and a relay socket. | Per-role read-only MongoDB login (`beanie notebook login-plan`). | Enabled by operator with runner |

```toml title="beanie.toml"
[admin]
notebook = "container"                 # "off", "local", or "container"
notebook_uri_env = "BEANIE_NOTEBOOK_URI"  # read-only login in env (never in file)
```

## What this right gives

The right is called **Notebook with direct database access** (`$tools:notebook-direct`). It is a right of its own: no other right gives it, and it gives nothing but the notebook.

> A person with this right can open a notebook that connects to the database with the named MongoDB login of this role. The role's collection limits apply through the MongoDB login made from it. Inside the collections that login can read, a cell can read all rows and fields, including sensitive fields, other people's rows and rows that are marked as deleted, without the limits of the panel. Reads are not logged one by one: only the start, the stop and every run (a hash of the code) are.
>
> The only boundary is the rights of the MongoDB login. The local kind runs on this machine with no isolation (the code can reach whatever the machine can reach); only the container kind is isolated. Hiding of sensitive fields in Beanie only prevents accidents (a value printed, logged or saved by chance); it does not stop anyone who reads the data on purpose. Give this right only to people who may read every row and field of the collections that login reaches.

The same text is under the tick on the roles page, so it is the same words everywhere. In the container kind a fence limits a cell to the collections the role may read ([the rights fence](#the-rights-fence-of-the-container-kind)), but it is a fence and not a border, so what the right gives is still what the login can read. In order:

1. **What it is.** A notebook with the real Beanie that connects with the named MongoDB login of the role. The right is separate from every other right.
2. **What it reads.** Every collection the login can read. Sensitive fields. The rows of other people. Rows marked as deleted (to a login they are ordinary rows, and the direct notebook does not filter them).
3. **What it ignores.** The role's collection limits apply through the MongoDB login made from it, not through the panel. Inside the collections that login can read, the direct notebook ignores the limits of the panel: page size, time, scan, response size, `max_affected`, the pipeline checks and the soft-delete filter.
4. **What is logged and what is not.** The start, the stop and every run are in the edit log before they happen, with a hash of the code (never the code). The reads are NOT logged. Only the audit of MongoDB itself (Enterprise or Atlas) can tell what a cell read.
5. **The boundary.** The rights of the MongoDB login. The server refuses a login that can write, change indexes or users, has rights on the `admin`, `local` or `config` database, has a right on a system collection (the three old read-only ones that the built-in `read` role carries are the only ones allowed: `system.js`, `system.indexes`, `system.namespaces`), has a right that is not on one named user database, or that has no authentication or does not list its privileges. It checks this at start and at every open of a notebook. The login should also be limited to what the people with this right may see: the operator can make a login for each level.
6. **Local and container.** The local kind runs on the machine of the panel with no isolation: code in a cell can reach whatever that machine can reach, a file with the connection string, the network, another database. Only the container kind has no network but the database and no credential but the login. Use the container kind when other people write cells, under gVisor or rootless Podman on a shared server ([why](admin-notebook-container.md#advice-for-a-shared-server)).
7. **What the core does and does not do.** Beanie masks sensitive fields in `repr`, `str`, `print`, logs, error texts and every dump, and `.reveal()` on the field value (`doc.email.reveal()`) shows them. This protects a cell from ACCIDENTS (a value printed, saved in the exported notebook, logged or pasted). It is not a boundary: a cell can read raw data with pymongo or a raw pipeline, and `reveal()` is a display switch, not a permission.
8. **Against a database without models (db mode).** The cell has no classes unless the developer gives them, the name patterns and the `sensitive` keys do not apply, and everything the login reads is shown.
9. **Who should get it.** Only people who may read every row and field of the collections that login reaches.
10. **What it does not change.** Panel pages, MCP, and the assistant keep every rule of the role. Removing the right blocks new notebooks immediately and stops running cells:
    - **Server mode**: The panel re-checks each user's right every 2 seconds, stopping a running container within a few seconds (up to ~10 seconds including a 5-second RPC and container stop).
    - **Embedded mode**: The panel sees updated host rights on the user's next request (a running cell's page polls continuously).
    - **Lost link**: If the panel or its link to the runner drops, the runner ends the session after 30 seconds (checked every 10 seconds, so up to 40 seconds).
    - **In-flight DB queries**: Closing the connection stops the cell, but a query already executing on MongoDB may continue until its server limit or completion. The login string sets a client `timeoutMS` (60 seconds by default, or the operator's value), which is a driver limit that a cell can override.
11. **How to give it.** A tick on the role, set by an administrator on the Roles page (only an administrator changes roles) who holds the right. Every grant, and every removal, is in the edit log. It is in no preset but `analyst`, a role holds it only when it lists it by name, a token never carries it, and the built-in administrator holds it like every other right. Any administrator can take the right away; only a holder can give it, and never to themselves.

### The first holder

In the panel only a holder can give the right, so the first one is made by the operator on the command line, where the text above is printed and the grant is written to the edit log:

```shell
beanie admin --connection-string "$MONGODB_URI" role create analysts --mode full --right '$tools:notebook-direct' --notebook-login analysts
```

Saving the same role again without `--right $tools:notebook-direct` takes the right away (and writes a `revoke` entry). When the operator turns the kind on, the start log names the roles and the people who hold the right now.

## The two kinds

You choose where a cell runs with `notebook` in `[admin]`:

```toml
[admin]
notebook = "container"   # "off", "local" or "container"
notebook_uri_env = "BEANIE_NOTEBOOK_URI"   # the login (a variable, never in the file)
```

| Kind | Where it runs | Who may use it | Default |
|---|---|---|---|
| `off` | Nowhere. | Nobody. The page is not shown, and the tick says that this server has no direct notebook. | Server and embedded modes |
| `local` | A child process of the panel, on this machine, as the user of the panel. | The one owner of a panel started on this machine (the local run mode). In the server and embedded modes it is a start error: use `container`. | Local run mode |
| `container` | A container with no network and no files of the host. | People who hold the right. | You turn it on and start the runner |

### local

The page says it plainly: code in a cell runs as the user of the panel, with no isolation. It can read your files, start programs and connect to the network. In local mode (`RunMode.LOCAL`), notebooks run directly against the local MongoDB connection of the panel (`--connection-string`) without requiring a separate read-only login. You may optionally give it a dedicated read-only login of its own in `notebook_uri`; when `notebook_uri` is explicitly set it is checked at every start of the process of a notebook, and what a cell shows is cleaned of the login (best effort, see below). If the panel has no connection string and no `notebook_uri`, the notebook stays off and the page says why.

In the local kind the application classes are the real ones: the child process imports your models, so your hooks are live. Because local mode uses `--connection-string` by default (unless you configure a separate read-only `notebook_uri`), a write from a cell both runs those hooks and can modify the database (and even with a read-only `notebook_uri`, a `before_event` hook runs before MongoDB refuses the write). Do not point a local notebook at an application whose hooks do things outside the database that you do not want a notebook to trigger.

### container

Each notebook gets its own container. The container has:

- no network at all. Its only way out is one socket file, the **relay**, which copies bytes to the one database target the operator named. The container sends no address, so it cannot ask for another database;
- no files of the host, no password of its own: the login reaches the cell in a message after the start, not in the environment;
- no rights: not root (user 10001), all capabilities dropped, `no-new-privileges`, a read-only file system with a small work disk in memory (`noexec`);
- a strict seccomp profile (the default of Docker without the netlink and CAN sockets and without 32 bit calls; [what it closes](admin-notebook-container.md#the-strict-seccomp-profile)) and the default AppArmor profile of the engine;
- limits on memory, CPU, processes, time and the size of the logs, and no mounts, no `docker.sock`.

Relay logging and connection limits:

- **Audit stream**: Logs session socket open/close plus one summary line per second per session (closed, refused, and failed connections, and byte counts; usernames are escaped so they cannot forge log lines).
- **Per-session caps**: At most 16 concurrent connections, 20 new connections per second, and 10 minutes of idle silence before a connection is closed (after which the driver reconnects and retries the read once). Each session is guaranteed a share of at least 4 connections (3 idle driver connections plus 1 per concurrent query).
- **Operator sizing rule**: Total relay connections must be at least `4 × sessions`. The runner sizes the pool from `--total` containers, defaulting to `max(128, 8 × sessions)`.

## The login

Create a user that can only read, on one named database, and give its connection string to the runner (container kind) or to the panel (local kind) in an environment variable or, better, in a file. The variable is `BEANIE_NOTEBOOK_URI`; the file is `--login-file` of the runner (mode 600, read once). A variable is visible in `/proc/<pid>/environ`, `systemctl show` and `docker inspect`; a file is not.

```javascript
// in mongosh, as an administrator
use admin
db.createUser({
  user: "beanie_notebook",
  pwd: passwordPrompt(),
  roles: [{ role: "read", db: "shop" }],
})
```

The check asks the server what the login may do (`connectionStatus` with privileges) and accepts only the actions of the built-in `read` role on a named user database. It refuses, with the reason: a login that is not authenticated; a reply that does not list the privileges (not a yes); any right on `admin`, `local` or `config`; a right on every database, on the cluster or on every resource; a system collection other than the three; a write action, an index or user action, or any action the `read` role does not have. The runner does this at its start and at every open of a notebook; the panel only learns "ok" or the reason, never the string.

### Supported topologies

The relay passes the bytes of the driver to one target. Supported topologies:

- a standalone server;
- a replica set, with `directConnection=true` and `readPreference=secondaryPreferred` in the string (the driver talks to the one member the relay reached);
- a server with TLS: the relay itself opens TLS, checks the certificate and sends the host name, so the container speaks plain bytes over the socket.

A `mongodb+srv` name (Atlas) and a deployment where the driver must discover members do not work with a raw socket by default. If your deployment cannot work that way, the answer is a private network with a proxy, never a relaxed `network none`.

### Advice for the operator

The limits of the container (memory, CPU, processes, time) do not limit the database. A person with the right can load it.

- Point the login at a **secondary** or an analytics node (`readPreference`), not at the primary.
- Cap the connections in the relay (see above) and give the server a default time limit for queries: `defaultMaxTimeMS` on MongoDB 8. The runner puts `timeoutMS` (60 seconds, or the value in your string) in the string it hands out; it is a limit of the client, a cell can override it, and a query that is already running on the server after the connection is closed may run on until the limit of the server.
- Turn `javascriptEnabled` off on the server (no `$where`, no `$function`).
- Make one login for each level of people if they must see different data: the login is the only boundary.
- To change the login, change it in the database and restart the runner. A restart ends every running session.
- The runner makes its own process undumpable and without core files (Linux), because its memory holds the login. The folder of the relay sockets is mode 0700 and owned by the runner, each socket is made private from its first moment, and the key that hides the person in the labels of a container is made with HMAC from a fixed label, not the token itself.

## What the cell can read of the login

Said plainly: **the login is readable by the cell.** The pymongo client of the cell keeps it, so a cell can read the connection string. This is accepted because the container reaches only the database and the login can only read. The database sees one login for everybody who holds the right, so it cannot tell people apart. The runner puts `appName=beanie-notebook:<session id>` in the string it hands out, and the relay log and the edit log keep the map from session to person, so an operator with the MongoDB log can find who owned a connection, but a cell can change `appName`, so it is a hint and not evidence.

The runner and kernel make a best-effort wipe of the login from cell outputs, error texts, log lines, and stored/exported `.ipynb` files (before output truncation and across stream chunks). This guards against accidental leaks, **not** against a user trying to extract the login:

- **What is wiped**: Full connection strings and the password — plain, percent-encoded, plus-encoded, and lowercase — inside keys, lists, sets, and bytes up to depth 50. Usernames alone are not wiped because they are ordinary words.
- **Direct writes & subprocesses**: Output written straight to a file descriptor or by a subprocess is wiped by the supervisor across stream chunks before truncation; a split connection string may show the username and host prefix, never the password.
- **What is not covered**: Intentional re-encoding (base64, hex, reversed, uppercase, spaced out) or secrets split across two different streams. Passwords of 4+ characters are also wiped as standalone words (so short/common words may be redacted in normal output); passwords under 4 characters are wiped only inside connection strings.

A cell can also forge its own `cell.done` message, which skips the time limit of the cell. The limits of the container (memory, CPU, processes, age of the session) hold anyway.

## The rights fence of the container kind

In the container kind the panel reads the roles of the person when the notebook starts (several roles are merged: the union of their collections, minus every exclusion) and sends its rights to the notebook (which collections the role may read, which may be aggregated, and which hold sensitive data by your models; a collection that no model describes counts as sensitive). Inside the container Beanie puts a **fence** around what a cell reads:

- Notebook cells do not expose a raw `db` handle in globals; cells read through registered Beanie `Document` models (`Model.find(...)`, `Model.find(...).raw()`, `Model.aggregate(...)`, `Model.beanie_model.database()`).
- The models of your own image are set up for the allowed collections only, and `find`, `.raw()`, `aggregate` and `Frame` of a model read through the guard; refusals name the collection and list the allowed ones, for example `collection payments is not allowed for your role (the role holds no read right on it); allowed: logs, shop`. A pipeline that joins another collection (`$lookup`, `$unionWith`, `$graphLookup`, `$facet` at any depth) needs the right to read it, and a pipeline needs the aggregate right on its own collection (as in the panel).
- The notebook is read only: an insert, an update, a delete, a command, `$out` and `$merge` are refused.
- Each result of a cell carries the list of the collections the cell read (`reads`) to the panel.
- The role is read at the start of the notebook. A role that changes takes effect at the next start of the notebook, not in a running one.
- If the rights cannot be read, the notebook does not start (it never runs unfenced). An image older than the panel is refused with words that say to rebuild the image; an image without Beanie starts with no models and a warning that says to use an image that has it. An embedded panel cannot start a container notebook yet, because the host decides the rights of its people per request.

**This is a fence, not a border.** It stops the mistake and the curious look of a person who uses the notebook as meant. It does not stop a cell that goes around it: the raw `client` stays in the cell, `Model.get_pymongo_database()` and the `collection` of a `find` cursor return the real objects, and a cell can make its own `AsyncMongoClient` with the login it can read (see above). The only border is the MongoDB login. For people you do not trust, give the notebook a login that can read only what they may read (one login for each level of people).

Where the fence hides nothing: it works on collections. Inside an allowed collection a cell reads every field of every row, sensitive ones too, because analytics (`agg`, `Frame`) do not hide fields. See [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not).

## What is not protected

- **A bug in the Linux kernel or in the container engine.** A container is not a virtual machine. For more safety turn on gVisor (`runtime = "runsc"` in the runner config, Linux only). It costs speed.
- **Data the login may read.** If the login can read it, the person can see it in the output, copy it, or take a screenshot. The journal records who ran which cell, not what they did with the output.
- **Hooks of your application in the local kind and in an own image** (see above).
- **The local kind.** No isolation at all, and no fence.
- **A cell that goes around the fence** (the raw `client`, a client of its own, `get_pymongo_database()`): see [the rights fence](#the-rights-fence-of-the-container-kind).
- **A running query on the database server** after the connection is closed (see item 10).
- **The events of the runner when the panel is dead.** The runner keeps up to 1000 events (stops of containers) for the edit log in memory and tells the panel one by one; if the panel is gone, stops of that time are not in the edit log.

## Notebooks are private

A notebook belongs to the person who made it. No route writes to the notebook of another person. The one route that imports a file (`POST /notebook/import`) reads a file you send and makes a new notebook of your own from it; it never changes an existing notebook, yours or another person's. The id of a notebook is a random token.

## Limits and timeouts

These are the defaults. The operator of the runner sets a cap for each; the panel may ask for less, never for more.

| What | Default | Runner option (config key) |
|---|---|---|
| One cell | 600 seconds, then the cell is ended | `--cell-seconds`; the panel setting `notebook_timeout` asks for less |
| Idle notebook | 30 minutes, then the container is stopped | `--idle-seconds` |
| Age of a session | 8 hours | `--age-seconds` |
| Lease | 30 seconds: the panel must vouch for the person this often, or the session ends | fixed |
| Memory | 1024 MB (swap is the same, so no swap) | `--memory-mb` |
| CPU | 1 | `--cpus` |
| Work disk | 256 MB | `--work-mb` |
| Processes | 128 | `--pids` |
| Running notebooks | 5 per person (in one container), 20 people in total | `--per-person`, `--total` |

When a container stops (idle, sign out, age, revoked right, graceful panel shutdown, lease expiry) the variables are gone. The cells stay on the page; run them again. Export a notebook if you want to keep it.

## What the journal records

- `notebook.start` and `notebook.stop`. The stop has a reason: `stop`, `idle`, `age`, `timeout`, `died`, `protocol`, `signout`, `restart`, `runner`, `revoked` or `lease`.
- `notebook.run` for every cell: a hash of the code and the number of characters, not the code (it may hold secrets). The entry is written before the code starts. If it cannot be written, the cell does not run.
- `grant` and `revoke` of the right: who, when, to which role or person.

The values of fields are written nowhere.

## Next

- [Set up the container mode](admin-notebook-container.md): the runner, the relay, the image, the login.
