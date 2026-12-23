"""
Tools for the build of an own notebook image: `beanie notebook image
describe` and `beanie notebook image check`, the group `image` under the group
`notebook` (one group for one noun).

- `describe MODULE...` prints the canonical description of the models of the
  application on stdout (a file to keep in the repository of the application)
  and the fingerprint on stderr.
- `check IMAGE --expect FILE` starts the image with no network, imports its
  models, prints what differs from the description in FILE, and says whether an
  import was SEEN to reach the network.

Exit codes for a pipeline: 0 the same, 1 the models differ, 2 an import was seen
to reach the network or an argument is wrong, 3 the check could not run (or the
answer of the image is not a description).

The image runs code of the operator, and what it prints is not to be trusted
more than that code: an image that wants to lie can. The check finds a build
that went wrong, not a hostile image.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import sys
from collections.abc import Callable
from typing import Any

import click

from beanie._env_names import EnvName
from beanie._odm.utils.error_text import with_hint
from beanie._optional import install_command, missing
from beanie.exceptions import ContainerError, MissingDependencyError
from beanie.notebook._kernel.protocol import MAX_MODELS

CHECK_SECONDS = 120  # the most the image may take
MAX_LOG = 1024 * 1024  # the most that is read of what it wrote
MAX_ATTEMPTS = 100
MAX_TEXT = 200
MAX_DEPTH = 32
MAX_CLASSES = 500
MAX_FIELDS = 500
ENV_NAME = EnvName.NOTEBOOK_MODELS

# What runs inside the image, with no network. It reads its nonce and removes it
# from the environment, listens to the audit events of the socket module BEFORE
# it imports the models (so a call at import time is seen), imports, and prints
# ONE line: the nonce, a space and a JSON answer. A failed import is an answer
# too. Nothing is replaced or patched: the events are what Python itself
# reports. A send with `sendmsg` has no event, so it is not seen.
IMAGE_SCRIPT = """
import json, os, sys
nonce = os.environ.pop("BEANIE_CHECK_NONCE", "")
attempts = []
LABELS = {
    "socket.connect": ("connect", 1),
    "socket.sendto": ("sendto", 1),
    "socket.getaddrinfo": ("lookup", 0),
    "socket.gethostbyname": ("lookup", 0),
    "socket.getnameinfo": ("lookup", 0),
}
def _listen(event, args):
    found = LABELS.get(event)
    if found is not None and len(attempts) < 100:
        label, place = found
        attempts.append(label + " " + repr(args[place])[:120])
sys.addaudithook(_listen)
def answer(payload):
    import sys
    print(nonce + " " + json.dumps(payload), flush=True)
    sys.stderr.flush()
    # what the image prints later must not push the answer out of the log:
    # both outputs go to the null device from here on
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
try:
    from beanie.platform.introspection._import import ModelImportError, import_documents, module_names
    from beanie.platform.introspection._description import describe_models
    names = module_names(os.environ["BEANIE_NOTEBOOK_MODELS"], "BEANIE_NOTEBOOK_MODELS")
    description = describe_models(list(import_documents(names).values()))
except BaseException as error:
    words = str(error) if type(error).__name__ == "ModelImportError" else (
        "the image could not describe its models (" + type(error).__name__ + "): " + str(error)[:200]
    )
    answer({"error": words[:500]})
else:
    size = len(description.json.encode("utf-8"))
    if size > __MAX_MODELS__:
        answer({"error": f"the description is {size} bytes, the limit is {__MAX_MODELS__}"})
    else:
        answer({"fingerprint": description.fingerprint,
                "description": description.data, "attempts": attempts})
