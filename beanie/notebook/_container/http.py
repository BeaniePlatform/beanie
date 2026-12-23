"""
The HTTP layer of the runner and its client (design note, section 2).

Six calls and nothing else; every call needs the token of the runner. The
panel is the only caller and names the person each call is for. The same
module holds the client the panel uses (`RunnerClient`) and the client the
runner uses to tell the panel an event (`HttpPanel`).
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from typing import Any

from beanie._numbers import number_of
from beanie._optional import missing
from beanie.exceptions import ContainerError, UsageError
from beanie.exceptions._error_code import code_of
from beanie.notebook._container.limits import Limits, validate_limit
from beanie.notebook._container.runner import Runner
from beanie.notebook._container.token import bearer_matches
from beanie.notebook._kernel import protocol

try:
    import httpx2
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route
except ModuleNotFoundError as error:
    raise missing(error) from error

CALL_SECONDS = 5.0  # a lease or a revoke never waits longer than this

STATUS = {
    "exists": 409,
    "busy": 409,
    "limit": 429,
    "image": 400,
    "profile": 500,
    "engine": 502,
    "gone": 410,
}
LIMIT_FIELDS = (
    "memory_mb",
    "cpus",
    "work_mb",
    "tmp_mb",
    "pids",
    "cell_seconds",
    "idle_seconds",
    "age_seconds",
)
STOP_REASONS = frozenset({"stop", "revoked", "signout", "restart"})


def _nan(name: str) -> Any:
    raise UsageError(
        f"{name} is not valid JSON",
        hint='Send the value as JSON, for example {"cell": "c1"}.',
    )


def _error(error: ContainerError) -> JSONResponse:
    code = code_of(error)
    return JSONResponse(
        {
            "error": {
                "code": code,
                "message": error.message,
                "hint": error.beanie_hint,
            }
        },
        status_code=STATUS.get(code, 400),
    )


def _limits(raw: Any) -> Limits | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ContainerError(
            "limits must be a JSON object", "request", hint=_UPDATE_HINT
        )
    parsed: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in LIMIT_FIELDS:
            raise ContainerError(
                f"unknown limit {key!r}", "request", hint=_UPDATE_HINT
            )
        if value is None:
            continue
        parsed[key] = validate_limit(key, value, code="request")
    return Limits(**parsed)


_UPDATE_HINT = "Update the panel and the runner to the same version of beanie."


async def _body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw, parse_constant=_nan)
    except (ValueError, RecursionError, UsageError):
        raise ContainerError(
            "the request body must be a JSON object",
            "request",
            hint=_UPDATE_HINT,
        ) from None
    if not isinstance(data, dict):
        raise ContainerError(
            "the request body must be a JSON object",
            "request",
            hint=_UPDATE_HINT,
        )
    return data


def _person_of(request: Request, data: dict[str, Any]) -> str:
    person = data.get("person") or request.query_params.get("person")
    if not isinstance(person, str) or not person:
        raise ContainerError(
            "the call names no person", "request", hint=_UPDATE_HINT
        )
    return person


def _text_field(data: dict[str, Any], key: str, message: str) -> str:
    """A non-empty text of the call, or the refusal with `message`."""
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ContainerError(message, "request", hint=_UPDATE_HINT)
    return value


def _notebook_limits_of(data: dict[str, Any]) -> dict[str, int] | None:
    numbers = data.get("notebook_limits")
    if numbers is not None and not protocol.limits_fit(numbers):
        raise ContainerError(
            "notebook_limits holds whole numbers of the known limits only",
            "request",
            hint="The panel and the runner are of different versions: "
            "update both to the same release.",
        )
    return numbers


def _models_of(data: dict[str, Any]) -> str | None:
    models = data.get("models")
    if models is not None and (
        not isinstance(models, str) or not protocol.models_fit(models)
    ):
        raise ContainerError(
            "the description of the models is not a text of a size "
            "the notebook takes",
            "request",
            hint="The models are too big to describe: use your own image.",
        )
    return models


def _login_name_of(data: dict[str, Any]) -> str | None:
    login = data.get("login")
    if login is not None and (not isinstance(login, str) or not login):
        raise ContainerError(
            "the login of the start is not a name",
            "request",
            hint=_UPDATE_HINT,
        )
    return login


def _rights_of(data: dict[str, Any]) -> str | None:
    rights = data.get("rights")
    if rights is not None and (
        not isinstance(rights, str) or not protocol.rights_fit(rights)
    ):
        raise ContainerError(
            "the rights profile is not a text of a size the notebook takes",
            "request",
            hint="The role lists too many collections for a notebook: give "
            "the role fewer collection rows.",
        )
    return rights


def _after_of(request: Request) -> int:
    try:
        value = int(request.query_params.get("after", "0"))
    except ValueError:
        raise ContainerError(
            "after must be a number", "request", hint=_UPDATE_HINT
        ) from None
    if value < 0:
        raise ContainerError(
            "after must be a non-negative whole number",
            "request",
            hint=_UPDATE_HINT,
        )
    return value


def _timeout_of(data: dict[str, Any]) -> float | None:
    timeout = data.get("timeout")
    if timeout is None:
        return None
    seconds = number_of(timeout)
    if seconds is None or seconds <= 0:
        raise ContainerError(
            "timeout must be a number above zero",
            "request",
            hint=_UPDATE_HINT,
        )
    return seconds


class _RunnerApp:
    """The routes of the runner. Each call is checked for the token first
    (`guarded`), then answered; a `ContainerError` becomes the JSON error."""

    def __init__(self, runner: Runner, token: str) -> None:
        self.runner = runner
        self.secret = token.encode()

    async def guarded(
        self, request: Request, call: Callable[[], Any]
    ) -> Response:
        header = request.headers.get("authorization", "")
        if not bearer_matches(header, self.secret):
            return JSONResponse(
                {"error": {"code": "auth", "message": "not allowed"}},
                status_code=401,
            )
        try:
            result = call()
            return await result if inspect.isawaitable(result) else result
        except ContainerError as error:
            return _error(error)

    async def health(self, request: Request) -> Response:
        def call() -> Response:
            return JSONResponse(
                {"ok": True, "runner": self.runner.config.runner_id}
            )

        return await self.guarded(request, call)

    async def sessions(self, request: Request) -> Response:
        async def call() -> Response:
            data = await _body(request)
            person = _person_of(request, data)
            if request.method == "GET":
                return JSONResponse(
                    {
                        "sessions": self.runner.sessions_of(person),
                        "failures": self.runner.failures_of(person),
                    }
                )
            if request.method == "DELETE":
                reason = request.query_params.get("reason", "signout")
                if reason not in STOP_REASONS:
                    raise ContainerError(
                        f"unknown stop reason {reason!r}",
                        "request",
                        hint="Use one of: "
                        + ", ".join(sorted(STOP_REASONS))
                        + ".",
                    )
                await self.runner.stop_person(person, reason)
                return Response(status_code=204)
            return await self._start(person, data)

        return await self.guarded(request, call)

    async def _start(self, person: str, data: dict[str, Any]) -> Response:
        notebook = _text_field(data, "notebook", "the call names no notebook")
        image = data.get("image")
        if image is None:
            image = "default"
        elif not isinstance(image, str) or not image:
            raise ContainerError(
                "the image of the start must be a non-empty name",
                "request",
                hint=_UPDATE_HINT,
            )
        models = _models_of(data)  # checked before the limits, as it was
        rights = _rights_of(data)
        info = await self.runner.start(
            person,
            notebook,
            image=image,
            limits=_limits(data.get("limits")),
            models=models,
            notebook_limits=_notebook_limits_of(data),
            rights=rights,
            login=_login_name_of(data),
        )
        return JSONResponse(info, status_code=201)

    async def one(self, request: Request) -> Response:
        async def call() -> Response:
            data = await _body(request)
            person = _person_of(request, data)
            ident = request.path_params["id"]
            if request.method == "DELETE":
                reason = request.query_params.get("reason", "stop")
                if reason not in STOP_REASONS:
                    raise ContainerError(
                        f"unknown stop reason {reason!r}",
                        "request",
                        hint="Use one of: "
                        + ", ".join(sorted(STOP_REASONS))
                        + ".",
                    )
                await self.runner.stop(ident, person, reason)
                return Response(status_code=204)
            return JSONResponse(self.runner.status(ident, person))

        return await self.guarded(request, call)

    async def lease(self, request: Request) -> Response:
        async def call() -> Response:
            person = _person_of(request, await _body(request))
            self.runner.renew(request.path_params["id"], person)
            return Response(status_code=204)

        return await self.guarded(request, call)

    async def cells(self, request: Request) -> Response:
        async def call() -> Response:
            data = await _body(request)
            person = _person_of(request, data)
            cell, code = data.get("cell"), data.get("code")
            if not isinstance(cell, str) or not isinstance(code, str):
                raise ContainerError(
                    "the call needs a cell and code",
                    "request",
                    hint=_UPDATE_HINT,
                )
            result = await self.runner.run(
                request.path_params["id"],
                person,
                cell,
                code,
                _timeout_of(data),
            )
            return JSONResponse(result)

        return await self.guarded(request, call)

    async def cancel(self, request: Request) -> Response:
        async def call() -> Response:
            person = _person_of(request, await _body(request))
            await self.runner.cancel(request.path_params["id"], person)
            return Response(status_code=204)

        return await self.guarded(request, call)

    async def output(self, request: Request) -> Response:
        def call() -> Response:
            person = _person_of(request, {})
            items = self.runner.output(
                request.path_params["id"],
                person,
                request.query_params.get("cell", ""),
                _after_of(request),
            )
            return JSONResponse({"items": items})

        return await self.guarded(request, call)


def build_app(
    runner: Runner, token: str, *, lifespan: Any = None
) -> Starlette:
    app = _RunnerApp(runner, token)
    return Starlette(
        routes=[
            Route("/health", app.health),
            Route(
                "/sessions", app.sessions, methods=["GET", "POST", "DELETE"]
            ),
            Route("/sessions/{id}", app.one, methods=["GET", "DELETE"]),
            Route("/sessions/{id}/lease", app.lease, methods=["POST"]),
            Route("/sessions/{id}/cells", app.cells, methods=["POST"]),
            Route("/sessions/{id}/cancel", app.cancel, methods=["POST"]),
            Route("/sessions/{id}/output", app.output, methods=["GET"]),
        ],
        lifespan=lifespan,
    )


def _dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContainerError(
            "the notebook runner answered something odd",
            "runner",
            hint="Update the panel and the runner to the same version of beanie.",
        )
    return value


def _list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ContainerError(
            "the notebook runner answered something odd",
            "runner",
            hint="Update the panel and the runner to the same version of beanie.",
        )
    return value


class RunnerClient:
    """What the panel uses to talk to the runner."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        client: httpx2.AsyncClient | None = None,
        timeout: float = 700.0,
    ) -> None:
        if client is None:
            if url.startswith("unix:"):
                transport = httpx2.AsyncHTTPTransport(uds=url[5:])
                client = httpx2.AsyncClient(
                    transport=transport,
                    base_url="http://runner",
                    timeout=timeout,
                )
            else:
                client = httpx2.AsyncClient(base_url=url, timeout=timeout)
        self._http = client
        self._url = url
        self._headers = {"Authorization": f"Bearer {token}"}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> RunnerClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def _call(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Any = None,
        timeout: float | None = None,
    ) -> Any:
        # a call that must not hang (the lease, a revoke) names its own
        # short time; the others keep the long one of a cell
        options: dict[str, Any] = (
            {} if timeout is None else {"timeout": timeout}
        )
        try:
            response = await self._http.request(
                method,
                path,
                json=json,
                params=params,
                headers=self._headers,
                **options,
            )
        except httpx2.TransportError as error:
            raise ContainerError(
                f"the notebook runner at {self._url} does not answer",
                "runner",
                hint="Start it with `beanie notebook-runner`, and check the "
                "address and the token.",
            ) from error
        if response.status_code == 401:
            raise ContainerError(
                "the notebook runner refused the token",
                "runner",
                hint="Use the same token file in the panel and in the runner.",
            )
        if response.status_code >= 400:
            try:
                detail = response.json()["error"]
                raise ContainerError(
                    str(detail.get("message", "the runner refused the call")),
                    str(detail.get("code", "error")),
                    hint=detail.get("hint") or None,
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ContainerError(
                    f"the notebook runner answered {response.status_code}",
                    "runner",
                    hint="Check that the runner runs (`beanie notebook-runner`) and that the tokens are the same on both sides.",
                ) from None
        if not 200 <= response.status_code < 300:
            raise ContainerError(
                f"the notebook runner answered {response.status_code}",
                "runner",
                hint="Check the runner address; redirects are not followed.",
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise ContainerError(
                "the notebook runner answered something odd",
                "runner",
                hint="Check that the runner address points to `beanie notebook-runner` and not a proxy.",
            ) from None

    async def health(self) -> dict[str, Any]:
        return _dict(await self._call("GET", "/health"))

    async def start(
        self,
        person: str,
        notebook: str,
        *,
        image: str = "default",
        limits: dict[str, Any] | None = None,
        models: str | None = None,
        notebook_limits: dict[str, int] | None = None,
        rights: str | None = None,
        login: str | None = None,
    ) -> dict[str, Any]:
        return _dict(
            await self._call(
                "POST",
                "/sessions",
                json={
                    "person": person,
                    "notebook": notebook,
                    "image": image,
                    "limits": limits,
                    "models": models,
                    "notebook_limits": notebook_limits,
                    "rights": rights,
                    "login": login,
                },
            )
        )

    async def stop_person(self, person: str, reason: str = "signout") -> None:
        """Stop every running container of `person` on this runner."""
        await self._call(
            "DELETE",
            "/sessions",
            params={"person": person, "reason": reason},
            timeout=CALL_SECONDS,
        )

    async def listing(self, person: str) -> dict[str, Any]:
        """The sessions of a person and the words of the ones that could not
        be used."""
        got = await self._call("GET", "/sessions", params={"person": person})
        data = _dict(got)
        return {
            "sessions": _list(data.get("sessions")),
            "failures": _list(data.get("failures") or []),
        }

    async def sessions(self, person: str) -> list[dict[str, Any]]:
        return (await self.listing(person))["sessions"]

    async def status(self, session: str, person: str) -> dict[str, Any]:
        return _dict(
            await self._call(
                "GET", f"/sessions/{session}", params={"person": person}
            )
        )

    async def stop(
        self, session: str, person: str, reason: str = "stop"
    ) -> None:
        await self._call(
            "DELETE",
            f"/sessions/{session}",
            params={"person": person, "reason": reason},
            # a revoke must not wait for a slow runner
            timeout=CALL_SECONDS if reason == "revoked" else None,
        )

    async def renew(self, session: str, person: str) -> None:
        """Say the person still holds the right (the lease runs on)."""
        await self._call(
            "POST",
            f"/sessions/{session}/lease",
            json={"person": person},
            timeout=CALL_SECONDS,
        )

    async def run(
        self,
        session: str,
        person: str,
        cell: str,
        code: str,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return _dict(
            await self._call(
                "POST",
                f"/sessions/{session}/cells",
                json={
                    "person": person,
                    "cell": cell,
                    "code": code,
                    "timeout": timeout,
                },
            )
        )

    async def cancel(self, session: str, person: str) -> None:
        await self._call(
            "POST", f"/sessions/{session}/cancel", json={"person": person}
        )

    async def output(
        self, session: str, person: str, cell: str, after: int = 0
    ) -> list[dict[str, Any]]:
        got = await self._call(
            "GET",
            f"/sessions/{session}/output",
            params={"person": person, "cell": cell, "after": after},
        )
        return _list(_dict(got).get("items"))


class HttpPanel:
    """What the runner uses to tell the panel an event (for its journal)."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        client: httpx2.AsyncClient | None = None,
        timeout: float = 120.0,
    ) -> None:
        if client is None:
            if url.startswith("unix:"):
                client = httpx2.AsyncClient(
                    transport=httpx2.AsyncHTTPTransport(uds=url[5:]),
                    base_url="http://panel",
                    timeout=timeout,
                )
            else:
                client = httpx2.AsyncClient(base_url=url, timeout=timeout)
        self._http = client
        self._headers = {"Authorization": f"Bearer {token}"}

    async def aclose(self) -> None:
        await self._http.aclose()

    async def event(self, event: dict[str, Any]) -> None:
        response = await self._http.post(
            "/_notebook/event", json=event, headers=self._headers
        )
        if response.status_code >= 400:
            # not a silent success: the runner logs that the panel refused
            raise ContainerError(
                f"the panel answered {response.status_code}",
                "runner",
                hint="Check the address and the tokens of the panel and the runner.",
            )
