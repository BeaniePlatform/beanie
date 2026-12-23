"""Feature tests for notebook runner HTTP boundary, limits validation,
and RunnerClient / RunnerPool error and lifecycle handling."""

from __future__ import annotations

from typing import Any

import httpx2
import pytest

from beanie.exceptions import ContainerError
from beanie.notebook._container.fake import FakeExecutor
from beanie.notebook._container.http import RunnerClient, build_app
from beanie.notebook._container.limits import (
    DEFAULTS,
    Limits,
    capped,
)
from beanie.notebook._container.pool import RunnerPool
from beanie.notebook._container.profile import (
    ContainerSpec,
    build_spec,
    check_spec,
)
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.sessions import RunnerConfig
from beanie.platform.admin._notebook_container import (
    ContainerNotebooks,
    NotebookGateway,
)

pytestmark = pytest.mark.feature

DIGEST_IMAGE = "beanie-notebook@sha256:" + "a" * 64
RUNNER_TOKEN = "test-runner-token-value-1234567890"
AUTH_HEADERS = {"Authorization": f"Bearer {RUNNER_TOKEN}"}
PROFILE_HINT = "This is a bug in the runner, not in your settings."
UPDATE_HINT = "Update the panel and the runner to the same version of beanie."


class _NullPanel:
    async def event(self, event: dict[str, Any]) -> None:
        return None


def _make_runner() -> Runner:
    executor = FakeExecutor(kernel=True)
    config = RunnerConfig(
        runner_id="runner-a",
        images={"default": DIGEST_IMAGE},
    )
    return Runner(executor, config, _NullPanel())


def _sample_spec() -> ContainerSpec:
    return build_spec(
        session="sess-a",
        person="alice",
        runner_id="runner-a",
        image=DIGEST_IMAGE,
        limits=Limits(),
    )


# -- Limits integer validation and tmpfs size check ---------------------------


@pytest.mark.parametrize(
    "field_name,bad_value",
    [
        ("memory_mb", 0.5),
        ("memory_mb", 1.0),
        ("memory_mb", 1.5),
        ("work_mb", 0.5),
        ("tmp_mb", 0.9),
        ("pids", 0.5),
        ("pids", 1.0),
        ("per_person", 0.5),
        ("total", 0.5),
    ],
)
def test_capped_refuses_fractional_integer_limits(
    field_name: str,
    bad_value: float,
) -> None:
    """Integer container limits refuse float values instead of truncating to zero."""
    kwargs: dict[str, Any] = {field_name: bad_value}
    asked = Limits(**kwargs)
    with pytest.raises(ContainerError) as exc_info:
        capped(asked, DEFAULTS, DEFAULTS)

    error = exc_info.value
    assert error.beanie_code == "limit"
    assert field_name in str(error)
    assert "whole number" in str(error).lower()
    assert error.beanie_hint is not None
    assert "or leave it out." in error.beanie_hint


@pytest.mark.parametrize(
    "field_name,bad_cap",
    [
        ("memory_mb", 0),
        ("pids", -1),
        ("work_mb", 0.5),
        ("cpus", 0.0),
        ("cell_seconds", -5.0),
    ],
)
def test_capped_validates_runner_caps(
    field_name: str,
    bad_cap: float,
) -> None:
    """Invalid runner caps are refused loudly instead of silently clamping to zero or negative."""
    kwargs: dict[str, Any] = {field_name: bad_cap}
    caps = Limits(**kwargs)
    with pytest.raises(ContainerError) as exc_info:
        capped(None, DEFAULTS, caps)

    error = exc_info.value
    assert error.beanie_code == "limit"
    assert field_name in str(error)
    assert (
        "above zero" in str(error).lower()
        or "whole number" in str(error).lower()
    )
    assert error.beanie_hint is not None
    assert "or leave it out." in error.beanie_hint


@pytest.mark.parametrize(
    "bad_size",
    [
        "rw,noexec,nosuid,nodev,size=0m,uid=10001,gid=10001,mode=0700",
        "rw,noexec,nosuid,nodev,size=0,uid=10001,gid=10001,mode=0700",
        "rw,noexec,nosuid,nodev,size=-1m,uid=10001,gid=10001,mode=0700",
        "rw,noexec,nosuid,nodev,size=abc,uid=10001,gid=10001,mode=0700",
    ],
)
def test_check_spec_refuses_zero_or_invalid_tmpfs_size(bad_size: str) -> None:
    """check_spec rejects tmpfs mounts with zero, negative, or non-numeric size=."""
    spec = _sample_spec().model_copy(
        update={
            "tmpfs": (
                ("/work", bad_size),
                (
                    "/tmp",
                    "rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=1777",
                ),
            )
        }
    )
    with pytest.raises(ContainerError) as exc_info:
        check_spec(spec, require_digest=True)

    error = exc_info.value
    assert error.beanie_code == "profile"
    assert error.beanie_hint == PROFILE_HINT
    assert "tmpfs /work" in str(error)
    assert "size" in str(error).lower()


