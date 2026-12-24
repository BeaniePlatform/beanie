"""
The line protocol between the runner and the kernel of a notebook container.

JSON-RPC 2.0, one message per line, UTF-8, no raw newline inside a message (the
encoder escapes every non-ASCII character and every control character), like
the stdio transport of MCP. Nothing here reads a pipe: it frames, checks and
counts, so the runner and the supervisor share one set of rules.

This module has no dependencies, it goes into the container image as it is.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any

import beanie
from beanie._json import loads_bounded
from beanie.exceptions import ProtocolError
from beanie.notebook._limits import CUT_IN_THE_PROCESS, bounds

MAX_MESSAGE = 1_000_000  # bytes of one line
MAX_MODELS = 900_000  # characters of a description of models, at the most
MAX_RIGHTS = 900_000  # characters of a rights profile, at the most

_PROTOCOL_HINT = (
    "Use a notebook image built with the same Beanie version as the panel."
)


def models_fit(text: str) -> bool:
    """Whether a description of the models can travel: it goes inside the JSON
    string of one line, where every quote is two bytes, so the size of the
    ENCODED text (with room for the rest of the line) is what counts."""
    if not 0 < len(text) <= MAX_MODELS:
        return False
    return len(json.dumps(text)) <= MAX_MESSAGE - 1_000


def limits_fit(value: object) -> bool:
    """Whether `value` is a dict of whole numbers of known limits, each from
    its lowest to highest bound (the keys may be fewer than all of them)."""
    if not isinstance(value, dict) or not value:
        return False
    for key, number in value.items():
        if key not in CUT_IN_THE_PROCESS:
            return False
        if isinstance(number, bool) or not isinstance(number, int):
            return False
        low, high = bounds(key)
        if not low <= number <= high:
            return False
    return True


def rights_fit(text: str) -> bool:
    """Whether a rights profile can travel (the same rule as the models: it
    goes inside the JSON string of one line)."""
    if not 0 < len(text) <= MAX_RIGHTS:
        return False
    return len(json.dumps(text)) <= MAX_MESSAGE - 1_000


class ErrorCode(IntEnum):
    """The numbers of the errors: the JSON-RPC ones and the three of the
    notebook. The value is the promise to the format; the name is for the
    code."""

    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL = -32603
    POLICY = -32001  # the policy refused the call
    LIMIT = -32002  # a limit was reached
    GONE = -32003  # the session is gone


class CellStatus(StrEnum):
    """How a cell ended (`status` of `cell.done`); the text is the wire text."""

    OK = "ok"
    ERROR = "error"
    STOPPED = "stopped"
    KILLED = "killed"


class Method(StrEnum):
    """The names of the messages. `session.login` carries the connection
    string of the session: a secret. It is never logged. The supervisor
    (non-dumpable, PID 1) holds it in memory only, to give it again to a
    worker that was started anew. `session.limits` carries the eight numbers
    at which the kernel cuts what a cell makes (data of the panel, sent
    first). `session.rights` carries the rights profile of the role (data,
    JSON), which the kernel uses to fence what the cells read.
    `session.models` carries the description of the models of the
    application (data, never code); the kernel builds classes from it.
    `session.error` says that the session cannot be used (the models could
    not be built), in words for the person."""

    CELL_RUN = "cell.run"
    CELL_CANCEL = "cell.cancel"
    CELL_OUTPUT = "cell.output"
    CELL_DONE = "cell.done"
    SESSION_EXIT = "session.exit"
    SESSION_LOGIN = "session.login"
    SESSION_LIMITS = "session.limits"
    SESSION_MODELS = "session.models"
    SESSION_RIGHTS = "session.rights"
    SESSION_ERROR = "session.error"
    KERNEL_CLOSE = "kernel.close"
    LOG = "log"
    READY = "ready"


CELL_REQUESTS = frozenset({Method.CELL_RUN})  # runner to kernel, with an id
TO_KERNEL_NOTIFICATIONS = frozenset(
    {
        Method.CELL_CANCEL,
        Method.KERNEL_CLOSE,
        Method.SESSION_EXIT,
        Method.SESSION_LOGIN,
        Method.SESSION_LIMITS,
        Method.SESSION_MODELS,
        Method.SESSION_RIGHTS,
    }
)
FROM_KERNEL_NOTIFICATIONS = frozenset(
    {
        Method.CELL_OUTPUT,
        Method.CELL_DONE,
        Method.LOG,
        Method.READY,
        Method.SESSION_ERROR,
    }
)

# Fields a message may carry that name a person or a session: dropped, the
# runner knows the person from the pipe, never from what the kernel says.
IDENTITY = ("session", "user", "person")


@dataclass
class Message:
    kind: str  # request, notification, response or error
    id: int | str | None = None
    method: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    error: dict[str, Any] | None = None


# -- making messages -----------------------------------------------------------


def request(
    ident: int | str, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": ident,
        "method": method,
        "params": params or {},
    }


def notification(
    method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params or {}}


def ready() -> dict[str, Any]:
    """The `ready` of the kernel: carries `beanie.__version__` so the runner
    can require an exact match."""
    return notification(Method.READY, {"version": beanie.__version__})


def response(ident: int | str, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def error_response(
    ident: int | str, code: int, message: str, hint: str | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if hint:
        error["data"] = hint
    return {"jsonrpc": "2.0", "id": ident, "error": error}


# -- framing -------------------------------------------------------------------


def encode(message: dict[str, Any], limit: int = MAX_MESSAGE) -> bytes:
    """One line, newline included. Escapes everything that could break a line."""
    try:
        text = json.dumps(message, ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ProtocolError(
            f"the message cannot be encoded: {error}",
            hint=_PROTOCOL_HINT,
        ) from None
    data = text.encode("ascii") + b"\n"
    if len(data) > limit:
        raise ProtocolError(
            f"message over the size limit ({len(data)} bytes, limit {limit})",
            hint="Reduce the cell output size or raise the message limit.",
        )
    return data


TOO_BIG = "The output of the cell was too big and was cut."


def _sanitize_encodable(outputs: list[Any]) -> list[Any]:
    """Replace any output item that cannot be JSON-encoded with a clear note
    naming the item kind and encoding error, leaving valid items intact."""
    cleaned: list[Any] = []
    for item in outputs:
        try:
            json.dumps(item, ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError) as error:
            kind = (
                str(item.get("type", "item"))
                if isinstance(item, dict)
                else type(item).__name__
            )
            cleaned.append(
                {
                    "type": "text",
                    "text": f"An output item ({kind}) could not be encoded: {error}",
                }
            )
        else:
            cleaned.append(item)
    return cleaned


def _strip_table_full(table: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of `table` with every cell's `full` field cleared."""
    stripped_rows = [
        [
            {**cell, "full": ""} if isinstance(cell, dict) else cell
            for cell in row
        ]
        if isinstance(row, list)
        else row
        for row in table["rows"]
    ]
    return {**table, "rows": stripped_rows}