""".replace("__MAX_MODELS__", str(MAX_MODELS))


@click.group("image")
def image_group() -> None:
    """Tools for an own notebook image."""


@image_group.command("describe")
@click.argument("modules", nargs=-1, required=True)
def describe_command(modules: tuple[str, ...]) -> None:
    """Print the description of the models of the modules (JSON on stdout,
    the fingerprint on stderr)."""
    from beanie.platform.introspection._description import (
        ModelDescriptionError,
        describe_models,
    )
    from beanie.platform.introspection._import import (
        ModelImportError,
        import_documents,
        module_names,
    )

    try:
        names = module_names(",".join(modules), "the modules")
        found = import_documents(names, "the modules")
        description = describe_models(list(found.values()))
    except (ModelImportError, ModelDescriptionError) as error:
        click.echo(str(error), err=True)
        sys.exit(2 if isinstance(error, ModelImportError) else 1)
    click.echo(description.json)
    click.echo(f"fingerprint {description.fingerprint}", err=True)
    for problem in description.custom:
        click.echo(f"note: {problem.where}: {problem.why}", err=True)


@image_group.command("check")
@click.argument("image")
@click.option(
    "--expect",
    "expect_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="The description to compare with (from `describe`).",
)
@click.option(
    "--modules",
    help="The modules to import, when the image does not name them in "
    f"{ENV_NAME}.",
)
@click.option("--engine-socket", help="The socket of the container engine.")
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=CHECK_SECONDS,
    show_default=True,
    help="Seconds to wait for the image to finish.",
)
def check_command(
    image: str,
    expect_path: str,
    modules: str | None,
    engine_socket: str | None,
    timeout: int,
) -> None:
    """Start the image with no network and compare its models. The image is
    not pulled: pull it first."""
    from beanie.platform.introspection._drift import compare_descriptions

    try:
        with open(expect_path, encoding="utf-8") as handle:
            expected = json.load(handle)
        validate_description(
            expected,
            lambda why: ContainerError(
                f"--expect {expect_path} is not a description ({why})",
                "engine",
                hint="Create the file with `beanie notebook image describe`.",
            ),
        )
    except (OSError, ValueError, RecursionError, ContainerError) as error:
        if isinstance(error, ContainerError):
            _say(str(error), err=True)
        else:
            _say(
                f"--expect {expect_path} is not a description (JSON made by "
                "`describe`)",
                err=True,
            )
        sys.exit(2)
    try:
        answer = run_in_image(image, modules, engine_socket, timeout=timeout)
        if "error" in answer and "fingerprint" not in answer:
            raise ContainerError(
                _text(answer["error"]),
                "engine",
                hint="Read the text above, fix the models of the image and run the check again.",
            )
        validate_answer(answer)
    except ContainerError as error:
        _say(f"the check could not run: {with_hint(error)}", err=True)
        sys.exit(3)
    differences = compare_descriptions(expected, answer["description"])
    _say(f"fingerprint of the image {_text(answer['fingerprint'])}")
    for line in differences:
        _say(f"  {line}")
    attempts = answer["attempts"]
    if attempts:
        _say(
            "an import of the models was seen to reach the network (the "
            "notebook container has none, so the models would not import "
            "there):"
        )
        for attempt in attempts:
            _say(f"  {attempt}")
    if differences:
        _say("the models of the image are NOT the models of the admin")
        sys.exit(1)
    if attempts:
        sys.exit(2)
    _say("the models of the image are the models of the admin")
    _say(
        "no network call was seen during the import (the check sees the calls "
        "made through the socket module of Python; it is not a guarantee)"
    )


def _text(value: Any) -> str:
    """Text from the image for a terminal: no control characters."""
    return "".join(
        char
        if char == " " or (char.isprintable() and ord(char) != 127)
        else char.encode("unicode_escape").decode("ascii")
        for char in str(value)[:500]
    )


def _say(text: str, err: bool = False) -> None:
    click.echo(_text(text), err=err)


def _client(socket: str | None) -> Any:
    try:
        import docker
    except ImportError as error:
        problem = (
            missing(error, extra="notebook")
            if isinstance(error, ModuleNotFoundError)
            else error
        )
        if isinstance(problem, MissingDependencyError):
            raise ContainerError(
                "the Docker SDK is not installed",
                "engine",
                hint=problem.beanie_hint,
            ) from error
        raise ContainerError(
            f"the Docker SDK cannot be imported: {problem}",
            "engine",
            hint=f"Reinstall it: {install_command('notebook')}.",
        ) from error
    try:
        return (
            docker.DockerClient(base_url=socket)
            if socket
            else docker.from_env()
        )
    except Exception as error:
        raise ContainerError(
            f"the container engine does not answer ({engine_said(error)})",
            "engine",
            hint="Start Docker or Podman and verify --engine-socket.",
        ) from None


def engine_said(error: Exception) -> str:
    """What the engine answered, cut: its type and its text."""
    return f"{type(error).__name__}: {str(error)[:300]}"


def _is_a(error: Exception, module: str, name: str) -> bool:
    """Whether the error is (a subclass of) the class `name` of the package
    `module`, found by the names of its classes: the driver packages are not
    imported here."""
    return any(
        cls.__name__ == name and cls.__module__.split(".")[0] == module
        for cls in type(error).__mro__
    )


def is_missing_image(error: Exception) -> bool:
    """Whether the engine says that the image is not on this machine (and not
    that it could not be asked)."""
    # a 404 of `images.get` can only mean that (podman words it in its own way)
    return _is_a(error, "docker", "NotFound")


def is_timeout(error: Exception) -> bool:
    """Whether `container.wait` ended because the time was over."""
    return _is_a(error, "requests", "ReadTimeout") or (
        _is_a(error, "requests", "ConnectionError")
        and "timed out" in str(error)
    )


def _is_missing_executable(error: Exception) -> bool:
    """Whether `container.start` failed because the entrypoint binary does not
    exist in the image."""
    if not _is_a(error, "docker", "APIError"):
        return False
    text = str(error).lower()
    return (
        "executable file not found" in text
        or "no such file or directory" in text
        or "not found in $path" in text
    )


def _nonce() -> str:
    return secrets.token_hex(12)


def run_in_image(
    reference: str,
    modules: str | None,
    socket: str | None,
    *,
    timeout: int = CHECK_SECONDS,
) -> dict[str, Any]:
    """Run the check script in the image: no network, no files of the host, no
    rights, a time limit and a limit on what it may write. The image is not
    pulled. Returns what the script answered."""
    client = _client(socket)
    try:
        found = client.images.get(reference)
    except Exception as error:
        if not is_missing_image(error):
            raise ContainerError(
                f"the engine could not look for the image {reference} "
                f"({engine_said(error)})",
                "engine",
                hint="Check that the container engine runs and that you may use it.",
            ) from None
        raise ContainerError(
            f"the image {reference} is not on this machine: pull it first "
            "(the check does not pull)",
            "engine",
            hint="Pull the image first, for example docker pull IMAGE, then run the check again.",
        ) from None
    names = modules or _modules_of(found)
    if not names:
        raise ContainerError(
            f"the image does not name its models ({ENV_NAME} is not set): "
            "give --modules",
            "engine",
            hint="Pass the modules of the models with --modules, for example --modules app.models.",
        )
    nonce = _nonce()
    last = ""
    for python in ("python", "python3"):
        status, logs = _run_once(
            client, reference, python, names, nonce, timeout=timeout
        )
        if status in (126, 127):
            last = _tail(logs)
            continue  # no `python`: try `python3`, or fail after both
        if status != 0:
            raise ContainerError(
                f"the image ended with exit status {status}: {_tail(logs)}",
                "engine",
                hint="Fix what the end of the log shows (a missing package, a wrong "
                "Python) and run the check again.",
            )
        return parse_output(logs, nonce)
    raise ContainerError(
        f"the image has no python to run the check ({last})",
        "engine",
        hint="Use an image that has python on its path (the notebook image of beanie has it).",
    )


def _modules_of(image: Any) -> str | None:
    environment = (image.attrs.get("Config") or {}).get("Env") or []
    for item in environment:
        if str(item).startswith(f"{ENV_NAME}="):
            return str(item).split("=", 1)[1] or None
    return None


def _run_once(
    client: Any,
    reference: str,
    python: str,
    names: str,
    nonce: str,
    *,
    timeout: int = CHECK_SECONDS,
) -> tuple[int, bytes]:
    try:
        container = client.containers.create(
            reference,
            entrypoint=[python],
            command=["-c", IMAGE_SCRIPT],
            network_mode="none",
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            user="10001:10001",
            mem_limit="1g",
            nano_cpus=1_000_000_000,
            pids_limit=128,
            tmpfs={"/tmp": "size=16m,noexec"},
            environment={ENV_NAME: names, EnvName.CHECK_NONCE: nonce},
            log_config={
                "Type": "json-file",
                "Config": {"max-size": "1m", "max-file": "1"},
            },
        )
    except Exception as error:
        raise ContainerError(
            f"the image could not be started ({type(error).__name__})",
            "engine",
            hint="Check that the container engine runs and that you may start containers.",
        ) from None
    try:
        try:
            container.start()
        except Exception as error:
            if _is_missing_executable(error):
                return 127, str(error).encode("utf-8")
            raise ContainerError(
                f"the image could not be started ({type(error).__name__})",
                "engine",
                hint="Check that the container engine runs and that you may start containers.",
            ) from None
        try:
            result = container.wait(timeout=timeout)
        except Exception as error:
            with contextlib.suppress(Exception):
                container.kill()  # a container that ended already is gone
            if not is_timeout(error):
                raise ContainerError(
                    "the engine failed while the image ran "
                    f"({engine_said(error)}): it was stopped",
                    "engine",
                    hint="Check that the container engine runs, then run the check again.",
                ) from None
            raise ContainerError(
                f"the image did not finish in {timeout} seconds (an "
                "import that waits, or a loop): it was stopped",
                "engine",
                hint="Make the import of the models fast: no network wait and no loop at import time.",
            ) from None
        logs = container.logs(stdout=True, stderr=True)
        return int(result.get("StatusCode", 1)), bytes(logs)[:MAX_LOG]
    finally:
        with contextlib.suppress(Exception):  # the engine removes what it can
            container.remove(force=True, v=True)


def _tail(logs: bytes) -> str:
    text = logs.decode("utf-8", "replace").strip()
    return _text(text[-300:])


def parse_output(output: bytes | str, nonce: str) -> dict[str, Any]:
    """The answer of the script: the FIRST line that starts with the nonce of
    this run (the application may print things while it imports, and what it
    prints after the answer is not the answer)."""
    raw = output if isinstance(output, bytes) else output.encode("utf-8")
    text = raw.decode("utf-8", "replace")
    marker = f"{nonce} "
    for line in text.splitlines():
        if line.startswith(marker):
            try:
                found = json.loads(line[len(marker) :])
            except (ValueError, RecursionError):
                break
            if isinstance(found, dict):
                return found
            break
    if len(raw) >= MAX_LOG:
        raise ContainerError(
            "could not read the answer of the image: output reached the "
            f"{MAX_LOG} bytes limit and was truncated",
            "engine",
            hint="Reduce what is printed during import or reduce the number "
            "of models, then run the check again.",
        )
    raise ContainerError(
        "could not read the answer of the image: " + _tail(text.encode()),
        "engine",
        hint="Run the check again; if it repeats, run the image by hand and read its output.",
    )


def validate_description(
    description: Any, bad: Callable[[str], ContainerError]
) -> None:
    """Check the shape and size of a canonical model description."""
    if not isinstance(description, dict):
        raise bad("no description")
    if not isinstance(description.get("v"), int) or not isinstance(
        description.get("beanie"), str
    ):
        raise bad("no version")
    models = description.get("models")
    if not isinstance(models, list) or len(models) > MAX_CLASSES:
        raise bad("models")
    for entry in models:
        _model_shape(entry, bad)


def validate_answer(answer: Any) -> None:
    """The answer of the image is data from code that is not ours: check its
    shape and size before anything is compared, so a bad answer is a failed
    check (exit 3) and never a difference (exit 1)."""

    def bad(why: str) -> ContainerError:
        return ContainerError(
            f"the answer of the image is not a description ({why})",
            "engine",
            hint="Build the image again with the same version of beanie as this command.",
        )

    if not isinstance(answer, dict):
        raise bad("not an object")
    fingerprint = answer.get("fingerprint")
    if not isinstance(fingerprint, str) or len(fingerprint) > 128:
        raise bad("no fingerprint")
    attempts = answer.get("attempts")
    if (
        not isinstance(attempts, list)
        or len(attempts) > MAX_ATTEMPTS
        or not all(isinstance(a, str) and len(a) <= MAX_TEXT for a in attempts)
    ):
        raise bad("the list of network calls")
    validate_description(answer.get("description"), bad)


def _model_shape(entry: Any, bad: Any) -> None:
    if not isinstance(entry, dict) or not _short(entry.get("class")):
        raise bad("a model")
    for key in ("kind", "collection", "class_id", "class_key", "parent"):
        if key in entry and entry[key] is not None and not _short(entry[key]):
            raise bad(f"{key} of a model")
    settings = entry.get("settings", {})
    if not isinstance(settings, dict):
        raise bad("the settings of a model")
    fields = entry.get("fields")
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        raise bad("the fields of a model")
    for field in fields:
        if not isinstance(field, dict) or not _short(field.get("name")):
            raise bad("a field")
        if not isinstance(field.get("type"), dict):
            raise bad("the type of a field")
        if _depth(field["type"]) > MAX_DEPTH:
            raise bad("a type nested too deep")
        for flag in ("required", "nullable", "sensitive"):
            if not isinstance(field.get(flag), bool):
                raise bad(f"{flag} of a field")


def _short(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT


def _depth(node: Any) -> int:
    """How deep a type tree goes, counted without recursion."""
    deepest = 0
    stack = [(node, 1)]
    while stack:
        current, level = stack.pop()
        deepest = max(deepest, level)
        if deepest > MAX_DEPTH:
            return deepest
        if isinstance(current, dict):
            stack.extend((v, level + 1) for v in current.values())
        elif isinstance(current, list):
            stack.extend((v, level + 1) for v in current)
    return deepest