@pytest.mark.parametrize(
    "bad_limits,expected_fragment",
    [
        ({"work_mb": 0.5, "tmp_mb": 0.9}, "work_mb"),
        ({"pids": 0.5}, "pids"),
        ({"pids": 1.0}, "pids"),
        ({"pids": 1.5}, "pids"),
        ({"memory_mb": 0.5}, "memory_mb"),
        ({"pids": "64"}, "pids"),
        ({"pids": True}, "pids"),
        ({"pids": 10**400}, "pids"),
        ({"cpus": 0}, "cpus"),
        ({"cpus": -1}, "cpus"),
        ({"unknown_limit": 10}, "unknown_limit"),
        ("not-a-dict", "limits"),
        ([1, 2, 3], "limits"),
    ],
)
async def test_http_start_refuses_fractional_huge_or_wrong_type_limits(
    bad_limits: Any,
    expected_fragment: str,
) -> None:
    """POST /sessions returns 400 ContainerError for fractional, huge, or wrong-type limits."""
    runner = _make_runner()
    app = build_app(runner, RUNNER_TOKEN)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as client:
            response = await client.post(
                "/sessions",
                json={
                    "person": "alice",
                    "notebook": "nb-one",
                    "limits": bad_limits,
                },
                headers=AUTH_HEADERS,
            )
        assert response.status_code == 400
        body = response.json()
        assert body["error"]["code"] == "request"
        assert expected_fragment in body["error"]["message"].lower()
        assert (
            "or leave it out." in body["error"]["hint"]
            or body["error"]["hint"] == UPDATE_HINT
        )
    finally:
        await runner.close()


# -- Runner HTTP boundary validation ------------------------------------------


@pytest.mark.parametrize(
    "extra_payload,expected_field",
    [
        ({"image": 123}, "image"),
        ({"image": ""}, "image"),
    ],
)
async def test_http_start_refuses_wrong_type_image(
    extra_payload: dict[str, Any],
    expected_field: str,
) -> None:
    """POST /sessions rejects wrong-type image instead of silently replacing it."""
    runner = _make_runner()
    app = build_app(runner, RUNNER_TOKEN)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as client:
            response = await client.post(
                "/sessions",
                json={
                    "person": "alice",
                    "notebook": "nb-one",
                    **extra_payload,
                },
                headers=AUTH_HEADERS,
            )
        assert response.status_code == 400
        body = response.json()
        assert body["error"]["code"] == "request"
        assert expected_field in body["error"]["message"].lower()
        assert body["error"]["hint"] == UPDATE_HINT
    finally:
        await runner.close()


@pytest.mark.parametrize(
    "raw_body",
    [
        b"{not valid json",
        b"[1, 2, 3]",
        b'"just a string"',
    ],
)
async def test_http_routes_refuse_malformed_or_non_object_json_bodies(
    raw_body: bytes,
) -> None:
    """POST routes reject malformed or non-object JSON bodies with a JSON-specific 400 error."""
    runner = _make_runner()
    app = build_app(runner, RUNNER_TOKEN)
    json_headers = {**AUTH_HEADERS, "Content-Type": "application/json"}
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as client:
            started = await client.post(
                "/sessions",
                json={"person": "alice", "notebook": "nb-one"},
                headers=AUTH_HEADERS,
            )
            assert started.status_code == 201
            session_id = started.json()["session"]

            for path in (
                "/sessions",
                f"/sessions/{session_id}/cells",
            ):
                response = await client.post(
                    path,
                    content=raw_body,
                    headers=json_headers,
                )
                assert response.status_code == 400
                body = response.json()
                assert body["error"]["code"] == "request"
                assert "json" in body["error"]["message"].lower()
                assert body["error"]["hint"] == UPDATE_HINT
    finally:
        await runner.close()


