"""Contract tests for the notebook kernel image and rootless Podman CI workflow."""

from __future__ import annotations

import re
from typing import Any

import yaml

from tests.support.process import REPOSITORY

WORKFLOW = REPOSITORY / ".github" / "workflows" / "notebook-image.yml"
CONTAINER_TEST_TARGET = "tests/notebook/process/test_container_engine.py"
PINNED_ACTION = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _load_workflow() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(flow: dict[str, Any]) -> dict[str, Any]:
    # YAML 1.1 parses bare `on:` as boolean True.
    triggers = next(
        value for key, value in flow.items() if key in ("on", True)
    )
    assert isinstance(triggers, dict)
    return triggers


def _podman_job(flow: dict[str, Any]) -> dict[str, Any]:
    jobs = flow.get("jobs", {})
    assert isinstance(jobs, dict)
    assert "podman" in jobs, (
        "notebook-image.yml must define a rootless 'podman' CI job"
    )
    job = jobs["podman"]
    assert isinstance(job, dict)
    condition = job.get("if")
    assert condition is not False, (
        "podman job must not be disabled with if: false"
    )
    if isinstance(condition, str):
        assert condition.strip().lower() != "false", (
            "podman job must not be disabled with if: 'false'"
        )
    return job


def _executable_lines(script: str) -> list[str]:
    """Return non-empty shell lines with full-line and trailing `# ...` comments stripped."""
    cleaned: list[str] = []
    for raw in script.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code = re.sub(r"\s+#.*$", "", stripped).strip()
        if code:
            cleaned.append(code)
    return cleaned


