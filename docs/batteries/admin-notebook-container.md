# Admin panel: set up the container notebook

This page is for the person who runs the panel (an administrator or DevOps), so that the people who hold the right to the [notebook with direct database access](admin-notebook-security.md) can use it in the `container` kind. Others do not need it. Read [what the right gives](admin-notebook-security.md#what-this-right-gives) first.

You need four things: a container engine that runs without root (rootless Podman or rootless Docker), a login for the notebook that can only read, the runner (a small service that owns the engine and the relay), and a few settings in the panel.

## How the parts fit

```mermaid
flowchart LR
    B["Analyst browser"] --> P["Admin panel"]
    P -->|"runner token + lease"| R["Notebook runner"]
    R -->|"gateway token (stop events)"| P
    R --> E["Container engine"]
    E --> K["Kernel container (no network)"]
    K -->|"Unix socket"| RL["Relay (in runner)"]
    RL -->|"read-only login"| DB[("MongoDB")]
```

- The **panel** never touches the engine. It talks to the runner with a token, looks every 2 seconds whether each person still holds the right, and tells the runner so (the lease).
- The **runner** is a small service that runs as a normal user (not root). Only it can start and stop containers, and it holds the notebook login. It tells the panel when a container stopped, for the edit log, with a second token.
- The **relay** is part of the runner. For each session it makes one socket file and copies bytes from it to the one database target of the operator. Nothing else leaves the container.
- The **kernel container** runs the cell. It has no network. The cell reads the database with the real Beanie and pymongo, over that one socket.

Why a separate runner: the socket of the engine (`docker.sock`) is root on the host for whoever can use it. If the web panel held it, a bug in the panel would be a root login. With the runner, the panel holds only a token that lets it ask for a notebook.

Example: the panel is hacked. The attacker can ask the runner to start a notebook, within the limits, and nothing more. The attacker cannot start a container with the host disk mounted, because the runner has no such option, and cannot read the login, because only the runner has it.

## Install

The runner and the client library come with an extra:

```shell
pip install 'beanie[notebook]'
```

This adds the Docker SDK for Python (it talks to Docker and to Podman) and the web libraries the runner serves with (`httpx2`, `starlette` and `uvicorn`); the notebook kernel itself is part of `beanie`.

## Pick an engine

| Setup | Use it for |
|---|---|
| Rootless Podman | Servers. Recommended: no daemon, no root. |
| Rootless Docker | Servers where Docker is already the standard. |
| Docker Desktop or Podman Desktop | A developer machine. |

Podman speaks the same API as Docker, so the same runner works with both. Warning: the tests of the runner ran against Docker. Podman is used through the same API, but it has not been run in continuous integration yet.

The runner does not check that the engine is rootless. Make it rootless yourself, with the steps below. A root engine means that a bug in the engine is a root bug on the host.

=== "Rootless Podman (recommended)"

    1. Create a user for the runner. It needs no password and no sudo.

       ```shell
       sudo useradd --create-home --shell /usr/sbin/nologin beanie-runner
       sudo loginctl enable-linger beanie-runner
       ```

       `enable-linger` keeps the user services running after logout and after a reboot.

    2. Check that rootless Podman works for this user.

       ```shell
       sudo -u beanie-runner -H podman info --format '{{.Host.Security.Rootless}}'
       ```

       It must print `true`. If it does not, install `podman` and `slirp4netns` or `passt`, and check that `/etc/subuid` and `/etc/subgid` have a line for `beanie-runner`.

    3. Start the Podman API socket for this user. It is the same API as Docker.

       ```shell
       podman system service --time=0 unix:///run/user/1000/podman/podman.sock
       ```

       Use the real id of the user instead of `1000` (`id -u beanie-runner`). In practice you let systemd do it: as that user, `systemctl --user enable --now podman.socket`.

    4. Give the socket to the runner: `--engine-socket unix:///run/user/1000/podman/podman.sock`.

    Example check, as the runner user: `curl --unix-socket /run/user/1000/podman/podman.sock http://d/_ping` prints `OK`.

=== "Rootless Docker"

    1. Install the rootless extras and set it up for the runner user (not root):

       ```shell
       sudo -u beanie-runner -H dockerd-rootless-setuptool.sh install
       sudo loginctl enable-linger beanie-runner
       ```

    2. Start the daemon as that user: `systemctl --user enable --now docker`.
    3. The socket is `unix:///run/user/1000/docker.sock` (again, the real user id). Give it to the runner with `--engine-socket`, or set `DOCKER_HOST` to it.
    4. Check: `docker info --format '{{.SecurityOptions}}'` must list `rootless`.

    Do not add the runner user to the `docker` group of a root Docker. That group is root.

=== "Docker / Podman Desktop"

    On a laptop the `local` mode is usually enough, and it is the default there. If you want to try `container`, start the app and leave `--engine-socket` out: the runner uses the default of the Docker SDK (`DOCKER_HOST` or the default socket). The pipe between the runner and the container on Windows has been checked only with Docker Desktop, and the relay needs unix sockets, so the container kind with a login runs on Linux or macOS.

## The notebook login

Make a database user that can only read, on one named database (see [the login](admin-notebook-security.md#the-login)), and give its connection string to the runner. A file is better than a variable: it is not shown by `docker inspect`, `systemctl show` or `/proc`.

```shell
umask 077
printf '%s' 'mongodb://beanie_notebook:...@db.internal/shop?authSource=admin&directConnection=true&readPreference=secondaryPreferred' > ~/.config/beanie/notebook-login
```

The runner checks the login when it starts and at every open of a notebook, and refuses one that can write, reaches `admin`, `local` or `config`, reaches more than one named database, or does not say what it may do.

### A login that reads only some collections: `beanie notebook login-plan`

The ward of Beanie in a notebook is not a boundary: a cell can use its own driver. For people you do not trust, the boundary is the database. `login-plan` connects read-only to read one or more stored roles (`--role NAME`, repeatable) and the database's collection names, then prints the commands of MongoDB that make a login which reads only the collections those roles allow, and nothing else. It never writes to MongoDB. Write the output to a file and run the file in a terminal with `mongosh`, as a user who may create roles and users:

```shell
beanie notebook login-plan --connection-string-env BEANIE_URI --database shop \
    --role analysts --models myapp.models > plan.js
mongosh "mongodb://admin@db.internal/admin" --file plan.js
```

Each `--role NAME` must be a stored role that holds the direct notebook right (`Right.NOTEBOOK`) and names a `notebook_login`. When several `--role` flags are given, their collections are merged (union of allowed collections minus exclusions from any role, excluding protected service collections and `system.*`), and all passed roles must share the same `notebook_login` (differing login names are refused with a hint). Pass `--models MODULE` (repeatable) when a role uses `non_sensitive` collections, so Beanie can identify which collections have no `Sensitive` field (any collection that no model describes counts as sensitive). The output creates a role and a user called `beanie_notebook_<notebook_login>` in that database: reading of the allowed collections, the list of collection names of the database (names only), and nothing else, so it passes the check of the runner. The password is not in the output: `mongosh` asks for it at the prompt, so run the file in a terminal, not from a pipe. `--format json` prints the same commands as data, with `<PASSWORD>` where the password goes, for a tool of your own.

The user is made in the database you name, so the connection string of the runner says `authSource=shop` (the same database), for example `mongodb://beanie_notebook_analysts:...@db.internal/shop?authSource=shop&directConnection=true`.

It is a snapshot. Run it again when your roles or models change, with `--replace`: the plan then drops the user and the role first (and goes on when they are not there), so a collection that has become sensitive or excluded is taken back. Without `--replace` a second run fails, because the user and the role exist.

Give a collection, not a view: a login that may read a view reads what the view shows from other collections. A `non_sensitive` role never names a view unless one of your models is mapped to it.

A role chooses its collections by `all`, `non_sensitive` or by names and prefixes (see [the roles of the panel](admin-server.md#roles)). `login-plan` resolves `all`, `non_sensitive`, `Name`, `Prefix`, and `exclude` directly against the database's collections using the same merge rule as the panel (see [several roles, one person](admin-server.md#several-roles-one-person)). Pass repeatable `--exclude-name NAME` and `--exclude-prefix PREFIX` options to exclude additional collections or prefixes (mirroring `beanie admin` / `AdminConfig`); exclusions always win over role selections.

A role that holds the direct notebook right must name its login: `beanie admin role create analysts --preset analyst --notebook-login analysts` (a name of lower case letters, digits and `_`; `beanie admin role list` shows it). The role's collection limits apply through the MongoDB login made from it. Only the name is stored, never the string of the login. A runner started with `--named-login NAME=VARIABLE` or `--named-login-file NAME=FILE` (one for each login; see the options below, they are not the `--login-file NAME=PATH` of the first plan: `--login-file` keeps its plain path) gives the notebook of that role the login of that name. In the panel, `AdminConfig.notebook_logins` lists the names the runners hold (name to `True` when the login reaches sensitive data); with it the role form has a select with those names and saving a role with an empty or unknown name is refused in words. Without it the form has no select and saving keeps the name the role has.

## The image

The container runs the `beanie-notebook` image: Python, pandas, polars, numpy, matplotlib and `beanie` (with `beanie-core`), as user 10001, with no network tool, no compiler and no `pip`. Its files are in `images/notebook-kernel/` of the Beanie repository, and `python images/notebook-kernel/build.py --core-wheel dist/beanie_core-X-manylinux_2_28_x86_64.whl --tag beanie-notebook:local` builds it. The panel itself has its own image, `images/server/` (see [Docker images](docker-images.md)). There is no other notebook image in 3.0; a notebook that needs your own classes uses [your own image](admin-notebook-image.md) built from `beanie-notebook`.

Pull the image first, because `--check` does not pull:

```shell
podman pull registry.example.com/beanie-notebook@sha256:...
```

The image holds the analysis libraries, not your application classes. The image must hold no secret: no database address, no password, no key.

## The runner

Make two tokens. Each is a secret of at least 24 characters, and the two must be different. One is for the panel calling the runner, the other for the runner calling the panel (the gateway, see below). Keep each in a file that only its owner can read; the runner refuses a file that others can read.

```shell
mkdir -p ~/.config/beanie
python -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.config/beanie/runner.token
python -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.config/beanie/gateway.token
chmod 600 ~/.config/beanie/runner.token ~/.config/beanie/gateway.token
```

Start the runner:

```shell
beanie notebook-runner \
  --listen 127.0.0.1:8400 \  # (1)!
  --token-file ~/.config/beanie/runner.token \  # (2)!
  --panel-token-file ~/.config/beanie/gateway.token \  # (3)!
  --panel-url http://127.0.0.1:8401 \
  --engine-socket unix:///run/user/1000/podman/podman.sock \
  --login-file ~/.config/beanie/notebook-login \  # (4)!
  --relay-directory ~/.local/run/beanie/relay \
  --image default=registry.example.com/beanie-notebook@sha256:...  # (5)!
```

1. Local bind address (or use `--socket` for a Unix domain socket).
2. Shared secret the panel sends when calling the runner.
3. Separate shared secret the runner sends back to the panel gateway.
4. Read-only MongoDB URI file (mode 0600, CLI-only option).
5. Digest-pinned kernel image; tags are refused unless `--allow-tag` is set.

Each option:

- `--listen host:port`: where the runner listens (an IPv6 address in brackets: `[::1]:8400`; a value without a port is refused with a message). It must be an address on this machine. Or use `--socket /run/user/1000/beanie-runner.sock` for a unix socket, which is better when the panel and the runner share a machine (the folder of the socket must be private, see below).
- `--token-file`: the file with the token the panel uses to call the runner.
- `--panel-token-file`: the file with the token the runner uses to call the panel. It must differ from the first one.
- `--panel-url`: the address of the gateway of the panel (see below), where the runner tells the panel that a container stopped (for the edit log). Default `http://127.0.0.1:8401`, or `unix:/path/gateway.sock`.
- `--engine-socket`: the socket of the engine from above.
- `--login-file`: the file with the connection string of the notebook login (mode 600, read once). Or the variable named by `--login-env` (default `BEANIE_NOTEBOOK_URI`). Give one of the two, not both. A string that cannot be read is refused with a text that never shows the password; why the driver error is not attached is in [the cause of an error](../odm/errors.md#the-cause-of-an-error).
- `--named-login NAME=VARIABLE` and `--named-login-file NAME=FILE`: one more login, as many as you need, each with its own connection string (read once, like the first) and its own relay. A role that holds the direct notebook must name its login (`--notebook-login NAME` on `beanie admin role create`) and gets that one: its cells reach the database only as that user, so the role's collection limits apply through the MongoDB login made from it. The names are the ones of `login-plan` (lower case, digits, `_`). A runner that has named logins and no default one refuses a start without a name. A name the runner does not hold is refused in words that list the names it holds. Every start asks the server what the chosen login may do, and refuses one that can write. The panel lists the names in `AdminConfig.notebook_logins` (name to `True` when the login reaches collections with sensitive data).
- `--relay-directory`: a private folder (mode 0700) for the socket files of the sessions. Needed when there is a login.
- `--image name=reference`: an image. You can give several. A bare reference (no `name=`) is the image called `default`. The runner runs only images from this list. By default an image must be pinned by a digest (`name@sha256:...`), so the image cannot change under you. Example: `--image default=...` and `--image big=registry.example.com/big@sha256:...`.
- `--allow-tag`: accept an image given by a tag (`name:tag`). Use it only on a test machine.
- `--allow-remote`: allow a listen address or a panel address that is not on this machine. Both tokens then travel in clear text, unless TLS is in front. Without this flag the runner refuses such an address.
- `--runner-id`: names the containers of this runner. The default is made from the token, so two runners with their own tokens never touch each other's containers. When rotating the runner token, set `--runner-id` explicitly so the runner continues cleaning up containers from the previous run.
- `--runtime runsc`: use gVisor as the container runtime, Linux only. It adds a layer between the cell and the kernel of the host, and it is slower. It must be installed and known to the engine.

Limits (each is a cap that the panel cannot raise; the panel may ask for less):

| Option | Default |
|---|---|
| `--memory-mb` | 1024 |
| `--cpus` | 1 |
| `--work-mb` | 256 |
| `--pids` | 128 |
| `--cell-seconds` | 600 |
| `--idle-seconds` | 1800 |
| `--age-seconds` | 28800 |
| `--per-person` | 5 |
| `--total` | 20 |

Example: the panel asks for 8 GB of memory. The runner gives 1 GB, its own cap.

The relay is made for as many sessions as `--total`. Each session keeps a share of at least 4 connections of the relay (a driver holds three that sit idle and one for each running query), so the relay total is at least 4 times `--total`; by default it is the larger of 128 and 8 times `--total`. A session may open at most 20 new connections in a second and 16 at once, and a connection that moves no byte in either direction for 10 minutes is closed.

The runner makes its own process undumpable and without core files (Linux), because its memory holds the login. Several panel pods can share one runner: active container sessions are tracked in MongoDB and each container stays alive only while a panel pod renews its lease.

### A private folder for a unix socket

If the runner (or the gateway of the panel, below) listens on a unix socket, the folder that holds the socket must be private: mode 0700, owned by the user of the runner or the panel. Otherwise the runner or the panel does not start. The server that serves the socket makes the socket itself open to everybody, so the folder is the lock.

```shell
mkdir -m 700 ~/.local/run/beanie
```

Example: `--socket ~/.local/run/beanie/runner.sock`, or `$XDG_RUNTIME_DIR` (it is private already).

### A config file

Most runner options can live in a TOML file (option names with underscores). Database login and relay-directory flags (`--login-file`, `--login-env`, `--named-login`, `--named-login-file`, and `--relay-directory`) are CLI-only and must be passed on the command line rather than in the TOML file:

```toml title="notebook-runner.toml"
# ~/.config/beanie/notebook-runner.toml
listen = "127.0.0.1:8400"
token_file = "/home/beanie-runner/.config/beanie/runner.token"
panel_token_file = "/home/beanie-runner/.config/beanie/gateway.token"
panel_url = "http://127.0.0.1:8401"
engine_socket = "unix:///run/user/1000/podman/podman.sock"
image = ["default=registry.example.com/beanie-notebook@sha256:..."]
per_person = 2
total = 20
```

```shell
beanie notebook-runner \
  --config ~/.config/beanie/notebook-runner.toml \
  --login-file ~/.config/beanie/notebook-login \
  --relay-directory ~/.local/run/beanie/relay
```

A flag beats the file.

### Run it as a service

As a systemd user unit of `beanie-runner`:

```ini
# ~/.config/systemd/user/beanie-notebook-runner.service
[Unit]
Description=Beanie notebook runner

[Service]
ExecStart=beanie notebook-runner --config %h/.config/beanie/notebook-runner.toml
Restart=on-failure

[Install]
WantedBy=default.target
```

```shell
sudo -u beanie-runner -H systemctl --user enable --now beanie-notebook-runner
```

On a server you need `loginctl enable-linger beanie-runner` (done above), or the service stops when nobody is logged in.

## Your own executor

The runner starts and stops containers through an `Executor`. The default one talks to Docker or Podman. Another engine (a cluster, a sandbox of your own) is a subclass with five calls, and you give it to the runner as an argument. There is no plugin search: the runner uses what you pass.

```python
from beanie.platform.admin import (
    Channel,
    ContainerInfo,
    ContainerSpec,
    Executor,
    run_notebook_runner,
)


class MyExecutor(Executor):
    async def start(
        self, spec: ContainerSpec
    ) -> str: ...  # start, return a handle
    async def stop(
        self, handle: str
    ) -> None: ...  # stop and remove, quiet if gone
    async def status(
        self, handle: str
    ) -> ContainerInfo: ...  # state "gone" if unknown
    async def list_labeled(
        self, label: str, value: str
    ) -> list[ContainerInfo]: ...
    async def attach(
        self, handle: str
    ) -> Channel: ...  # lines in, lines out


run_notebook_runner(
    MyExecutor(),
    [
        "--token-file",
        "token",
        "--panel-token-file",
        "panel",
        "--image",
        "x",
    ],
)
```

`run_notebook_runner(None, args)` is `beanie notebook-runner args` with Docker. The runner builds the profile of the container (no network, no capabilities, read-only root, limits); an executor only carries it out, so it must keep every part of `ContainerSpec` or refuse to start. The promises of isolation are the executor's: the runner checks the spec, not the engine. `--check` does not look at an engine of your own.

## The settings in the panel

```toml title="beanie.toml"
[admin]
notebook = "container"
notebook_runner = "http://127.0.0.1:8400"        # or "unix:/run/user/1000/beanie-runner.sock"
notebook_gateway = "127.0.0.1:8401"              # the default; or "unix:/path/gateway.sock"
```

The secrets are not in the file. Put both tokens in the environment of the panel:

```shell
export BEANIE_NOTEBOOK_RUNNER_TOKEN="$(cat ~/.config/beanie/runner.token)"
export BEANIE_NOTEBOOK_GATEWAY_TOKEN="$(cat ~/.config/beanie/gateway.token)"
```

- `BEANIE_NOTEBOOK_RUNNER_TOKEN`: the panel calls the runner with it. It is the same as the runner's `--token-file`.
- `BEANIE_NOTEBOOK_GATEWAY_TOKEN`: the runner calls the panel with it. It is the same as the runner's `--panel-token-file`.

Other variable names are possible with `notebook_runner_token_env` and `notebook_gateway_token_env` in `[admin]`. When the panel is part of your site, give the tokens as the fields `notebook_runner_token` and `notebook_gateway_token` of `AdminConfig`, and the addresses as `notebook_runner` and `notebook_gateway`.

`notebook_timeout` (seconds per cell, default 600) works here too, and the runner caps it with `--cell-seconds`.

The container kind needs no `notebook_uri` in the panel: the login is the runner's. The panel refuses to start with `notebook = "container"` and no runner address or no token, or with two equal tokens, and says what is missing.

### Several runners

One runner is one host. For more, give the list in place of one address:

```toml
[admin]
notebook = "container"
notebook_runners = ["http://host-a:8400", "http://host-b:8400"]
```

Each person always goes to the same runner, chosen from their name, so the container of a person is found on one host. The order of the list does not matter. Taking a runner out of the list moves only the people of that runner; adding one takes people only for itself, and a container of a moved person stays on the old runner until its lease ends it (only a runner with a login has a lease; without one, stop it by hand). A runner that is down stops only its own people, and the sentence names the runner (`runner http://host-b:8400: ...`).

All runners use the shared `BEANIE_NOTEBOOK_RUNNER_TOKEN`. A site that builds `AdminConfig` can give one token for each address in `notebook_runner_tokens`, in the same order. Give `notebook_runner` or `notebook_runners`, not both. The panel refuses an address named twice and a count of tokens that is not the count of addresses. The page of the panel shows the state of the runner of the person who looks at it, not the load of every runner.

The right to open a notebook is a tick on a role (see [who can open it](admin-notebook.md#who-can-open-it)); a person without it has no notebook page.

### The gateway of the panel

In the container kind the runner calls the panel to tell it that a container stopped, so the stop is in the edit log. For this the panel starts a second listener inside its own process (not a second process). This is the gateway. The cells read the database over the relay, not through the panel, so no data passes here. It listens on `notebook_gateway`, by default `127.0.0.1:8401`, or on a unix socket (`unix:/path/gateway.sock`, in a private folder, see above).

- The address must be on this machine. The panel refuses to start with any other address.
- The one route the runner uses, `/_notebook/event`, exists only on the gateway. They are not on the public port of the panel.
- The runner points at it with `--panel-url` (the default is the default of the gateway).

Do not open the gateway to the network. Do not forward its port, do not put a reverse proxy in front of it, and do not change its address to `0.0.0.0`. Example of what goes wrong: you publish port 8401 so that a runner on another host can reach it. Now anyone who guesses the token can write forged stop events into the edit log. If the runner must be on another host, use `--allow-remote` on the runner, put TLS in front, and read the warning about clear-text tokens first.

### Tokens

- Both tokens are at least 24 characters, and they differ.
- A wrong token is counted and slowed down (up to 2 seconds, and at most 20 wrong ones wait at once). A right token always goes through at once, so a flood of wrong tokens does not lock the real runner out.
- To change a token, change it on both sides and restart both. Rotation without a restart is not there yet.

### Multiple panel pods and leases

Several panel pods can talk to the same runner without resetting each other's containers. Active container sessions are stored in the collection `<service_collection>_container_sessions` (`_beanie_admin_container_sessions` by default), one document for each session, so any pod can adopt a running notebook, cancel or stop it, and attribute stop events to the right owner. Orphan containers are stopped by the runner once no panel pod renews their lease.

## Check that it works

```shell
beanie notebook-runner --check --config ~/.config/beanie/notebook-runner.toml
```

`--check` starts no container. It reads the token files first (it refuses a file that others can read, or a token shorter than 24 characters), then checks that the engine answers and that each image is on this machine. If everything is fine it prints `ok: the engine answers and the images are there`. If something is wrong it prints one `problem:` line for each, in plain words, for example:

```
problem: the image 'default' (registry.example.com/beanie-notebook@sha256:...) is not on this machine: pull it first (`podman pull ...`)
```

Then open the panel, make a notebook and run a cell. Example, a cell that must fail: `import socket; socket.create_connection(("1.1.1.1", 53), timeout=3)`. The container has no network, so the cell must end with an error.

## What the container is allowed to do

The runner builds the arguments itself, and you cannot loosen them from the panel. While the runner is running, the runner stops the container when:

- the person signs out of the panel;
- the person loses the right while a cell runs (the database socket of the session is closed first, then the container is ended);
- the panel does not vouch for the person for 30 seconds (the lease);
- the panel shuts down gracefully, or no panel pod renews the container's 30-second lease.

Lease enforcement runs in the runner, not inside the container: if the runner is down, containers are cleaned up as orphans when the runner restarts.

The start of a container is written to the journal BEFORE it starts. If the journal cannot be written, the container does not start.

The arguments:

- no network, no mounts of host paths, no devices, not privileged, no `docker.sock`;
- a user that is not root (10001), all capabilities dropped, `no-new-privileges`;
- a read-only root file system, `/work` and `/tmp` in memory with `noexec`, size limited;
- limits for memory (swap equal to memory), CPU and processes, and a limit on the size of the logs;
- a strict seccomp profile that the runner gives to every container (see below) and the default AppArmor profile of the engine;
- no extra init process in the container (the tests of escapes found that an init process would hold the pipe).

## The strict seccomp profile

The runner starts every container with its own seccomp profile. You do not set it and you cannot loosen it: the runner refuses to start a container whose profile is any other text.

It is the default profile of Docker (moby, file `seccomp/default.json`, commit `9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae`) with these changes:

- the `socket` calls for the families **AF_NETLINK** and **AF_CAN** are closed. Docker lets both pass. AF_ALG and AF_VSOCK are not in the default profile of Docker either, so they are closed too. A cell that opens one of them gets "operation not permitted" (EPERM);
- the call `socketcall` is closed, and so are the 32 bit ways into the kernel (the sub architectures x86, x32 and ARM). A 32 bit program asks for a socket through `socketcall`, where the family is in a block of memory that no filter can read, and the library behind the filter turns an allowed `socket` into an allowed `socketcall` for 32 bit x86 (this was tested: with only the name removed, the call still opened an AF_ALG socket). With the 32 bit architectures gone, such a call meets the default answer of the filter and the process is killed. The notebook image has no 32 bit program;
- everything that is not listed is refused, as in the profile of Docker. The sockets a notebook needs (unix, IPv4, IPv6) stay open.

The reason: real holes of the kernel came through these sockets (Copy Fail, CVE-2026-31431, was reached through AF_ALG). The profile is an inner layer. It is not the border that keeps untrusted code in.

### Advice for a shared server

If other people write cells, run the containers under **gVisor** (`runsc`) or with **rootless Podman**. That is the main border for code you do not trust: gVisor does not hand the host kernel to the cell at all, rootless Podman makes a break out land in an ordinary user. The seccomp profile above is a second layer on top. Two more things are set apart from it and you must set them yourself:

- the outgoing network (the container has none, and the runner keeps it that way; check the firewall of the host anyway);
- the limits of resources (the runner sets memory, CPU, processes and log size; set a limit for the whole host too, so many sessions together cannot starve it).

Podman: the runner passes the profile as text in the security option `seccomp=<json>`, the way the Docker API takes it. Check that your Podman accepts it: in a notebook, `import socket; socket.socket(16, 3, 0)` must fail with "Operation not permitted". If it opens, the profile is not applied; do not run a shared server on that engine.

## A known limit: one user inside the container

The supervisor that starts the cell, the worker and the cell itself all run as the same user (10001) inside the container. The supervisor obeys a stop signal only when it comes from the kernel or from its own parent (it checks the sender of the signal), so a cell cannot stop it with a queued signal. But a process of the same user can still send ordinary signals to its own processes, and a cell can in this way end its own worker or the supervisor. The result is that the cell stops and the container ends. It does not open anything outside the container: the network, the mounts and the capabilities stay closed.

What this means for you: a person who writes such a cell can break their own notebook, never the panel or another person's notebook. Each person has their own container. If you need a stronger split (the cell under another user than the supervisor), it is not built in this version. Do not try to add it with your own container arguments; the runner builds them itself. Rely on the limits above (memory, CPU, processes, the lease of 30 seconds) and on the journal, which records every start.

## Troubleshooting

- **The notebook says the runner is not reachable.** The panel cannot reach `notebook_runner`, or the runner token differs. Check the address, that the runner is running (`systemctl --user status beanie-notebook-runner`), and that `BEANIE_NOTEBOOK_RUNNER_TOKEN` equals the runner's `--token-file`.
- **A cell cannot read data.** The login string is wrong, the relay refused the session (see the runner log: one summary line a second per session), or the database does not accept the login. Run `beanie notebook-runner --check`, which also checks the login.
- **A stop is missing from the edit log.** The runner keeps up to 1000 events in memory and tells the panel one by one; while the panel is gone, stops of that time are lost. Check `--panel-url` against `notebook_gateway`, and `BEANIE_NOTEBOOK_GATEWAY_TOKEN` against `--panel-token-file`.
- **A notebook that was silent for 10 minutes fails once.** The relay closes a connection that moved no byte for 10 minutes. The driver connects again and repeats the read once, so the next cell works.
- **The panel or the runner does not start and talks about a folder.** The folder of the unix socket is not private. `chmod 700` it.
- **The runner refuses an image.** It is given by a tag, and by default only a digest is accepted. Pin it (`name@sha256:...`) or, on a test machine, add `--allow-tag`.
- **`--check` says the engine does not answer.** The socket is wrong or the engine service is not running. Check `--engine-socket` and `systemctl --user status podman.socket`.
- **`--check` says the image is not on this machine.** Pull it as the runner user, not as yourself: rootless engines keep images per user.
- **A cell dies with "out of memory".** It went over the memory limit. Work on less data, or raise `--memory-mb` (up to what the host can give).
- **A library is missing.** Build your own image, see above.

## See also

The five pictures (the chain, the life of a container, one container for each person, the data path, several runners): [how the notebook runs](admin-notebook-how-it-runs.md).

Sizing and ready examples of the config for one analyst, a team of 20 and 100 analysts: [the container notebook for large teams](admin-notebook-large-teams.md).
