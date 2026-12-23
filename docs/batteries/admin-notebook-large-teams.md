# Admin panel: the container notebook for large teams

This guide is for the person who sizes and runs the container notebook for many analysts. Set it up first with [the setup page](admin-notebook-container.md). The pictures of how it works are on [how the notebook runs](admin-notebook-how-it-runs.md).

What the code does today is said as it is. What is only planned is marked "planned" and "not built yet".

## How much the host needs

The host runs containers. Each container takes memory and CPU for as long as it runs, so the size of the host follows from how many containers run at once, not from how many analysts you have.

1. Count the analysts who hold the right to the notebook.
2. Guess what share of them is active at the same time (a share of the working day, not of the week).
3. Count the notebooks an active person keeps running; it cannot be more than `per_person`. The notebooks of one person share one container (a kernel for each notebook, and the memory and CPU limits of the container are shared by them). The table below counts one container for each running notebook, which is more than the host needs now, so the result is a safe upper bound.
4. Containers at the peak = analysts times the active share times that number, rounded up.
5. Memory of the host = containers times `memory_mb`. CPU cores of the host = containers times `cpus`.
6. Set `total` a little above the peak (a fifth more is a good start), so that a busy hour does not turn people away.

| Team | Analysts | Active (percent) | Running notebooks per active person | `memory_mb` | Containers | Memory (GB) |
|---|---|---|---|---|---|---|
| one analyst | 1 | 100 | 2 | 1024 | 2 | 2.0 |
| a team of 20 | 20 | 50 | 2 | 1024 | 20 | 20.0 |
| 100 analysts | 100 | 25 | 1 | 1024 | 25 | 25.0 |

Example: 100 analysts, a quarter of them active at once, one notebook each, 1 GB of memory for a container. That is 25 containers and about 25 GB of memory, and 25 cores when `cpus` is 1. The numbers of the table are checked by a test, the arithmetic is not left to you.

How to choose the other numbers:

- `per_person`: how many notebooks one person may keep running, all in the one container of that person (5 by default). The person who asks for one more is told, see "What a person sees at a limit".
- `idle_seconds`: how long a container may sit unused before it is ended (1800 by default). A shorter time gives memory back sooner and makes people wait for a start more often.
- `age_seconds`: the longest life of a container (28800 by default, that is 8 hours), so that nothing lives on forever.
- `cell_seconds`: the longest run of one cell (600 by default).

## Ready examples

Each example is the config file of the runner (`beanie notebook-runner --config`) for the team of the same name in the table. The tests read each one with the config reader of the runner and check that `total` and `memory_mb` fit the team. The token files and the image are the ones of [the setup page](admin-notebook-container.md#the-runner).

One analyst on a developer machine:

```toml
# example: one analyst
listen = "127.0.0.1:8400"
token_file = "/home/beanie-runner/.config/beanie/runner.token"
panel_token_file = "/home/beanie-runner/.config/beanie/gateway.token"
image = ["default=registry.example.com/beanie-notebook@sha256:0000000000000000000000000000000000000000000000000000000000000000"]
memory_mb = 1024
cpus = 1.0
per_person = 2
total = 3
idle_seconds = 900
```

A team of 20 on one host:

```toml
# example: a team of 20
listen = "127.0.0.1:8400"
token_file = "/home/beanie-runner/.config/beanie/runner.token"
panel_token_file = "/home/beanie-runner/.config/beanie/gateway.token"
image = ["default=registry.example.com/beanie-notebook@sha256:0000000000000000000000000000000000000000000000000000000000000000"]
memory_mb = 1024
cpus = 1.0
per_person = 2
total = 24
idle_seconds = 1800
age_seconds = 28800
```

100 analysts on one large host (about 30 GB of memory and 30 cores for the containers, and the host needs room for the engine and the relay):

```toml
# example: 100 analysts
listen = "127.0.0.1:8400"
token_file = "/home/beanie-runner/.config/beanie/runner.token"
panel_token_file = "/home/beanie-runner/.config/beanie/gateway.token"
image = ["default=registry.example.com/beanie-notebook@sha256:0000000000000000000000000000000000000000000000000000000000000000"]
memory_mb = 1024
cpus = 1.0
per_person = 1
total = 30
idle_seconds = 900
age_seconds = 28800
```

Several panel pods can share a runner, and a panel can talk to several runners (`notebook_runners`, see [several runners](admin-notebook-container.md#several-runners)): each person always goes to the same runner, chosen from their name, and a runner that is down stops only its own people. The third example is one big host, on one runner; the way out is to split the 100 analysts over several smaller hosts, each with its own config like the ones above.

## Roles and what is kept

Today the right to the notebook is a tick on a role, and the example on [the security page](admin-notebook-security.md#what-this-right-gives) gives it with `beanie admin role create analysts --mode full --right '$tools:notebook-direct' --notebook-login analysts`. In the container kind a fence in the notebook limits a cell to what the role may read ([the rights fence](admin-notebook-security.md#the-rights-fence-of-the-container-kind)), but it is a fence, not a border: a cell can go around it. So the border is what the database login can read: give that login the read role on the one database the analysts need, nothing more. A runner has a default login and may hold more named logins; a role names the one its notebooks use (`notebook_login`), so teams that must not see the same data can share a runner (see [the notebook login](admin-notebook-container.md#the-notebook-login)).

The guard in Beanie built from the rights of the role and the record of the collections that each cell read are built, and so are the optional separate login for each role (the real border; the guard is not a security border), the rule about what is kept of the output (`store_sensitive_outputs` and `output_retention_days`, see [What is stored of a result](admin-notebook.md#what-is-stored-of-a-result)) and the stored notebooks.

## What to watch

- The runner log has one summary line a second for each session: connections closed, refused and failed, and the bytes.
- A stop is told to the panel by the runner for the edit log; while the panel is gone, stops of that time can be lost (the runner keeps up to 1000 events).
- `beanie notebook-runner --check` reads the token files, asks the engine and looks for each image, without starting a container.
- To count what runs now, ask the engine as the runner user (`podman ps`). The containers of one runner carry its `--runner-id`.

There is no screen that shows the number of containers and cores yet. Visible limits are planned and not built yet.

## When something fails

- **The runner stops.** The panel says the runner is not reachable. Start it again (`systemctl --user status beanie-notebook-runner`).
- **The engine hangs.** No call to the engine may take longer than 30 seconds, so a hung engine does not hold up closing the database socket of a session. A container that cannot be stopped stays as `stopping` and the runner tries again.
- **The database is not reachable.** A cell cannot read data. The runner log shows the relay refusing or failing, and `--check` also checks the login.
- **A cell goes over the memory limit.** It dies with "out of memory". Work on less data, or raise `memory_mb` as far as the host can give.

## What a person sees at a limit

A limit does not stay silent: the person gets a plain message and a hint.

- At the limit for a person: "you have N running notebooks, the most allowed". Hint: "Stop another notebook first." (`N` is the number of notebooks that person runs.)
- At the limit of the runner: "the runner has all its containers in use". Hint: "Try again later, or ask the administrator to raise the total."

If people meet the second message often, `total` is too low for the active share you guessed: raise `total` and the memory of the host together.

## Where the hiding does not hide

Beanie can hide sensitive fields when a document is shown, but the direct notebook reads past it, and so do the other routes that do not go through objects. See [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not) for how hiding behaves across objects, aggregations, Frame, and the notebook, and read [what the right gives](admin-notebook-security.md#what-this-right-gives): it lists what the notebook reads and what it ignores.