def _all_executable_lines(job: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for step in job.get("steps", []):
        if isinstance(step, dict) and isinstance(step.get("run"), str):
            lines.extend(_executable_lines(step["run"]))
    return lines


def _is_echo_or_printf(line: str) -> bool:
    return bool(re.match(r"^(echo|printf)\b", line))


def _has_failure_swallow(line: str) -> bool:
    return bool(re.search(r"(\|\|\s*true\b|;\s*true\b)", line))


def _verify_service_step(lines: list[str]) -> str:
    service_lines = [
        line
        for line in lines
        if re.search(r"\bpodman\s+system\s+service\b", line)
        and not _is_echo_or_printf(line)
    ]
    assert len(service_lines) == 1, (
        f"podman job must start `podman system service` once, found: {service_lines!r}"
    )
    line = service_lines[0]
    assert not re.search(r"\bsudo\b", line), (
        f"podman system service must run unprivileged (rootless), got: {line}"
    )
    assert not _has_failure_swallow(line), (
        f"podman system service must not swallow failures: {line}"
    )
    assert re.search(r"--time(?:=|\s+)0\b", line), (
        f"podman system service must pass --time=0 so it does not exit after 5s: {line}"
    )
    assert "</dev/null" in line, (
        f"backgrounded podman system service must redirect stdin from /dev/null: {line}"
    )
    assert "2>&1" in line, (
        f"backgrounded podman system service must redirect stdout/stderr to avoid hanging GHA: {line}"
    )
    assert line.endswith("&"), (
        f"podman system service must be backgrounded with '&': {line}"
    )

    joined = "\n".join(lines)
    assert "/run/user/$(id -u)" in joined, (
        "podman job must provide a /run/user/$(id -u) fallback when XDG_RUNTIME_DIR is unset"
    )
    assert "unix://" in joined, (
        "podman job must bind a unix:// socket in the user runtime directory"
    )

    # Extract the socket expression passed to `podman system service --time=0 <arg>`.
    match = re.search(
        r"\bpodman\s+system\s+service\s+--time(?:=|\s+)0\s+(\S+)", line
    )
    assert match is not None, (
        f"podman system service must pass a socket argument, got: {line}"
    )
    return match.group(1).strip("\"'")


def test_notebook_image_workflow_triggers_on_container_runtime_changes() -> (
    None
):
    """Changes to container runtime code and e2e tests trigger the notebook image workflow."""
    flow = _load_workflow()
    paths = _triggers(flow)["pull_request"]["paths"]
    assert "beanie/notebook/_container/**" in paths
    assert "tests/notebook/process/**" in paths
    assert "images/notebook-kernel/**" in paths
    assert "beanie/notebook/**" in paths
    assert ".github/workflows/notebook-image.yml" in paths


def test_rootless_podman_job_exists_on_linux_with_sha_pinned_actions() -> None:
    """The podman job runs on ubuntu-latest and pins every external action by 40-char SHA."""
    job = _podman_job(_load_workflow())
    assert job.get("runs-on") == "ubuntu-latest"
    timeout = job.get("timeout-minutes")
    assert isinstance(timeout, int)
    assert timeout > 0

    uses = [
        str(step["uses"])
        for step in job.get("steps", [])
        if isinstance(step, dict) and "uses" in step
    ]
    assert any(u.startswith("actions/checkout@") for u in uses)
    assert any(u.startswith("actions/setup-python@") for u in uses)
    for action in uses:
        if not action.startswith("./"):
            assert PINNED_ACTION.fullmatch(action), (
                f"unpinned action in podman job: {action}"
            )


def test_rootless_podman_job_installs_podman_and_starts_unprivileged_service() -> (
    None
):
    """The podman job installs Podman, starts rootless service with --time=0, and waits for it."""
    job = _podman_job(_load_workflow())
    lines = _all_executable_lines(job)

    install_lines = [
        line
        for line in lines
        if re.search(r"apt-get\s+install\b[^\n]*\bpodman\b", line)
        and not _is_echo_or_printf(line)
    ]
    assert install_lines, "podman job must install podman via apt-get"

    socket_arg = _verify_service_step(lines)

    has_readiness_wait = any(
        (re.search(r"\[\s*-S\b", line) or "podman --url" in line)
        and not _is_echo_or_printf(line)
        for line in lines
    )
    assert has_readiness_wait, (
        "podman job must wait for the rootless Podman Unix socket to become ready"
    )
    has_post_loop_info_check = any(
        re.match(r"^podman\s+--url\b.*\binfo\b", line)
        and not _has_failure_swallow(line)
        for line in lines
    )
    assert has_post_loop_info_check, (
        f"podman job must verify `podman --url {socket_arg} info` succeeds after the wait loop"
    )


def test_rootless_podman_job_loads_image_and_runs_container_e2e_tests() -> (
    None
):
    """The podman job puts the image in Podman's store, runs real e2e tests, and cleans up."""
    assert (REPOSITORY / CONTAINER_TEST_TARGET).is_file(), (
        f"container e2e test file is missing: {CONTAINER_TEST_TARGET}"
    )
    flow = _load_workflow()
    job = _podman_job(flow)
    steps = [s for s in job.get("steps", []) if isinstance(s, dict)]
    lines = _all_executable_lines(job)
    joined = "\n".join(lines)

    assert "beanie_core-" in joined, (
        "podman job must reference the built beanie_core wheel"
    )
    assert "./rust" in joined, (
        "podman job must build the beanie-core wheel from ./rust"
    )

    builds_with_podman = any(
        re.search(r"\bpodman\s+build\b", line) and not _is_echo_or_printf(line)
        for line in lines
    )
    transfers_docker_to_podman = (
        any(
            "images/notebook-kernel/build.py" in line
            and not _is_echo_or_printf(line)
            for line in lines
        )
        and any(
            re.search(r"\bdocker\s+save\b", line)
            and not _is_echo_or_printf(line)
            for line in lines
        )
        and any(
            re.search(r"\bpodman\s+load\b", line)
            and not _is_echo_or_printf(line)
            for line in lines
        )
    )
    assert builds_with_podman or transfers_docker_to_podman, (
        "podman job must build with `podman build` or transfer the built image via `docker save` + `podman load`"
    )

    socket_arg = _verify_service_step(lines)

    pytest_steps = [
        step
        for step in steps
        if isinstance(step.get("run"), str)
        and any(
            re.search(r"\bpytest\b", line)
            and CONTAINER_TEST_TARGET in line
            and not _is_echo_or_printf(line)
            for line in _executable_lines(step["run"])
        )
    ]
    assert len(pytest_steps) == 1, (
        f"podman job must run pytest on {CONTAINER_TEST_TARGET} in one step"
    )
    test_step = pytest_steps[0]
    for line in _executable_lines(str(test_step["run"])):
        if "pytest" in line:
            assert not _has_failure_swallow(line), (
                f"pytest command must not swallow failures: {line}"
            )

    step_env = test_step.get("env", {})
    assert isinstance(step_env, dict)
    image_env = str(step_env.get("BEANIE_TEST_NOTEBOOK_IMAGE", "")).strip()
    workflow_image = str(flow.get("env", {}).get("IMAGE", "")).strip()
    assert image_env, "BEANIE_TEST_NOTEBOOK_IMAGE must be non-empty"
    assert image_env in ("${{ env.IMAGE }}", workflow_image), (
        f"BEANIE_TEST_NOTEBOOK_IMAGE must match the built image tag, got: {image_env!r}"
    )

    yaml_docker_host = step_env.get("DOCKER_HOST")
    if yaml_docker_host is not None:
        assert "$" not in str(yaml_docker_host), (
            "DOCKER_HOST in YAML env must not use unexpanded shell variables"
        )
    exports_docker_host = any(
        f"DOCKER_HOST={socket_arg}" in line and "GITHUB_ENV" in line
        for line in lines
    )
    assert exports_docker_host, (
        f"start step must export expanded DOCKER_HOST={socket_arg} to GITHUB_ENV"
    )

    cleanup_steps = [
        step
        for step in steps
        if step.get("if") == "always()" and isinstance(step.get("run"), str)
    ]
    has_real_cleanup = any(
        re.search(r"\b(kill|pkill)\b", line) and not _is_echo_or_printf(line)
        for step in cleanup_steps
        for line in _executable_lines(step["run"])
    ) or any(re.match(r"^trap\b.*\bkill\b", line) for line in lines)
    assert has_real_cleanup, (
        "podman job must stop the background podman system service with kill/pkill in an if: always() step or trap"
    )
