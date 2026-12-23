"""The license scan runs in CI and in the way the docs tell (BEANI-1937).

The workflow cannot run here, so this reads the YAML: it fails when the scan
is taken out, when it may not fail the build, when an extra of pyproject.toml
is left out of every group, or when the report is not kept.
"""

import re
import tomllib
from typing import Any

import yaml

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
FLOW = ROOT / ".github" / "workflows" / "licenses.yml"
# extras that are tools of the project: scanned with the tools profile
TOOLS = {"test", "doc", "ci"}


def load() -> dict[Any, Any]:
    data = yaml.safe_load(FLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def triggers_of(flow: dict[Any, Any]) -> dict[str, Any]:
    """The `on:` of a workflow (YAML 1.1 reads the key `on` as True)."""
    found = flow["on"] if "on" in flow else flow[True]
    assert isinstance(found, dict)
    return found


def extras_of(text: str) -> set[str]:
    found = set(re.findall(r"\[([^\]]*)\]", text))
    names: set[str] = set()
    for group in found:
        names.update(part.strip() for part in group.split(",") if part.strip())
    return names


def group_extras(job: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for group in job["strategy"]["matrix"]["group"]:
        names |= extras_of(group["extras"])
    return names


def test_the_scan_runs_on_a_pull_request_on_a_schedule_and_by_hand():
    flow = load()
    triggers = triggers_of(flow)
    paths = triggers["pull_request"]["paths"]
    for needed in (
        "pyproject.toml",
        "scripts/licenses/license-policy.toml",
        "scripts/licenses/license-exceptions.toml",
        "scripts/scan_licenses.py",
        ".github/workflows/licenses.yml",
    ):
        assert needed in paths
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    assert "workflow_call" in triggers


def test_every_extra_is_scanned_in_some_group():
    flow = load()
    runtime = group_extras(flow["jobs"]["runtime"])
    tools = group_extras(flow["jobs"]["tools"])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    every = set(project["project"]["optional-dependencies"])
    assert every - runtime - tools == set(), "an extra is not scanned"
    assert (runtime | tools) - every == set(), "an extra that does not exist"
    assert tools <= TOOLS
    assert not runtime & TOOLS


def test_the_scan_can_fail_the_build_and_keeps_its_report():
    flow = load()
    for name, profile in (("runtime", "runtime"), ("tools", "tools")):
        job = flow["jobs"][name]
        assert "continue-on-error" not in job
        scans = [
            step
            for step in job["steps"]
            if "scripts/scan_licenses.py" in str(step.get("run", ""))
        ]
        assert len(scans) == 1
        assert "continue-on-error" not in scans[0]
        command = scans[0]["run"]
        assert f"--profile {profile}" in command
        assert "--python target/bin/python" in command
        assert "--report-md" in command
        assert "--report-json" in command
        uploads = [
            step
            for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/upload-artifact")
        ]
        assert len(uploads) == 1
        assert uploads[0].get("if") == "${{ always() }}"


def test_the_environment_holds_only_beanie_and_the_group():
    flow = load()
    for name in ("runtime", "tools"):
        job = flow["jobs"][name]
        text = "\n".join(str(step.get("run", "")) for step in job["steps"])
        assert "python -m venv target" in text
        assert "target/bin/pip install ./rust" in text


def test_the_docs_tell_how_to_run_the_scan_and_where_the_policy_is():
    text = (ROOT / "docs" / "project" / "development.md").read_text(
        encoding="utf-8"
    )
    assert "python scripts/scan_licenses.py" in text
    assert "scripts/licenses/license-policy.toml" in text
    assert "scripts/licenses/license-exceptions.toml" in text
    assert "maintainer" in text.lower()


def test_the_files_inside_the_wheel_are_scanned_by_a_job():
    flow = load()
    job = flow["jobs"]["vendored"]
    assert "continue-on-error" not in job
    scans = [
        step
        for step in job["steps"]
        if "scripts/scan_licenses.py" in str(step.get("run", ""))
    ]
    assert len(scans) == 1
    assert "--only-vendored" in scans[0]["run"]
    assert "--report-md" in scans[0]["run"]
    uploads = [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact")
    ]
    assert len(uploads) == 1
    assert uploads[0].get("if") == "${{ always() }}"


def test_a_change_of_a_shipped_file_or_its_list_starts_the_scan():
    flow = load()
    triggers = triggers_of(flow)
    paths = triggers["pull_request"]["paths"]
    assert "third_party/vendored.json" in paths
    assert "beanie/**/static/**" in paths
    assert "beanie/charts/fonts/**" in paths


def test_the_docs_tell_about_the_list_of_vendored_files():
    text = (ROOT / "docs" / "project" / "development.md").read_text(
        encoding="utf-8"
    )
    assert "third_party/vendored.json" in text
    assert "--only-vendored" in text


def test_a_release_can_ask_for_no_pending_packages():
    flow = load()
    triggers = triggers_of(flow)
    release = triggers["workflow_call"]["inputs"]["release"]
    assert release["type"] == "boolean"
    assert release["default"] is False
    runtime = flow["jobs"]["runtime"]
    scan = next(
        step["run"]
        for step in runtime["steps"]
        if "scripts/scan_licenses.py" in str(step.get("run", ""))
    )
    assert "inputs.release" in scan
    assert "--release" in scan


def test_the_docs_tell_about_pending_packages_and_the_baseline():
    text = (ROOT / "docs" / "project" / "development.md").read_text(
        encoding="utf-8"
    )
    assert "pending" in text
    assert "--release" in text
    assert "scripts/licenses/license-baseline.toml" in text
