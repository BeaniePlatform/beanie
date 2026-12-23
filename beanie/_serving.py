"""The one place that builds the uvicorn configuration of the servers of
`beanie admin` and `beanie mcp`, so both doors answer by the same rule.

No answer names the software that serves it (`server: uvicorn` is left out,
also on the anonymous ones such as `/health`)."""

from typing import Any


def http_config(app: Any, **options: Any) -> Any:
    """`uvicorn.Config` for `app` without the `server` header. `options` are
    the other arguments of `uvicorn.Config` (host, port, ssl files, the proxy
    settings)."""
    import uvicorn

    return uvicorn.Config(app, server_header=False, **options)
