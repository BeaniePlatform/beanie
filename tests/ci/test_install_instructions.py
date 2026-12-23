"""The install and build instructions work as written (S6b-001, 002, 003, 006, 102).

Extras are read from pyproject.toml as parsed requirements (an extra of
another package, as in `google-auth[requests]`, is resolved through the
installed metadata). The image build script runs as a COPY in a temporary
tree, in a child process, so a test never touches `images/server/wheels` of
the checkout. `build` is absent or present (a stub) in each test, set by the
test itself; `docker` is a stub script that only succeeds.

Out of scope on purpose: the other copy of the build helpers in
`images/notebook-kernel/build.py` (owned by another team); the CPU of the core
wheel (it cannot be told from the file name alone, only Linux vs other
systems is checked); the wording of the `markupsafe`, `pydantic_core` and
`mcp` imports (S6b-002 names them, but they come with `jinja2`, `pydantic` and
the `mcp` extra itself; only the libraries the finding shows failing are
declared here).
"""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from importlib import metadata, util
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from tests.support.process import (
    IMPORT_BLOCKER,
    REPOSITORY,
    environment_without_coverage,
    run_python,
)

PROJECT = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))[
    "project"
]
FLOORS = {
    canonicalize_name(name): row
    for name, row in json.loads(
        (REPOSITORY / "tests/ci/dependency_floors.json").read_text("utf-8")
    ).items()
}
SERVER = REPOSITORY / "images" / "server"
CORE_WHEEL = "beanie_core-0.0.0-cp311-abi3-manylinux_2_28_x86_64.whl"

BUILD_STUB = """
import sys
from pathlib import Path

outdir = Path(sys.argv[sys.argv.index("--outdir") + 1])
(outdir / "beanie-0.0.0-py3-none-any.whl").write_bytes(b"")
"""
HIDE_BUILD = (
    """
BLOCKED = {"build"}
"""
    + IMPORT_BLOCKER
)
DOCKER_STUB = "#!/bin/sh\nexit 0\n"


def _requirements(extra: str) -> dict[str, Requirement]:
    """The requirements of an extra by name, with the requirements that an
    extra of a listed package adds (`pkg[extra]`) read from its metadata."""
    found: dict[str, Requirement] = {}
    for text in PROJECT["optional-dependencies"][extra]:
        requirement = Requirement(text)
        found[canonicalize_name(requirement.name)] = requirement
        for chosen in requirement.extras:
            for line in metadata.requires(requirement.name) or []:
                inner = Requirement(line)
                if inner.marker is not None and inner.marker.evaluate(
                    {"extra": chosen}
                ):
                    found.setdefault(canonicalize_name(inner.name), inner)
    return found


def _lowest(requirement: Requirement) -> Version | None:
    bounds = [
        Version(spec.version)
        for spec in requirement.specifier
        if spec.operator in (">=", "==", "~=", ">")
    ]
    return max(bounds) if bounds else None


def _assert_declared(extra: str, names: set[str]) -> None:
    declared = _requirements(extra)
    assert names <= declared.keys(), (extra, names - declared.keys())
    for name in names:
        floor = FLOORS.get(canonicalize_name(name), {}).get("safe")
        if floor is not None:
            lowest = _lowest(declared[name])
            assert lowest is not None
            assert lowest >= Version(floor), (extra, name, lowest, floor)


class Tree:
    """A copy of images/server/build.py in a temporary tree, with a stub
    `docker` and either a stub `build` or none."""

    def __init__(self, base: Path, *, build_present: bool) -> None:
        self.root = base / "repo"
        self.script_dir = self.root / "images" / "server"
        self.script_dir.mkdir(parents=True)
        shutil.copy(SERVER / "build.py", self.script_dir / "build.py")
        self.wheels = self.script_dir / "wheels"
        self.wheels.mkdir()
        (self.wheels / ".gitignore").write_text("*\n", "utf-8")
        stubs = base / "stubs"
        stubs.mkdir()
        if build_present:
            package = stubs / "build"
            package.mkdir()
            (package / "__init__.py").write_text("", "utf-8")
            (package / "__main__.py").write_text(BUILD_STUB, "utf-8")
        else:
            (stubs / "sitecustomize.py").write_text(HIDE_BUILD, "utf-8")
        binary = base / "bin"
        binary.mkdir()
        docker = binary / "docker"
        docker.write_text(DOCKER_STUB, "utf-8")
        docker.chmod(0o755)
        self.env = {
            **environment_without_coverage(),
            "PYTHONPATH": str(stubs),
            "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
        }
        self.core = base / CORE_WHEEL
        self.core.write_bytes(b"")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.script_dir / "build.py"), *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


