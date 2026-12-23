"""
The MCP protocol adapter.

A thin layer: the tools, their descriptions and schemas come from the
`Toolbox`, and every call is answered with the toolbox's dictionary, both as
structured content and as text. A refused request is marked as an error so a
client knows to read the hint, but it is still an ordinary answer.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Sequence
from typing import Any

from beanie._optional import missing

try:
    from anyio.lowlevel import checkpoint
    from mcp import types
    from mcp.server.context import ServerRequestContext
    from mcp.server.lowlevel import Server
    from mcp.server.transport_security import TransportSecuritySettings
except ModuleNotFoundError as error:
    raise missing(error) from error

from starlette.responses import PlainTextResponse

from beanie._net import has_repeated_host_or_origin, hostname, is_loopback
from beanie.auth._same_origin import origin_host
from beanie.platform.mcp._catalog import Catalog
from beanie.platform.mcp._toolbox import Toolbox
from beanie.platform.mcp._vocabulary import instructions as read_instructions

INSTRUCTIONS = read_instructions()


def build_server(
    toolbox: Toolbox,
    *,
    name: str = "beanie",
    version: str = "",
    instructions: str = INSTRUCTIONS,
) -> Server[Any]:
    async def list_tools(
        context: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        await checkpoint()
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=tool.name,
                    description=tool.description,
                    input_schema=tool.schema,
                    annotations=types.ToolAnnotations(
                        read_only_hint=not tool.writes,
                        open_world_hint=False,
                    ),
                )
                for tool in toolbox.tools()
            ]
        )

    async def call_tool(
        context: ServerRequestContext[Any],
        params: types.CallToolRequestParams,
    ) -> types.CallToolResult:
        result = await toolbox.call(params.name, params.arguments or {})
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text", text=json.dumps(result, allow_nan=False)
                )
            ],
            structured_content=result,
            is_error=not result.get("ok", False),
        )

    catalog = Catalog(toolbox)

    async def list_resources(
        context: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListResourcesResult:
        return types.ListResourcesResult(resources=await catalog.resources())

    async def list_templates(
        context: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListResourceTemplatesResult:
        await checkpoint()
        return types.ListResourceTemplatesResult(
            resource_templates=catalog.templates()
        )

    async def read_resource(
        context: ServerRequestContext[Any],
        params: types.ReadResourceRequestParams,
    ) -> types.ReadResourceResult:
        return await catalog.read(params.uri)

    async def list_prompts(
        context: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListPromptsResult:
        await checkpoint()
        return types.ListPromptsResult(prompts=catalog.prompts())

    async def get_prompt(
        context: ServerRequestContext[Any],
        params: types.GetPromptRequestParams,
    ) -> types.GetPromptResult:
        await checkpoint()
        return catalog.prompt(params.name, params.arguments)

    return Server(
        name,
        version=version,
        instructions=instructions,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_list_resource_templates=list_templates,
        on_read_resource=read_resource,
        on_list_prompts=list_prompts,
        on_get_prompt=get_prompt,
    )


def _format_host(raw: str) -> str:
    """Normalize one configured host name for HTTP Host/Origin matching."""
    cleaned = raw.strip().lower()
    if ":" in cleaned and not cleaned.startswith("["):
        try:
            ipaddress.IPv6Address(cleaned)
        except ValueError:
            return cleaned
        return f"[{cleaned}]"
    return cleaned


def _transport_security(
    allowed_hosts: Sequence[str],
) -> TransportSecuritySettings | None:
    """Build MCP SDK `TransportSecuritySettings` from the shared host list.

    Returns `None` when `allowed_hosts` is empty: `http_app` then guards a
    loopback bind itself (`_LoopbackOnly`) and leaves a bind to any other
    address unrestricted.
    """
    if not allowed_hosts:
        return None
    hosts: list[str] = []
    origins: list[str] = []
    seen: set[str] = set()
    for raw in allowed_hosts:
        formatted = _format_host(raw)
        if formatted in seen:
            continue
        seen.add(formatted)
        hosts.extend((formatted, f"{formatted}:*"))
        origins.extend(
            (
                f"https://{formatted}",
                f"https://{formatted}:*",
                f"http://{formatted}",
                f"http://{formatted}:*",
            )
        )
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


_CASE_INSENSITIVE_HEADERS = frozenset((b"host", b"origin"))


class _NormalizeHostHeaders:
    """The first thing every request meets: a request with two Host or two
    Origin headers is refused (400), because the server and the checks behind
    this one could read different ones; then the Host and Origin values are
    lowercased before MCP transport security checks them (RFC 9110 / RFC 6454
    treat host names and schemes as case-insensitive, while the MCP SDK
    compares exact strings)."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            if has_repeated_host_or_origin(scope.get("headers", ())):
                await PlainTextResponse(
                    "Duplicate Host or Origin header", 400
                )(scope, receive, send)
                return
            headers = [
                (
                    name,
                    value.lower()
                    if name in _CASE_INSENSITIVE_HEADERS
                    else value,
                )
                for name, value in scope.get("headers", ())
            ]
            scope = {**scope, "headers": headers}
        await self._app(scope, receive, send)


class _LoopbackOnly:
    """On a loopback bind with no `allowed_hosts`, only a loopback `Host` and
    a loopback `Origin` (when the request has one) are served: 421 and 403
    otherwise. The headers are read by the
    functions the panel uses (`hostname`, `origin_host`) and judged with
    `ipaddress`, so `127.0.0.1.evil.com`, `localhost.evil.com` and
    `127.0.0.1@evil.com` are not loopback, and every loopback spelling the
    local mode accepts (`127.0.0.2`, `LOCALHOST`, `::ffff:127.0.0.1`, the
    long form of `::1`) is served. This is a web page of another site that
    reaches the port by DNS rebinding being refused."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = scope.get("headers", ())
            hosts = [v for k, v in headers if k == b"host"]
            origins = [v for k, v in headers if k == b"origin"]
            host = hosts[0].decode("latin-1") if hosts else ""
            if not is_loopback(hostname(host)):
                await self._refuse(scope, receive, send, 421, "Host")
                return
            if origins and not is_loopback(
                origin_host(origins[0].decode("latin-1"))
            ):
                await self._refuse(scope, receive, send, 403, "Origin")
                return
        await self._app(scope, receive, send)

    @staticmethod
    async def _refuse(
        scope: Any, receive: Any, send: Any, status: int, header: str
    ) -> None:
        response = PlainTextResponse(f"Invalid {header} header", status)
        await response(scope, receive, send)


def http_app(
    toolbox: Toolbox,
    *,
    host: str,
    allowed_hosts: Sequence[str] = (),
) -> Any:
    """
    The streamable HTTP app of a toolbox. It is stateless: the toolbox holds
    nothing for a session and every request carries its own token, so no
    request needs the server that answered an earlier one, and several
    instances behind one address need no sticky routing.
    """
    security = _transport_security(allowed_hosts)
    guard = security is None and is_loopback(host)
    app = build_server(toolbox).streamable_http_app(
        host=host,
        stateless_http=True,
        # our own guard replaces the default of the SDK, which knows three
        # spellings of loopback only
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        )
        if guard
        else security,
    )
    if guard:
        app.add_middleware(_LoopbackOnly)
    app.add_middleware(_NormalizeHostHeaders)
    return app
