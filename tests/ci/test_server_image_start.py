"""The default command of the server images and the services of the compose
example really start (#744). The real `beanie` command line is run with the
arguments the Dockerfile or the compose file gives, with the files that the
compose file mounts, on a free port. The database does not need to answer: the
start must get past the checks of the command line, not past the connection."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import closed_dsn, closed_port

pytestmark = pytest.mark.slow

SERVER = REPOSITORY / "images" / "server"
# the refusal of `beanie mcp` ("tokens over plain HTTP") and of `beanie admin`
# ("a login over plain HTTP") both contain this
PLAIN_HTTP = "over plain HTTP"
NO_MODELS = "no models were given"
LIVE_SECONDS = 4.0


def _compose() -> dict:
    return yaml.safe_load((SERVER / "compose.example.yaml").read_text("utf-8"))


def _cmd(target: str) -> list[str]:
    """The CMD of a target of the Dockerfile (exec form)."""
    text = (SERVER / "Dockerfile").read_text("utf-8")
    stage = text.split(f"AS {target}\n", 1)[1]
    line = next(x for x in stage.splitlines() if x.startswith("CMD "))
    cmd = json.loads(line.removeprefix("CMD "))
    assert isinstance(cmd, list)
    return [str(x) for x in cmd]


def _mounts(service: str) -> dict[str, Path]:
    """container path -> file on this machine, from the volumes of a service."""
    mounts: dict[str, Path] = {}
    for volume in _compose()["services"][service].get("volumes", []):
        host, container = volume.split(":")[:2]
        mounts[container] = (SERVER / host).resolve()
    return mounts


def _run(args: list[str], service: str, workdir: Path) -> str:
    """Start `beanie <args>` and return what it wrote to stderr: at once when
    it exits, when it names a refusal of the command line, or after the short
    window in which a process that is going to refuse has done it."""
    models = workdir / "myapp"
    models.mkdir()
    (models / "__init__.py").write_text("", "utf-8")
    (models / "models.py").write_text(
        "from beanie import Document\n\n\nclass Shop(Document):\n    name: str\n",
        "utf-8",
    )
    secret = workdir / "mongo_uri"
    secret.write_text(closed_dsn("app"), "utf-8")
    secret.chmod(0o600)
    mounts = {**_mounts(service), "/run/secrets/mongo_uri": secret}
    port = str(closed_port())
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == "--port":
            out += [arg, port]
            skip = True
        else:
            out.append(str(mounts.get(arg, arg)))
    for position, arg in enumerate(args[:-1]):
        if arg == "--config":
            assert args[position + 1] in mounts, (
                f"--config {args[position + 1]} is not mounted by the "
                f"{service} service of the compose example"
            )
    environment = environment_without_coverage()
    environment.update(
        HOME=str(workdir),
        BEANIE_SECRET="x" * 48,
        BEANIE_URI=closed_dsn("app"),
        PYTHONPATH=f"{workdir}:{REPOSITORY}",
    )
    log = workdir / "stderr.txt"
    with log.open("w") as sink:
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                "from beanie.executors.cli import main; main()",
                *out,
            ],
            cwd=workdir,
            env=environment,
            stderr=sink,
            stdout=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + LIVE_SECONDS
        while time.monotonic() < deadline and process.poll() is None:
            if any(
                text in log.read_text("utf-8")
                for text in (PLAIN_HTTP, NO_MODELS)
            ):
                break
            time.sleep(0.1)
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)
    return log.read_text("utf-8")


@pytest.mark.parametrize("service", ["admin", "mcp"])
def test_the_default_command_of_the_image_is_not_refused_for_plain_http(
    service: str, tmp_path: Path
) -> None:
    stderr = _run(_cmd(service), service, tmp_path)
    assert PLAIN_HTTP not in stderr, (
        f"the CMD of the {service} image stops on the plain-HTTP check: "
        "give it --proxy-headers or a config file with proxy_headers = true "
        f"(mounted in the compose service)\n{stderr}"
    )


def test_the_mcp_service_of_the_compose_example_has_what_it_needs(
    tmp_path: Path,
) -> None:
    command = [str(x) for x in _compose()["services"]["mcp"]["command"]]
    stderr = _run(command, "mcp", tmp_path)
    assert PLAIN_HTTP not in stderr, stderr
    assert NO_MODELS not in stderr, (
        "the mcp service needs the models in its config file (`models` in "
        f"the mounted toml)\n{stderr}"
    )


def test_the_admin_service_of_the_compose_example_is_not_refused_for_plain_http(
    tmp_path: Path,
) -> None:
    command = [str(x) for x in _compose()["services"]["admin"]["command"]]
    stderr = _run(command, "admin", tmp_path)
    assert PLAIN_HTTP not in stderr, stderr
