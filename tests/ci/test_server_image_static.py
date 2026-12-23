"""The Dockerfiles and the compose example of the images carry what they
promise: the license label, a `.dockerignore` that keeps secrets and the
checkout out of the build context. Nothing here needs Docker."""

from __future__ import annotations

import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

import pytest

from tests.support.process import REPOSITORY

IMAGE_DIRECTORIES = ("server", "notebook-kernel")
LICENSE_LABEL = "org.opencontainers.image.licenses"
FINAL_STAGES = {"server": ("admin", "mcp"), "notebook-kernel": (None,)}


def _project_license() -> str:
    data = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))
    value = data["project"]["license"]
    assert isinstance(value, str)
    return value


def _dockerfile(directory: str) -> str:
    return (REPOSITORY / "images" / directory / "Dockerfile").read_text(
        "utf-8"
    )


def _stages(text: str) -> dict[str | None, str]:
    """The body of every build stage, by name (None: a stage without a name)."""
    joined = re.sub(r"\\\n", " ", text)
    stages: dict[str | None, list[str]] = {}
    current: list[str] | None = None
    for line in joined.splitlines():
        match = re.match(r"FROM\s+\S+(?:\s+AS\s+(\S+))?\s*$", line, re.I)
        if match:
            current = stages.setdefault(match.group(1), [])
        elif current is not None:
            current.append(line)
    return {name: "\n".join(lines) for name, lines in stages.items()}


def _labels(stage_body: str) -> dict[str, str]:
    labels: dict[str, str] = {}
    for line in stage_body.splitlines():
        if line.startswith("LABEL "):
            for key, value in re.findall(r'(\S+)="([^"]*)"', line):
                labels[key] = value
    return labels


@pytest.mark.parametrize(
    "directory,stage",
    [(d, s) for d in IMAGE_DIRECTORIES for s in FINAL_STAGES[d]],
)
def test_every_image_names_the_license_of_the_project(
    directory: str, stage: str | None
) -> None:
    body = _stages(_dockerfile(directory))[stage]
    assert _labels(body).get(LICENSE_LABEL) == _project_license(), (
        f"images/{directory}/Dockerfile (stage {stage}) must carry "
        f"LABEL {LICENSE_LABEL}={_project_license()!r}, the license of pyproject.toml"
    )


def _ignored(patterns: list[str], path: str) -> bool:
    """The .dockerignore rule, for the few forms these files use: a name, a
    glob, `*` and `!` to bring a path back; the last pattern that matches the
    path or one of its parent folders wins. Not supported: `**` in the middle
    of a pattern (no .dockerignore of the images uses it)."""
    result = False
    parts = PurePosixPath(path).parts
    for pattern in patterns:
        negate = pattern.startswith("!")
        body = pattern.lstrip("!").strip("/")
        if any(
            fnmatchcase("/".join(parts[:n]), body)
            or fnmatchcase(parts[n - 1], body.removeprefix("**/"))
            for n in range(1, len(parts) + 1)
        ):
            result = not negate
    return result


def _dockerignore(directory: str) -> list[str]:
    path = REPOSITORY / "images" / directory / ".dockerignore"
    assert path.is_file(), (
        f"images/{directory} has no .dockerignore: the build context would "
        "hold secrets/, .env and every file next to the Dockerfile"
    )
    return [
        line.strip()
        for line in path.read_text("utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


@pytest.mark.parametrize("directory", IMAGE_DIRECTORIES)
def test_the_build_context_leaves_out_secrets_and_scratch_files(
    directory: str,
) -> None:
    patterns = _dockerignore(directory)
    for path in (
        "secrets/mongo_uri",
        ".env",
        ".git/HEAD",
        "pkg/__pycache__/x.pyc",
        "compose.example.yaml",
    ):
        if directory == "notebook-kernel" and path == "compose.example.yaml":
            continue
        assert _ignored(patterns, path), f"{path} must be in .dockerignore"


@pytest.mark.parametrize("directory", IMAGE_DIRECTORIES)
def test_the_dockerignore_keeps_every_file_the_dockerfile_copies(
    directory: str,
) -> None:
    patterns = _dockerignore(directory)
    sources: list[str] = []
    for line in re.sub(r"\\\n", " ", _dockerfile(directory)).splitlines():
        if line.startswith("COPY ") and "--from" not in line:
            sources.extend(line.split()[1:-1])
    assert sources, "the Dockerfile copies nothing from its context?"
    for source in sources:
        inside = source + "x.whl" if source.endswith("/") else source
        assert not _ignored(patterns, inside), (
            f".dockerignore leaves out {source}, which the Dockerfile copies"
        )