def test_the_notebook_extra_installs_what_the_runner_needs():
    _assert_declared("notebook", {"httpx2", "starlette", "uvicorn"})


def _runner_check(tmp_path: Path, blocked: set[str]) -> str:
    token = tmp_path / "token"
    token.write_text("t" * 40, "utf-8")
    token.chmod(0o600)
    code = (
        "import sys\nBLOCKED = set(sys.argv[1].split(','))\n"
        + IMPORT_BLOCKER
        + """
from beanie.executors._notebook_runner import serve_notebook_runner
try:
    serve_notebook_runner(argv=sys.argv[2:])
except BaseException as error:
    print(f"{type(error).__name__}: {error}")
"""
    )
    done = run_python(
        code,
        args=[
            ",".join(sorted(blocked)),
            "--check",
            "--token-file",
            str(token),
            "--engine-socket",
            str(tmp_path / "engine.sock"),
            "--image",
            "default=python@sha256:" + "0" * 64,
        ],
        cwd=REPOSITORY,
        env={**environment_without_coverage(), "HOME": str(tmp_path)},
        isolated=False,
    )
    return done.stdout + done.stderr


def test_the_notebook_runner_check_starts_with_only_the_notebook_extra(
    tmp_path: Path,
):
    """The control run (nothing blocked) shows what `--check` prints when it
    gets past the imports: the answer of the engine check. The blocked run
    must print the same. Blocked are the libraries that the runner imports
    (httpx2, starlette; uvicorn is imported only to serve, but a runner that
    cannot serve is no runner) and the packages of the admin extra that the
    old error told the operator to install (fastapi, jinja2, python-multipart),
    minus what the notebook extra itself declares."""
    control = _runner_check(tmp_path, {"none"})
    assert "the container engine does not answer" in control, control[-600:]
    stack = {
        "httpx2",
        "starlette",
        "uvicorn",
        "fastapi",
        "jinja2",
        "multipart",
        "python_multipart",
    }
    declared = {name.replace("-", "_") for name in _requirements("notebook")}
    blocked = _runner_check(tmp_path, stack - declared)
    assert "is not installed" not in blocked, blocked[-600:]
    assert "the container engine does not answer" in blocked, blocked[-600:]


def test_the_mcp_extra_installs_what_the_http_transport_imports():
    _assert_declared("mcp", {"uvicorn", "starlette", "anyio"})


def test_the_auth0_extra_installs_pyjwt_above_its_safe_floor():
    _assert_declared("auth-auth0", {"pyjwt"})


def test_the_google_extra_installs_requests():
    _assert_declared("auth-google", {"requests"})


def test_google_login_without_requests_names_the_extra(tmp_path: Path):
    """The public login call (`identify`, the code exchange of the callback)
    with `requests` blocked, as in an environment made by
    `pip install beanie[auth-google]`. The ID token is garbage on purpose:
    the transport is made before the token is read."""
    code = (
        "BLOCKED = {'requests'}\n"
        + IMPORT_BLOCKER
        + """
import asyncio, tempfile
from pathlib import Path

from beanie.auth.oauth import GoogleWorkspace, OAuthProof
from beanie.exceptions import MissingDependencyError
from tests.support.oauth_providers import (
    LocalOIDC, code_challenge, serve_oidc,
)

REDIRECT = "https://app.example.test/callback"

async def main():
    with tempfile.TemporaryDirectory() as folder:
        async with serve_oidc(
            Path(folder), LocalOIDC(issuer="https://accounts.google.com")
        ) as (idp, routing):
            provider = GoogleWorkspace(
                domain="example.com",
                client_id=idp.client_id,
                client_secret=idp.client_secret,
                transport=routing,
            )
            start = await provider.start(REDIRECT)
            idp.forged_id_token = "not-a-token"
            proof = OAuthProof(
                code=idp.authorize(
                    redirect_uri=REDIRECT,
                    nonce=start.nonce,
                    code_challenge=code_challenge(start.code_verifier),
                ),
                redirect_uri=REDIRECT,
                nonce=start.nonce,
                code_verifier=start.code_verifier,
            )
            try:
                await provider.identify(proof)
            except BaseException as error:
                print(isinstance(error, MissingDependencyError), error, sep="|")

asyncio.run(main())
"""
    )
    done = run_python(
        code,
        cwd=REPOSITORY,
        env={**environment_without_coverage(), "HOME": str(tmp_path)},
        isolated=False,
    )
    flag, _, text = done.stdout.partition("|")
    assert flag == "True", done.stdout + done.stderr[-600:]
    assert "auth-google" in text