def _fit_table(
    base: dict[str, Any],
    prefix: list[Any],
    table: dict[str, Any],
    fits: Callable[[dict[str, Any]], bool],
) -> dict[str, Any] | None:
    """Fit a table by stripping `full` first, then trimming trailing rows."""
    stripped = _strip_table_full(table)
    if fits({**base, "outputs": [*prefix, stripped]}):
        return {**base, "outputs": [*prefix, stripped]}
    rows = stripped["rows"]
    low, high = 0, len(rows)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = {**stripped, "rows": rows[:middle], "truncated": True}
        if fits({**base, "outputs": [*prefix, candidate]}):
            low = middle
        else:
            high = middle - 1
    if low == 0:
        return None
    trimmed = {**stripped, "rows": rows[:low], "truncated": True}
    return {**base, "outputs": [*prefix, trimmed]}


def split_text_for_message(
    build: Callable[[str], dict[str, Any]],
    text: str,
    limit: int,
) -> list[str]:
    """Split `text` into non-empty pieces so `encode(build(piece), limit)`
    succeeds for every piece (even when escaping expands characters 6x)."""
    if not text:
        return []
    try:
        encode(build(text), limit)
    except ProtocolError:
        pass
    else:
        return [text]
    pieces: list[str] = []
    pos = 0
    total = len(text)
    while pos < total:
        low, high = 1, total - pos
        while low < high:
            middle = (low + high + 1) // 2
            try:
                encode(build(text[pos : pos + middle]), limit)
            except ProtocolError:
                high = middle - 1
            else:
                low = middle
        pieces.append(text[pos : pos + low])
        pos += low
    return pieces


