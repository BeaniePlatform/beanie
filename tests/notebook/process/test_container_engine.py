"""Container e2e tests for Docker and rootless Podman via DockerExecutor.

Run against a real container engine socket (Docker or rootless Podman):
    DOCKER_HOST=unix:///run/user/1000/podman/podman.sock \
    BEANIE_TEST_NOTEBOOK_IMAGE=beanie-notebook:ci \
    pytest -m container tests/notebook/process/test_container_engine.py
"""

from __future__ import annotations

import asyncio
import os
import stat
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from beanie.notebook._container.bridge import Bridge
from beanie.notebook._container.engine import DockerExecutor
from beanie.notebook._container.limits import Limits
from beanie.notebook._container.profile import (
    ContainerSpec,
    build_spec,
    check_spec,
)

pytestmark = pytest.mark.container


def _test_image() -> str:
    image = os.environ.get("BEANIE_TEST_NOTEBOOK_IMAGE", "").strip()
    if not image:
        pytest.skip(
            "set BEANIE_TEST_NOTEBOOK_IMAGE to run container e2e tests"
        )
    return image


@asynccontextmanager
async def _running_bridge(
    limits: Limits | None = None,
) -> AsyncIterator[tuple[Bridge, ContainerSpec]]:
    image = _test_image()
    session_id = uuid.uuid4().hex[:12]
    spec = build_spec(
        session=session_id,
        person="ci-tester",
        runner_id="ci-podman",
        image=image,
        limits=limits or Limits(),
    )
    check_spec(spec, require_digest=False)

    executor = DockerExecutor(socket=os.environ.get("DOCKER_HOST") or None)
    handle = await executor.start(spec)
    stopped: list[str] = []

    async def on_stop(reason: str) -> None:
        await asyncio.sleep(0)
        stopped.append(reason)

    channel = await executor.attach(handle)
    bridge = Bridge(channel, on_stop=on_stop)
    try:
        await bridge.start(timeout=20.0)
        yield bridge, spec
    finally:
        await bridge.close()
        await executor.stop(handle)


def _text_output(outputs: list[dict[str, object]]) -> str:
    return "\n".join(
        str(item.get("text", ""))
        for item in outputs
        if isinstance(item, dict) and item.get("text") is not None
    )


async def test_container_attach_stream_executes_cell_and_returns_output() -> (
    None
):
    """Framed attach stream starts the kernel, executes a cell, and returns its output."""
    async with _running_bridge() as (bridge, _spec):
        result = await bridge.run(
            "c-hello", "print('hello-podman'); 6 * 7", 15
        )
        assert result.status == "ok"
        rendered = _text_output(result.outputs)
        assert "hello-podman" in rendered
        assert "42" in rendered


async def test_container_enforces_no_new_privileges_and_seccomp() -> None:
    """Running container has NoNewPrivs=1 and Seccomp filter mode (2)."""
    code = (
        "from pathlib import Path\n"
        "lines = {}\n"
        "for line in Path('/proc/self/status').read_text().splitlines():\n"
        "    if line.startswith(('NoNewPrivs:', 'Seccomp:')):\n"
        "        k, v = line.split(':', 1)\n"
        "        lines[k] = v.strip()\n"
        'print(f\'NNP={lines.get("NoNewPrivs")} SEC={lines.get("Seccomp")}\')\n'
    )
    async with _running_bridge() as (bridge, _spec):
        result = await bridge.run("c-sec", code, 15)
        assert result.status == "ok"
        rendered = _text_output(result.outputs)
        assert "NNP=1" in rendered
        assert "SEC=2" in rendered


async def test_container_mounts_tmpfs_with_expected_flags_and_ownership() -> (
    None
):
    """Both /work and /tmp are mounted noexec,nosuid,nodev with expected owner and mode."""
    code = (
        "import os, stat\n"
        "from pathlib import Path\n"
        "mounts = {}\n"
        "for line in Path('/proc/self/mountinfo').read_text().splitlines():\n"
        "    parts = line.split()\n"
        "    if len(parts) >= 6 and parts[4] in ('/work', '/tmp'):\n"
        "        mounts[parts[4]] = parts[5]\n"
        "for target in ('/work', '/tmp'):\n"
        "    st = os.stat(target)\n"
        "    print(target, st.st_uid, st.st_gid, oct(stat.S_IMODE(st.st_mode)), mounts.get(target, ''))\n"
    )
    async with _running_bridge() as (bridge, _spec):
        result = await bridge.run("c-tmpfs", code, 15)
        assert result.status == "ok"
        rendered = _text_output(result.outputs)
        for line_prefix, expected_mode in (
            ("/work 10001 10001", oct(stat.S_IMODE(0o700))),
            ("/tmp 10001 10001", oct(stat.S_IMODE(0o1777))),
        ):
            matching = [
                line
                for line in rendered.splitlines()
                if line.startswith(line_prefix)
            ]
            assert len(matching) == 1, f"missing {line_prefix} in {rendered!r}"
            assert expected_mode in matching[0]
            for flag in ("noexec", "nosuid", "nodev"):
                assert flag in matching[0]


async def test_container_applies_cgroup_v2_pids_and_memory_limits() -> None:
    """Under cgroup v2, pids.max and memory.max match the ContainerSpec limits."""
    code = (
        "from pathlib import Path\n"
        "pids = Path('/sys/fs/cgroup/pids.max')\n"
        "mem = Path('/sys/fs/cgroup/memory.max')\n"
        "if pids.is_file() and mem.is_file():\n"
        "    print('CGROUP2', pids.read_text().strip(), mem.read_text().strip())\n"
        "else:\n"
        "    print('NO_CGROUP2')\n"
    )
    async with _running_bridge(Limits(pids=64, memory_mb=256)) as (
        bridge,
        spec,
    ):
        result = await bridge.run("c-cgroup", code, 15)
        assert result.status == "ok"
        rendered = _text_output(result.outputs)
        if "NO_CGROUP2" in rendered:
            pytest.skip("cgroup v2 files not exposed in container")
        expected = f"CGROUP2 {spec.pids_limit} {spec.memory_bytes}"
        assert expected in rendered
