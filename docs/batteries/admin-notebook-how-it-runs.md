# Admin panel: how the notebook runs

Five pictures of the container notebook: the chain from the browser to the database, the life of a notebook and its container, containers for each person, the path of the data and the rights, and several runners. Each picture has its words under it. What the code does today is said as it is. What is only planned is marked "planned" and "not built yet" (at the moment that is the load screen on [the large teams page](admin-notebook-large-teams.md)).

How to set it up is on [the setup page](admin-notebook-container.md). What the right gives and what it does not hide is on [the security page](admin-notebook-security.md). For many people, see [the guide for large teams](admin-notebook-large-teams.md).

## From the browser to the database

![The browser talks to the panel, the panel to the runner, the runner to the container engine and the relay, the kernel container to the database through the relay](../assets/notebook-chain.svg)

Description of the figure: the browser of the analyst talks to the panel with the cookie of the session. The panel talks to the runner with the runner token (start, stop, and a lease it renews every 2 seconds). The runner owns the container engine and starts the kernel container. The kernel container reaches the database only over one socket file of the relay, which is part of the runner, and the runner holds the read-only login of the operator. The runner tells the panel that a container stopped with a second token, the gateway token.

- The panel never touches the engine. The runner is the only thing that can start a container, and it builds the arguments itself.
- Two tokens, one for each direction: the runner token (panel to runner) and the gateway token (runner to panel). They must differ.
- The right on each arrow: the person needs the right to the notebook with direct database access to reach the runner at all. The database login of the runner can only read.

See [how the parts fit](admin-notebook-container.md#how-the-parts-fit) for the same chain in words.

## The life of a notebook and of its container

![A timeline: create, open, run a cell, idle, stop, and the ways a container ends early, with what stays and what is lost](../assets/notebook-lifecycle.svg)

Description of the figure: a notebook is a document of its person, saved by the panel. Opening it makes the runner start the container. A cell runs for at most 600 seconds. After 30 minutes without use the process is ended, and the container is stopped and removed. A container also ends early when the person signs out, when the panel does not vouch for the person for 30 seconds (lease expiry), when the person loses the right, or on graceful panel shutdown. The code and the text of the cells stay, also after the panel restarts, until the person deletes the notebook; the variables of the process are lost.

Where notebooks live: as files in a folder in the local run mode, and as cards in the service database in the server and embedded modes (see [Where notebooks are kept](admin-notebook.md#where-notebooks-are-kept)). The variables are lost whenever the process ends (stop, restart, idle). The results of the cells are saved too, except those of a cell that read sensitive or unknown data (see [What is stored of a result](admin-notebook.md#what-is-stored-of-a-result)).

## One container for each person

![Each person has one container with a supervisor and a worker for each notebook; the containers of two people are never shared](../assets/notebook-per-person.svg)

Description of the figure: each person gets one container. Inside it a supervisor runs one worker process for each notebook of that person. The containers of two different people are never shared, and that wall is the security border. The limits are for a person: 5 cores in the container, memory, CPU, and 200 documents.

This is built. The panel still holds the id of one notebook; the runner maps it onto the container of its owner, so two notebooks of one person share one container and each has its own kernel. `--per-person` caps the notebooks a person runs at once, `--total` the people with a container on the runner (see [the runner](admin-notebook-container.md#the-runner)). The numbers of the figure, 5 cores for a person and 200 documents, are decided but not in the code yet: today the container limits are memory (1024 MB), CPU (1), disk, processes and the notebooks of a person at once (`--per-person`, default 5), and the notebooks a person may keep are the separate setting `max_notebooks` (default 5, not the same number as `--per-person`).

## Where the data and the rights go

![The cell reads through the relay to the database; the panel sends a rights profile into the container and a guard fences the cell; an optional login for each role is the real border](../assets/notebook-data-path.svg)

Description of the figure: the cell reads the database directly. Its connection goes through the relay of the runner to the database with the login of the operator, so the panel and the runner are not on the data path. The panel sends the rights profile of the role into the container when the notebook starts, and Beanie inside it fences the registered models (`find`, `.raw()`, `aggregate` and `Frame`) so they read only the collections the role may read. This guard is not a security border, because a cell can open its own driver. The real border is an optional separate database login for each role: a role names it (`notebook_login`), and the runner holds it (see [the notebook login](admin-notebook-container.md#the-notebook-login)).

What is true today: a fence in the notebook limits a cell to the collections the role may read ([the rights fence](admin-notebook-security.md#the-rights-fence-of-the-container-kind)), but a cell can go around it, so the border is what the login can read (see [what it reads](admin-notebook-security.md#what-this-right-gives)). The relay copies bytes and does not read the database protocol.

The guard in Beanie built from the rights profile of the role and the record of the collections that each cell read (`reads`) are built. The rule about what is kept in the output (`store_sensitive_outputs`, `output_retention_days`, see [What is stored of a result](admin-notebook.md#what-is-stored-of-a-result)) and the optional login for each role are built too (each is a separate setting). The guard is not a security border; the separate login is. See [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not) for how sensitive fields behave across objects, aggregations, Frame, and notebooks.

## Several runners

![The panel holds a list of runners on different hosts and chooses a runner for each person](../assets/notebook-runners.svg)

Description of the figure: the panel holds a list of runners, each on its own host, and for each person it chooses one runner from the name of the person; the containers of that person live there. When a host fails, only the people of that runner are stopped, and the message names the runner.

This is built: give `notebook_runners` instead of `notebook_runner` (see [several runners](admin-notebook-container.md#several-runners)).