def fit_done(
    done: dict[str, Any],
    limit: int,
    shrink_error: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The body of `cell.done` that is one message of at most `limit` bytes.
    An output that does not fit keeps its START: as many items as fit and,
    when one item alone is too big, trims table rows (dropping `full` first)
    or as much of its text as fits; a note says so. Unencodable items report
    the encoding error instead of claiming the output was too big.
    `shrink_error` makes the error of the body smaller when the output was cut.
    One definition for the worker and the supervisor."""
    note = {"type": "text", "text": TOO_BIG}
    outputs = _sanitize_encodable(list(done["outputs"]))

    def fits(body: dict[str, Any]) -> bool:
        try:
            encode(notification(Method.CELL_DONE, body), limit)
        except ProtocolError:
            return False
        return True

    def smaller(body: dict[str, Any]) -> dict[str, Any]:
        error = body.get("error")
        if shrink_error is None or error is None:
            return body
        return {**body, "error": shrink_error(error)}

    if fits({**done, "outputs": outputs}):
        return {**done, "outputs": outputs}

    base = smaller({**done})
    if (
        outputs
        and isinstance(outputs[-1], dict)
        and outputs[-1].get("type") == "table"
        and isinstance(outputs[-1].get("rows"), list)
    ):
        trimmed_table = _fit_table(base, outputs[:-1], outputs[-1], fits)
        if trimmed_table is not None:
            return trimmed_table

    keep = len(outputs) // 2
    while keep >= 1:
        body = smaller({**done, "outputs": [*outputs[:keep], note]})
        if fits(body):
            return body
        if keep <= 1:
            break
        keep //= 2
    first = outputs[0] if outputs else None
    if (
        first is None
        or not isinstance(first, dict)
        or not isinstance(first.get("text"), str)
    ):
        return {**base, "outputs": [note]}
    text = first["text"]
    low, high = 0, len(text)  # the most characters that still fit
    while low < high:
        middle = (low + high + 1) // 2
        trial = [{**first, "text": text[:middle]}, note]
        if fits({**base, "outputs": trial}):
            low = middle
        else:
            high = middle - 1
    return {**base, "outputs": [{**first, "text": text[:low]}, note]}


def _refuse_constant(name: str) -> Any:
    raise ProtocolError(f"{name} is not valid JSON", hint=_PROTOCOL_HINT)


def decode(raw: bytes, limit: int = MAX_MESSAGE) -> Message:
    """Check one line and turn it into a `Message`."""
    if len(raw) > limit:
        raise ProtocolError(
            f"message over the size limit ({len(raw)} bytes, limit {limit})",
            hint="Reduce the cell output size or raise the message limit.",
        )
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    if b"\n" in raw or b"\r" in raw:
        raise ProtocolError(
            "a raw newline inside a message", hint=_PROTOCOL_HINT
        )
    if not raw:
        raise ProtocolError("an empty line", hint=_PROTOCOL_HINT)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError(
            "the line is not UTF-8", hint=_PROTOCOL_HINT
        ) from None
    try:
        body = loads_bounded(text, parse_constant=_refuse_constant)
    except ValueError as error:
        if isinstance(error, ProtocolError):
            raise
        raise ProtocolError(
            "the line is not JSON", hint=_PROTOCOL_HINT
        ) from None
    except (RecursionError, MemoryError):
        # a line of nested brackets is only a line that breaks the rules
        raise ProtocolError(
            "the JSON is nested too deeply", hint=_PROTOCOL_HINT
        ) from None
    return _message(body)


def _ident(body: dict[str, Any]) -> int | str:
    ident = body["id"]
    if isinstance(ident, bool) or not isinstance(ident, (int, str)):
        raise ProtocolError(
            "the id must be an integer or a string", hint=_PROTOCOL_HINT
        )
    return ident


def _params(body: dict[str, Any]) -> dict[str, Any]:
    params = body.get("params", {})
    if not isinstance(params, dict):
        raise ProtocolError("params must be an object", hint=_PROTOCOL_HINT)
    return {k: v for k, v in params.items() if k not in IDENTITY}


def _message(body: Any) -> Message:
    if not isinstance(body, dict):
        raise ProtocolError(
            "a message must be a JSON object (no batches)", hint=_PROTOCOL_HINT
        )
    if body.get("jsonrpc") != "2.0":
        raise ProtocolError(
            'the message must have "jsonrpc": "2.0"', hint=_PROTOCOL_HINT
        )
    if "method" in body:
        method = body["method"]
        if not isinstance(method, str) or not method:
            raise ProtocolError(
                "the method must be a string", hint=_PROTOCOL_HINT
            )
        if "id" not in body:
            return Message("notification", None, method, _params(body))
        return Message("request", _ident(body), method, _params(body))
    if "id" not in body:
        raise ProtocolError(
            "a message needs a method or an id", hint=_PROTOCOL_HINT
        )
    ident = _ident(body)
    has_result, has_error = "result" in body, "error" in body
    if has_result == has_error:
        raise ProtocolError(
            "a response has a result or an error, not both",
            hint=_PROTOCOL_HINT,
        )
    if has_result:
        return Message("response", ident, result=body["result"])
    error = body["error"]
    if (
        not isinstance(error, dict)
        or isinstance(error.get("code"), bool)
        or not isinstance(error.get("code"), int)
        or not isinstance(error.get("message"), str)
    ):
        raise ProtocolError(
            "the error needs an integer code and a message",
            hint=_PROTOCOL_HINT,
        )
    return Message("error", ident, error=error)


# -- who may send what ---------------------------------------------------------


_CELL_STATUSES = frozenset(status.value for status in CellStatus)


def check_cell_done(params: dict[str, Any]) -> None:
    """Refuse a malformed `cell.done` body from the worker."""
    status = params.get("status")
    if not isinstance(status, str) or status not in _CELL_STATUSES:
        raise ProtocolError(
            f"cell.done has an unknown status {status!r}",
            hint=_PROTOCOL_HINT,
        )
    outputs = params.get("outputs")
    if outputs is not None and (
        not isinstance(outputs, list)
        or not all(isinstance(item, dict) for item in outputs)
    ):
        raise ProtocolError(
            "cell.done outputs must be a list of objects",
            hint=_PROTOCOL_HINT,
        )
    error = params.get("error")
    if error is not None and not isinstance(error, dict):
        raise ProtocolError(
            "cell.done error must be an object or null",
            hint=_PROTOCOL_HINT,
        )


def check_from_kernel(message: Message) -> None:
    """Refuse what the kernel may not send."""
    if message.kind in ("response", "error"):
        return
    method = message.method or ""
    if message.kind == "notification" and method in FROM_KERNEL_NOTIFICATIONS:
        return
    raise ProtocolError(
        f"the kernel may not send {message.kind} {method!r}",
        hint=_PROTOCOL_HINT,
    )


def check_to_kernel(message: Message) -> None:
    """Refuse what the runner may not send. It asks and tells; the kernel
    asks nothing of it, so it has no answer to send."""
    method = message.method or ""
    if message.kind == "request" and method in CELL_REQUESTS:
        return
    if message.kind == "notification" and method in TO_KERNEL_NOTIFICATIONS:
        return
    raise ProtocolError(
        f"the runner may not send {message.kind} {method!r}",
        hint=_PROTOCOL_HINT,
    )


# -- counting ------------------------------------------------------------------


class RateLimit:
    """At most `per_second` hits in any second."""

    def __init__(
        self,
        per_second: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._per_second = per_second
        self._clock = clock
        self._hits: deque[float] = deque()

    def hit(self) -> None:
        now = self._clock()
        while self._hits and self._hits[0] <= now - 1.0:
            self._hits.popleft()
        if len(self._hits) >= self._per_second:
            raise ProtocolError(
                f"rate limit: more than {self._per_second} calls in a second",
                hint="Wait a moment before sending more notebook messages.",
            )
        self._hits.append(now)


MAX_READS = 1000  # collections one cell may report
MAX_NAME = 255  # the longest name of a collection


def read_names(value: Any) -> tuple[str, ...]:
    """The names of the collections a cell read, as a text from the notebook
    process (an untrusted side): only short names are kept and their number
    is cut. The worker and the panel use this one rule."""
    if not isinstance(value, list):
        return ()
    names = [n for n in value if isinstance(n, str) and 0 < len(n) <= MAX_NAME]
    return tuple(names[:MAX_READS])
