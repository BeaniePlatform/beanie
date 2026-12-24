"""MongoDB MCP server (provisional API)."""

from beanie.platform.mcp._runtime import McpConfig, open_session

__all__ = ["McpConfig", "open_session"]


# The names of this package are defined in its private submodules; they count
# as public by the package path (as in beanie.queue), so `__module__` is the
# package. The loop knows no path of the files.
def _publish() -> None:
    namespace = globals()
    for name in __all__:
        value = namespace[name]
        if getattr(value, "__module__", "").startswith(__name__ + "._"):
            value.__module__ = __name__


_publish()
del _publish