async def test_http_delete_refuses_unknown_stop_reason_and_negative_after() -> (
    None
):
    """DELETE refuses unknown reason; GET /output refuses negative after; cells refuses huge timeout."""
    runner = _make_runner()
    app = build_app(runner, RUNNER_TOKEN)
    try:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://runner",
        ) as client:
            started = await client.post(
                "/sessions",
                json={
                    "person": "alice",
                    "notebook": "nb-one",
                    "image": "default",
                    "limits": {"memory_mb": 256, "cpus": None},
                },
                headers=AUTH_HEADERS,
            )
            assert started.status_code == 201
            session_id = started.json()["session"]

            huge_timeout = await client.post(
                f"/sessions/{session_id}/cells",
                json={
                    "person": "alice",
                    "cell": "cell-a",
                    "code": "1 + 1",
                    "timeout": 10**400,
                },
                headers=AUTH_HEADERS,
            )
            assert huge_timeout.status_code == 400
            assert huge_timeout.json()["error"]["code"] == "request"
            assert "timeout" in huge_timeout.json()["error"]["message"].lower()
            assert huge_timeout.json()["error"]["hint"] == UPDATE_HINT

            bad_delete_person = await client.delete(
                "/sessions",
                params={"person": "alice", "reason": "bogus"},
                headers=AUTH_HEADERS,
            )
            assert bad_delete_person.status_code == 400
            assert bad_delete_person.json()["error"]["code"] == "request"
            assert (
                "unknown stop reason"
                in bad_delete_person.json()["error"]["message"]
            )
            assert bad_delete_person.json()["error"]["hint"]

            bad_delete = await client.delete(
                f"/sessions/{session_id}",
                params={"person": "alice", "reason": "anything at all"},
                headers=AUTH_HEADERS,
            )
            assert bad_delete.status_code == 400
            assert bad_delete.json()["error"]["code"] == "request"
            assert "reason" in bad_delete.json()["error"]["message"].lower()
            assert "stop" in bad_delete.json()["error"]["hint"].lower()

            for bad_after in ("-1", "abc"):
                bad_output = await client.get(
                    f"/sessions/{session_id}/output",
                    params={
                        "person": "alice",
                        "cell": "cell-a",
                        "after": bad_after,
                    },
                    headers=AUTH_HEADERS,
                )
                assert bad_output.status_code == 400
                assert bad_output.json()["error"]["code"] == "request"
                assert "after" in bad_output.json()["error"]["message"].lower()
                assert bad_output.json()["error"]["hint"] == UPDATE_HINT

            ok_output = await client.get(
                f"/sessions/{session_id}/output",
                params={"person": "alice", "cell": "cell-a", "after": "0"},
                headers=AUTH_HEADERS,
            )
            assert ok_output.status_code == 200
            assert ok_output.json() == {"items": []}

            # Session is still alive after all rejected requests, then stops cleanly
            still_alive = await client.get(
                f"/sessions/{session_id}",
                params={"person": "alice"},
                headers=AUTH_HEADERS,
            )
            assert still_alive.status_code == 200
            stopped = await client.delete(
                f"/sessions/{session_id}",
                params={"person": "alice", "reason": "stop"},
                headers=AUTH_HEADERS,
            )
            assert stopped.status_code == 204
    finally:
        await runner.close()


@pytest.mark.parametrize(
    "bad_timeout", [-1.0, 0.0, float("nan"), True, 10**400]
)
async def test_runner_run_directly_refuses_non_positive_or_invalid_timeout(
    bad_timeout: Any,
) -> None:
    """Runner.run rejects negative, zero, NaN, bool, or huge timeouts without killing the session."""
    runner = _make_runner()
    try:
        started = await runner.start("alice", "nb-one")
        handle = started["session"]

        with pytest.raises(ContainerError) as exc_info:
            await runner.run(handle, "alice", "cell-a", "1 + 1", bad_timeout)

        error = exc_info.value
        assert error.beanie_code == "request"
        assert "timeout" in str(error).lower()
        assert "above zero" in str(error).lower()
        assert error.beanie_hint is not None
        assert "above zero" in error.beanie_hint.lower() or (
            "seconds" in error.beanie_hint.lower()
        )
        # Session must still be running after the rejected call
        assert runner.status(handle, "alice")["state"] == "running"
    finally:
        await runner.close()


# -- RunnerClient non-JSON, 204, redirect, and close lifecycle ----------------


