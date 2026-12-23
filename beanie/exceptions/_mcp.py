"""The errors of the area `mcp`."""

from beanie.exceptions._core import BeanieError, UsageError


class McpSettingsError(UsageError):
    """The settings of the MCP server do not fit together (run mode, transport, host)."""

    beanie_code = "mcp_settings"


class ToolError(UsageError):
    """A request to a tool that is malformed."""

    beanie_code = "tool"


class ToolArgumentError(ToolError):
    """
    A request to a tool with a wrong argument. `argument` names it, so a
    client can fix exactly that one; `did_you_mean` is the closest right
    name when the argument was a name that does not exist, else `None`.
    """

    beanie_code = "tool_argument"

    def __init__(
        self,
        message: str,
        *,
        argument: str,
        did_you_mean: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint)
        self.argument = argument
        self.did_you_mean = did_you_mean


class _FloodedError(BeanieError):
    """A source made too many lookups of unknown tokens."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(
            "too many lookups of unknown tokens from this source, "
            f"retry in {retry_after} seconds",
            hint="Wait for the given seconds, then send the request again "
            "with a valid token.",
        )
        self.retry_after = retry_after
