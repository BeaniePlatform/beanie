# Admin panel: the notebook with your own image

The container notebook has two ways to give a cell the classes of your application. This page is for the second one. Part of the [notebook](admin-notebook.md); the setup of the runner is in [set up the container notebook](admin-notebook-container.md).

## The two ways

| | Default image | Your own image |
|---|---|---|
| Classes in a cell | **None.** Only for a panel with no registered models: it has the driver, `chart` and the Beanie API. A panel that has models **refuses to start** with this image. | The **real** classes of your application. |
| Your methods and hooks | Not there. | There, and **live**. |
| Custom types, validators, serializers | Not used (no classes). | Work as you defined them. |
| Setting | `notebook_image` not set, or `"default"` | `notebook_image = "own"` (the key of the image in the runner) |

The default image has no code of your application and builds no classes from a description of your models. When models are registered in the panel and no `notebook_image` is set, the panel refuses to start and says `Notebook: this image has no app models; build your own image from the base`. To use your models in a notebook, make your own image. Beanie does not rebuild classes on the fly, because a rebuilt class could not hold your methods, hooks and custom types, and the notebook would show a model that is not the one your application runs.

## Make the image

The base `beanie-notebook` image uninstalls `pip`, `setuptools`, and `wheel` and runs as non-root `USER 10001:10001`. To add your application code and any extra dependencies, use a multi-stage Dockerfile: install dependencies into a target directory in a build stage, then `COPY --chown=10001:10001` into the pinned `beanie-notebook` image (the container has no network when it runs):

```dockerfile title="Dockerfile"
FROM python:3.12-slim AS deps  # (1)!
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --target /deps -r requirements.txt

FROM registry.example.com/beanie-notebook@sha256:...  # (2)!
COPY --from=deps --chown=10001:10001 /deps /app/deps
COPY --chown=10001:10001 myapp /app/myapp
ENV PYTHONPATH=/app:/app/deps  # (3)!
ENV BEANIE_NOTEBOOK_MODELS=myapp.models  # (4)!
```

1. Build stage installs third-party dependencies with `pip` (the final `beanie-notebook` image has no `pip`).
2. Final stage starts from the digest-pinned `beanie-notebook` image (runs as `USER 10001:10001`).
3. Put both your app package and its installed dependencies on `PYTHONPATH`.
4. Comma-separated list of modules that define the Beanie `Document` models for the panel.

`BEANIE_NOTEBOOK_MODELS` names the modules that hold the models, separated by commas. The worker imports them and takes the documents found there. Build the image, push it, pin its digest, and give it to the runner as an image key, then name that key in the panel:

```shell
beanie notebook-runner ... --image own=registry.example.com/myapp-notebook@sha256:...
```

```toml
[admin]
notebook = "container"
notebook_image = "own"
```

What must hold:

- importing the models needs no network, no secret and no file of the host: the container has none of them;
- the top level of your application code runs once for each notebook session;
- the image is your code and is trusted like it: the limits of the container still apply (no network, no rights, memory, time).

## Check the build before you ship it

Two commands of the `beanie notebook image` group let a build pipeline do the comparison of the next section before the panel does. `beanie notebook image describe myapp.models` prints the description of your models (keep the file in the repository of your application) and its fingerprint. `beanie notebook image check IMAGE --expect description.json` starts the image with no network, imports its models, and prints what differs from the file. Pull the image first: the check does not pull.

| Exit code | Meaning |
|---|---|
| `0` | The models in the image match the expected description. |
| `1` | One or more models or fields differ from the expected description. |
| `2` | The import attempted network access or the `--expect` file is not a valid description. |
| `3` | The check could not run (engine or container startup error). |

The codes of all commands are on [the page of the commands](../project/commands.md).

## The check at every start

Nothing else guards that the models in the image are the models the admin service shows, so both are described and compared. When a notebook starts, the admin service sends its description, the worker imports your modules, describes the classes it found, and compares the two. When they are the same, the real classes are set up (no index is created). When they differ, the notebook does not start and the page says what differs, for example:

```text
the models of this image are not the models of the admin service:
  Customer: the image has no such model
  Order.total: the admin has decimal, the image has float
Rebuild the image from the current application code.
```

A different version of Beanie in the image and in the admin service is reported as that ("update the notebook image so that both are of the same version"), not as a drift of the models.

The comparison is not a guarantee that the behaviour is the same. The description holds the data that is read: collections, class names, fields, types, aliases, links, `Sensitive` marks, soft delete and the settings that change reading. It does **not** hold a default, a constraint, the body of a validator, a method or a hook. An image whose model has another default value, or another constraint, passes the check. Rebuild the image whenever the application changes.

The comparison is a check of a build that went wrong, not a protection against an image that wants to lie: the image is your code, it runs in the process that answers, and it can answer anything. An image that can lie is dishonest, and the drift check does not defend against it; the boundary is the container and the role of the login.

The image must hold exactly the models the admin service shows. A module that also holds other documents makes the check say `the image has a model that the admin does not have`: do not list such a module in `BEANIE_NOTEBOOK_MODELS`.

## The protocol version

The panel on the host and the notebook process in the image speak one line protocol. In its first message (`ready`), the kernel process reports `beanie.__version__` as `"version"`. The panel requires an exact version match and refuses a mismatched container before the first cell runs:

```text
the notebook container runs another Beanie version than the panel
Hint: The panel runs Beanie 3.0.0, this container runs 3.0.0a1. Rebuild the image with the same Beanie version as the panel.
```

If an image omits the version field in `ready`, the container version is reported as `unknown`. Rebuild the image with the same Beanie version as the panel (see [Make the image](#make-the-image)).

## Hooks run

Your hooks are live in an own image, and in the local kind. A write from a cell runs them before the read-only login of the notebook refuses it. Example: a `before_event(Insert)` that sends a mail has already sent it when the server says no. Do not point a notebook at an application whose hooks do things outside the database that you do not want a notebook to trigger.

## Where your code runs

The code of your application (the import, the hooks) runs in the **same process** that holds the login and the cell. The import starts after the login reached the worker, so the login is in memory while your code runs. The boundary is the container and the role of the login, not the worker: write the models so that they import with no network and no secret, and give the login the rights of the `read` role of one database only.

## When it fails

| What the page says | Why, and what to do |
|---|---|
| `the image could not import 'myapp.models' (ModuleNotFoundError)` | The module is not in the image, or a dependency is missing. Install it at build time. |
| `the image could not import ... (SystemExit)` | The module ends the process when it is imported (a missing setting is a common cause). |
| `did not finish importing in 60 seconds` | The import waits for something, usually the network. The container has none: remove the call from the import. |
| a line about a time series or a view | A model with `Settings.timeseries`, or a view, needs the collection to exist already. The login of the notebook can only read: create it with your application, then start the notebook. |
| `two different classes are called ...` | Two modules define a class with one name. The models are told apart by name. |
| `BEANIE_NOTEBOOK_MODELS names '...', which is not the name of a module` | The variable holds something other than dotted names separated by commas. |
| lines of the drift check | The image was built from other code than the admin service runs. Rebuild it. |

A message about the models can also come from a cell: a cell runs in the same process as the worker and can send it. It is shown only to the person whose notebook it is.