async def test_runner_client_wraps_non_json_success_and_accepts_empty_no_content() -> (
    None
):
    """RunnerClient raises ContainerError on non-JSON 200 while still accepting 204 No Content."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/health":
            return httpx2.Response(
                200,
                content=b"<html>proxy page</html>",
                headers={"content-type": "text/html"},
            )
        return httpx2.Response(204)

    http_client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), base_url="http://runner"
    )
    client = RunnerClient("http://runner", RUNNER_TOKEN, client=http_client)
    try:
        await client.stop("sess-a", "alice", "stop")
        await client.renew("sess-a", "alice")
        await client.cancel("sess-a", "alice")

        with pytest.raises(ContainerError) as exc_info:
            await client.health()

        error = exc_info.value
        assert error.beanie_code == "runner"
        assert "answered something odd" in str(error).lower()
        assert error.beanie_hint is not None
        assert "notebook-runner" in error.beanie_hint.lower()
    finally:
        await http_client.aclose()


async def test_runner_client_refuses_redirect_status_on_stop_and_renew() -> (
    None
):
    """RunnerClient treats 3xx redirects as ContainerError instead of silent success."""
    transport = httpx2.MockTransport(
        lambda _request: httpx2.Response(
            302,
            headers={"location": "https://runner/sessions/s"},
        )
    )
    http_client = httpx2.AsyncClient(
        transport=transport, base_url="http://runner"
    )
    client = RunnerClient("http://runner", RUNNER_TOKEN, client=http_client)
    try:
        with pytest.raises(ContainerError) as stop_exc:
            await client.stop("sess-a", "alice", "revoked")
        assert stop_exc.value.beanie_code == "runner"
        assert "302" in str(stop_exc.value)
        assert stop_exc.value.beanie_hint is not None
        assert "redirect" in stop_exc.value.beanie_hint.lower()

        with pytest.raises(ContainerError) as renew_exc:
            await client.renew("sess-a", "alice")
        assert renew_exc.value.beanie_code == "runner"
        assert "302" in str(renew_exc.value)
        assert renew_exc.value.beanie_hint is not None
        assert "redirect" in renew_exc.value.beanie_hint.lower()
    finally:
        await http_client.aclose()


async def test_runner_client_and_pool_aclose_close_underlying_http_clients() -> (
    None
):
    """RunnerClient.aclose(), async context manager, and RunnerPool.aclose() close their HTTP clients."""
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(204))

    direct_http = httpx2.AsyncClient(
        transport=transport, base_url="http://runner"
    )
    client = RunnerClient("http://runner", RUNNER_TOKEN, client=direct_http)
    assert direct_http.is_closed is False
    await client.aclose()
    assert direct_http.is_closed is True

    ctx_http = httpx2.AsyncClient(
        transport=transport, base_url="http://runner"
    )
    async with RunnerClient("http://runner", RUNNER_TOKEN, client=ctx_http):
        assert ctx_http.is_closed is False
    assert ctx_http.is_closed is True

    pool_http_a = httpx2.AsyncClient(
        transport=transport, base_url="http://runner-a"
    )
    pool_http_b = httpx2.AsyncClient(
        transport=transport, base_url="http://runner-b"
    )
    async with RunnerPool(
        {
            "http://runner-a": RunnerClient(
                "http://runner-a", RUNNER_TOKEN, client=pool_http_a
            ),
            "http://runner-b": RunnerClient(
                "http://runner-b", RUNNER_TOKEN, client=pool_http_b
            ),
        }
    ):
        assert pool_http_a.is_closed is False
        assert pool_http_b.is_closed is False
    assert pool_http_a.is_closed is True
    assert pool_http_b.is_closed is True


async def test_container_notebooks_close_closes_runner_client_and_pool() -> (
    None
):
    """ContainerNotebooks.close() closes its underlying RunnerClient or RunnerPool."""
    transport = httpx2.MockTransport(lambda _request: httpx2.Response(204))
    gateway = NotebookGateway(None, RUNNER_TOKEN)

    single_http = httpx2.AsyncClient(
        transport=transport, base_url="http://runner"
    )
    single_books = ContainerNotebooks(
        RunnerClient("http://runner", RUNNER_TOKEN, client=single_http),
        gateway,
    )
    assert single_http.is_closed is False
    await single_books.close()
    assert single_http.is_closed is True

    pool_http = httpx2.AsyncClient(
        transport=transport, base_url="http://runner-a"
    )
    pool_books = ContainerNotebooks(
        RunnerPool(
            {
                "http://runner-a": RunnerClient(
                    "http://runner-a", RUNNER_TOKEN, client=pool_http
                )
            }
        ),
        gateway,
    )
    assert pool_http.is_closed is False
    await pool_books.close()
    assert pool_http.is_closed is True
