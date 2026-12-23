"""What the workflows promise holds in the repository (audit S6-402, 403, 406).

The workflows cannot run here, so this reads the YAML and the tree: it fails
when a workflow runs a test file that is not there, when the groups of the
audit and of the SBOM leave an extra out, or when a workflow does not say what
its token may do. A workflow or a step that is taken out on purpose is not an
error of these tests. The other half of S6-402 (a server image that no
workflow builds or tests) is a recorded gap: only the path half is read here.
"""

import re
import tomllib
from typing import Any

import yaml

from tests.support.process import REPOSITORY

FLOWS = REPOSITORY / ".github" / "workflows"
# extras that are tools of the project, not something a user installs
TOOLS = {"test", "doc", "ci"}
# a file of the repository that a workflow, a script or a page runs: a test
# module, a script or a Dockerfile (never an output folder or a glob)
NAMED_PATH = re.compile(
    r"(?<![\w/.-])(tests/[A-Za-z0-9_./-]*(?:\.py|\.sh|Dockerfile))(?![\w/.-])"
)
# folders and files that follow `pytest` (up to the first option) and paths
# written under `$root/`; `paths:` globs and output folders are not read
AFTER_PYTEST = re.compile(r"\bpytest\b([^\n]*)")
UNDER_ROOT = re.compile(r"\$root/(tests/[A-Za-z0-9_./-]+)")
OTHER_TEXTS = ["docs/batteries/docker-images.md"]


def load(name: str) -> dict[Any, Any]:
    data = yaml.safe_load((FLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{name} is not a mapping"
    return data


def extras_of(text: str) -> set[str]:
    names: set[str] = set()
    for group in re.findall(r"\[([^\]]*)\]", text):
        names.update(part.strip() for part in group.split(",") if part.strip())
    return names


def group_extras(name: str, job: str) -> set[str]:
    """The extras named in the matrix of a job; a changed shape of the matrix
    is said in words."""
    jobs = load(name).get("jobs") or {}
    assert job in jobs, f"{name} has no job {job!r}; jobs: {sorted(jobs)}"
    matrix = (jobs[job].get("strategy") or {}).get("matrix") or {}
    groups = matrix.get("group")
    shape = f"{name} job {job!r} has no `strategy.matrix.group` list"
    assert isinstance(groups, list), shape
    assert groups, shape
    names: set[str] = set()
    for group in groups:
        assert "extras" in group, f"{name}: a group has no `extras`: {group}"
        names |= extras_of(group["extras"])
    return names


def test_every_workflow_says_what_its_token_may_do() -> None:
    names = sorted(path.name for path in FLOWS.glob("*.yml"))
    without = []
    for name in names:
        flow = load(name)
        if "permissions" not in flow:
            without.append(name)
    assert without == [], (
        f"{without} have no top-level `permissions:` (job rights alone are "
        "not enough: a job added later gets the default of the repository, "
        "read and write). Write `permissions: contents: read` at the top "
        "and widen it per job"
    )


def named_paths(text: str) -> set[str]:
    found = set(NAMED_PATH.findall(text)) | set(UNDER_ROOT.findall(text))
    for line in AFTER_PYTEST.findall(text):
        for word in line.split():
            if word.startswith("-"):
                break
            if word.startswith("tests/"):
                found.add(word.rstrip("/"))
    return found


def test_a_test_file_named_by_a_workflow_or_the_image_page_exists() -> None:
    sources = [
        path.relative_to(REPOSITORY).as_posix()
        for path in sorted(FLOWS.glob("*.yml"))
    ] + [name for name in OTHER_TEXTS if (REPOSITORY / name).exists()]
    missing: dict[str, list[str]] = {}
    for source in sources:
        text = (REPOSITORY / source).read_text(encoding="utf-8")
        gone = sorted(
            {
                found
                for found in named_paths(text)
                if not (REPOSITORY / found).exists()
            }
        )
        if gone:
            missing[source] = gone
    assert missing == {}, f"files that are named and not there: {missing}"


def test_the_audit_and_the_sbom_cover_every_extra_a_user_can_install() -> None:
    project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))
    runtime = set(project["project"]["optional-dependencies"]) - TOOLS
    left_out = {}
    for name, job in (("audit.yml", "pip-audit"), ("sbom.yml", "python")):
        if not (FLOWS / name).exists():
            continue  # taken out on purpose: nothing to cover
        gone = runtime - group_extras(name, job)
        if gone:
            left_out[name] = sorted(gone)
    assert left_out == {}, f"extras left out of the groups: {left_out}"