def test_the_image_build_without_the_build_package_says_what_to_install(
    tmp_path: Path,
):
    tree = Tree(tmp_path, build_present=False)
    done = tree.run("admin", "--core-wheel", str(tree.core))
    assert done.returncode == 2, done.stderr[-600:]
    assert "Traceback" not in done.stderr
    assert "pip install build" in done.stderr


def test_the_image_build_refuses_a_core_wheel_for_another_system(
    tmp_path: Path,
):
    tree = Tree(tmp_path, build_present=True)
    for name in (
        "beanie_core-0.0.0-cp311-abi3-macosx_11_0_arm64.whl",
        "beanie_core-0.0.0-cp311-abi3-win_amd64.whl",
    ):
        wheel = tmp_path / name
        wheel.write_bytes(b"")
        done = tree.run("admin", "--core-wheel", str(wheel))
        assert done.returncode == 2, (name, done.stderr[-600:])
        assert "Traceback" not in done.stderr
        assert name in done.stderr
        assert "linux wheel" in done.stderr.lower()


def test_the_image_build_accepts_a_linux_core_wheel(tmp_path: Path):
    tree = Tree(tmp_path, build_present=True)
    done = tree.run("admin", "--core-wheel", str(tree.core), "--tag", "t:1")
    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.strip() == "t:1"
    assert (tree.wheels / CORE_WHEEL).is_file()


def test_the_image_build_refuses_a_missing_beanie_wheel(tmp_path: Path):
    tree = Tree(tmp_path, build_present=True)
    missing = tmp_path / "missing.whl"
    done = tree.run(
        "admin",
        "--core-wheel",
        str(tree.core),
        "--beanie-wheel",
        str(missing),
    )
    assert done.returncode == 2, done.stderr[-600:]
    assert "Traceback" not in done.stderr
    assert "--beanie-wheel" in done.stderr or str(missing) in done.stderr


def test_the_image_build_survives_a_folder_in_the_wheels_folder(
    tmp_path: Path,
):
    tree = Tree(tmp_path, build_present=True)
    (tree.wheels / "old").mkdir()
    done = tree.run("admin", "--core-wheel", str(tree.core), "--tag", "t:1")
    assert "Traceback" not in done.stderr, done.stderr[-600:]
    assert done.returncode == 0, done.stderr[-600:]


def test_the_dockerfile_commands_and_header_give_the_core_wheel():
    """Every mention of the build command, in the header comment and in any
    real instruction, carries --core-wheel."""
    text = (SERVER / "Dockerfile").read_text("utf-8")
    lines = [
        line for line in text.splitlines() if "images/server/build.py" in line
    ]
    assert lines
    assert all("--core-wheel" in line for line in lines), lines


def test_the_image_docs_name_the_build_package_in_the_build_section():
    text = (REPOSITORY / "docs/batteries/docker-images.md").read_text("utf-8")
    section = text.split("## Build", 1)[1].split("\n## ", 1)[0]
    assert "pip install build" in section


def test_the_lock_command_moves_the_pins():
    """Without PyPI the behavior is read from the command the script would
    run: it must carry an option that lets pins move (`--upgrade`,
    `--upgrade-package` or a cut-off date). The docstring must not name a
    test that does not exist."""
    spec = util.spec_from_file_location("server_lock", SERVER / "lock.py")
    assert spec is not None
    assert spec.loader is not None
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    argv = module.command("admin.lock", ("admin",))
    assert {"--upgrade", "--upgrade-package", "--exclude-newer"} & set(argv)
    assert "test_locks_are_current" not in (module.__doc__ or "")


def test_the_image_build_refuses_a_file_that_is_not_a_core_wheel(
    tmp_path: Path,
):
    tree = Tree(tmp_path, build_present=True)
    other = tmp_path / "other-0.0.0-py3-none-manylinux_2_28_x86_64.whl"
    other.write_bytes(b"")
    for core in (other, tmp_path / "beanie_core-missing-manylinux.whl"):
        done = tree.run("admin", "--core-wheel", str(core))
        assert done.returncode == 2, done.stderr[-600:]
        assert "Traceback" not in done.stderr


def test_the_image_build_keeps_the_gitignore_of_the_wheels_folder(
    tmp_path: Path,
):
    tree = Tree(tmp_path, build_present=True)
    (tree.wheels / "old.whl").write_bytes(b"")
    done = tree.run("admin", "--core-wheel", str(tree.core), "--tag", "t:1")
    assert done.returncode == 0, done.stderr[-600:]
    assert (tree.wheels / ".gitignore").is_file()
    assert not (tree.wheels / "old.whl").exists()
