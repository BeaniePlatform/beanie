"""The release workflows keep their promises (#737, #738): a release goes out
only after the SBOMs are made, and the files are signed where they are built.
The workflows cannot run here, so this reads the YAML and fails when a step
or a permission that the promises need is taken away."""

import re
from typing import Any

import pytest
import yaml

from tests.support.process import REPOSITORY

FLOWS = REPOSITORY / ".github" / "workflows"


def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((FLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def uses(job: dict[str, Any]) -> list[str]:
    return [str(step["uses"]) for step in job["steps"] if "uses" in step]


def step_of(job: dict[str, Any], action: str) -> dict[str, Any]:
    found = [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith(action)
    ]
    assert len(found) == 1, f"{action}: {len(found)} steps"
    return found[0]


def order(job: dict[str, Any], *actions: str) -> list[int]:
    names = uses(job)
    return [
        next(i for i, name in enumerate(names) if name.startswith(action))
        for action in actions
    ]


@pytest.fixture
def publish() -> dict[str, Any]:
    return load("github-actions-publish-project.yml")


@pytest.fixture
def core() -> dict[str, Any]:
    return load("beanie-core-release.yml")


def test_the_publish_waits_for_the_sbom_workflow(publish):
    assert publish["jobs"]["sbom"]["uses"] == "./.github/workflows/sbom.yml"
    assert (
        publish["jobs"]["licenses"]["uses"]
        == "./.github/workflows/licenses.yml"
    )
    assert publish["jobs"]["licenses"]["with"]["release"] is True
    assert (
        publish["jobs"]["licenses"]["with"]["ref"]
        == "refs/tags/${{ inputs.tag }}"
    )
    assert publish["jobs"]["publish_project"]["needs"] == ["sbom", "licenses"]
    assert (
        publish["jobs"]["sbom"]["with"]["ref"] == "refs/tags/${{ inputs.tag }}"
    )


def test_the_publish_job_can_sign_and_signs_before_it_uploads(publish):
    job = publish["jobs"]["publish_project"]
    assert job["permissions"]["attestations"] == "write"
    assert job["permissions"]["id-token"] == "write"
    provenance, sbom, upload = order(
        job,
        "actions/attest-build-provenance",
        "actions/attest-sbom",
        "pypa/gh-action-pypi-publish",
    )
    assert provenance < upload
    assert sbom < upload
    assert step_of(job, "pypa/gh-action-pypi-publish")["with"]["attestations"]


def test_the_publish_signs_the_package_and_the_sboms(publish):
    job = publish["jobs"]["publish_project"]
    subjects = step_of(job, "actions/attest-build-provenance")["with"][
        "subject-path"
    ]
    assert "dist/*" in subjects
    assert "sboms/*.cdx.json" in subjects
    sbom = step_of(job, "actions/attest-sbom")["with"]
    assert sbom["subject-path"] == "dist/*.whl"
    assert sbom["sbom-path"].endswith("sbom-python-core.cdx.json")


def test_the_core_release_signs_before_it_publishes(core):
    assert (
        core["jobs"]["licenses"]["uses"] == "./.github/workflows/licenses.yml"
    )
    assert core["jobs"]["licenses"]["with"]["release"] is True
    assert (
        core["jobs"]["licenses"]["with"]["ref"]
        == "refs/tags/${{ inputs.tag }}"
    )
    build = core["jobs"]["build"]
    assert build["needs"] == ["sbom", "licenses"]
    assert build["permissions"]["attestations"] == "write"
    assert not any(
        name.startswith("pypa/gh-action-pypi-publish") for name in uses(build)
    )
    subjects = step_of(build, "actions/attest-build-provenance")["with"][
        "subject-path"
    ]
    assert "rust/dist/*" in subjects
    assert "sboms/*.cdx.json" in subjects
    sbom = step_of(build, "actions/attest-sbom")["with"]
    assert sbom["sbom-path"].endswith("sbom-beanie-core.cdx.json")

    pub = core["jobs"]["publish"]
    assert pub["needs"] == "build"
    assert pub["environment"] == "pypi"
    assert pub["permissions"]["id-token"] == "write"
    assert step_of(pub, "pypa/gh-action-pypi-publish")["with"]["attestations"]


@pytest.mark.parametrize(
    "name", ["github-actions-publish-project.yml", "beanie-core-release.yml"]
)
def test_only_the_owner_starts_a_release(name):
    jobs = load(name)["jobs"]
    for job in jobs.values():
        condition = str(job["if"])
        assert "github.actor" not in condition
        assert "||" not in condition
        clauses = {part.strip() for part in condition.split("&&")}
        assert clauses == {
            "github.triggering_actor == 'roman-right'",
            "github.ref == 'refs/heads/main'",
        }


def test_both_release_workflows_require_a_protected_environment(publish, core):
    assert publish["jobs"]["publish_project"]["environment"] == "pypi"
    assert core["jobs"]["build"]["environment"] == "release"


def test_publishing_docs_describe_both_release_environments():
    text = (REPOSITORY / "docs" / "project" / "publishing.md").read_text(
        encoding="utf-8"
    )
    assert "`pypi`" in text
    assert "`release`" in text
    assert "reviewer" in text.lower()
    assert "main" in text


PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def test_every_external_github_action_is_pinned_to_a_full_commit_sha():
    unpinned: list[tuple[str, str]] = []
    for path in sorted(FLOWS.glob("*.yml")):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(flow, dict)
        for job in flow.get("jobs", {}).values():
            if not isinstance(job, dict):
                continue
            job_uses = job.get("uses")
            if isinstance(job_uses, str) and not job_uses.startswith("./"):
                if not PINNED_ACTION.fullmatch(job_uses):
                    unpinned.append((path.name, job_uses))
            for step in job.get("steps", []):
                if not isinstance(step, dict):
                    continue
                step_uses = step.get("uses")
                if isinstance(step_uses, str) and not step_uses.startswith(
                    "./"
                ):
                    if not PINNED_ACTION.fullmatch(step_uses):
                        unpinned.append((path.name, step_uses))
    assert not unpinned, f"unpinned GitHub Actions: {unpinned}"


def test_dependabot_keeps_pinned_github_actions_up_to_date():
    dependabot_path = REPOSITORY / ".github" / "dependabot.yml"
    assert dependabot_path.is_file(), ".github/dependabot.yml is missing"
    config = yaml.safe_load(dependabot_path.read_text(encoding="utf-8"))
    assert isinstance(config, dict)
    assert config.get("version") == 2
    updates = config.get("updates", [])
    matching = [
        entry
        for entry in updates
        if isinstance(entry, dict)
        and entry.get("package-ecosystem") == "github-actions"
        and entry.get("directory") == "/"
    ]
    assert len(matching) == 1
    schedule = matching[0].get("schedule")
    assert isinstance(schedule, dict)
    assert schedule.get("interval") in {"daily", "weekly", "monthly"}


def test_the_sbom_workflow_can_be_called_with_a_ref():
    flow = load("sbom.yml")
    # `on:` is read as the boolean True by YAML 1.1
    triggers = next(
        value for key, value in flow.items() if key in ("on", True)
    )
    assert triggers["workflow_call"]["inputs"]["ref"]["default"] == ""
    for job in flow["jobs"].values():
        checkout = step_of(job, "actions/checkout")
        assert checkout["with"]["ref"] == "${{ inputs.ref }}"
