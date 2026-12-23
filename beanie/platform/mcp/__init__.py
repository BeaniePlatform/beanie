"""MongoDB MCP server (provisional API)."""

from beanie.platform.mcp._runtime import McpConfig, open_session

__all__ = ["McpConfig", "open_session"]


# The names of this package are defined in its private submodules; they count
# as public by the package path (as in beanie.queue), so `__module__` is the
# package. The loop knows no path of the files.
for _name in __all__:
    _value = globals()[_name]
    if getattr(_value, "__module__", "").startswith(__name__ + "._"):
        _value.__module__ = __name__
del _name, _value
