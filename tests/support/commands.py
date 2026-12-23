"""What a test needs to see of the commands a client sends.

`AggregateLog` is a real driver listener (no patching of the driver): it keeps
every `aggregate` command that was started, in the order the server got it,
with the session (`lsid`) it was sent in.

    log = AggregateLog()
    async with scratch_database("agg", listeners=[log]) as database:
        ...
        assert [call.pipeline for call in log.calls] == [...]

`CommandLog` keeps the name of every command (any kind) that was started on a
database other than `admin`, for a test that asserts nothing was sent.
"""

from dataclasses import dataclass
from typing import Any

from pymongo import monitoring


@dataclass(frozen=True)
class AggregateCall:
    """One started `aggregate`: the stages, the time limit the command
    carried (None when it had none) and the id of its session."""

    pipeline: list[dict[str, Any]]
    max_time_ms: int | None
    lsid: Any


class AggregateLog(monitoring.CommandListener):
    def __init__(self) -> None:
        self.calls: list[AggregateCall] = []

    def clear(self) -> None:
        """Forget what was seen so far (the set-up of the test)."""
        self.calls.clear()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name == "aggregate":
            command = event.command
            self.calls.append(
                AggregateCall(
                    pipeline=list(command["pipeline"]),
                    max_time_ms=command.get("maxTimeMS"),
                    lsid=command.get("lsid"),
                )
            )

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


HANDSHAKE = frozenset({"hello", "isMaster", "ismaster", "ping", "endSessions"})


class CommandLog(monitoring.CommandListener):
    """`names` holds the name of each command that was started on a database
    other than `admin`, in the order they were sent (the handshake and the
    pings are left out)."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.commands: list[dict[str, Any]] = []

    def clear(self) -> None:
        """Forget what was seen so far (the set-up of the test)."""
        self.names.clear()
        self.commands.clear()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name == "admin" or event.command_name in HANDSHAKE:
            return
        self.names.append(event.command_name)
        self.commands.append(dict(event.command))

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass
