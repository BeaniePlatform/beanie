"""
The limits of the notebook, in one place.

Every number that bounds what a notebook holds, shows, imports or accepts is
a field of this model, with its default. The kernel, the pages, the import,
the process of a cell and the documentation read the numbers from here, and a
guard in tests/ci finds a second place that writes one of them.

Chart point and label limits live in `beanie.charts` (not here).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.fields import FieldInfo


def _limit(default: int, top: int) -> Any:
    """A whole number from 1 to `top`: a setting cannot switch the protection
    of memory off by asking for a number nobody means."""
    return Field(default, ge=1, le=top)


class NotebookLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # what a person may keep
    max_notebooks: int = _limit(5, 50)  # open notebooks of one person
    max_cells: int = _limit(60, 500)  # cells of one notebook
    max_code: int = _limit(
        100_000, 1_000_000
    )  # characters of the code of one cell
    max_notebook_title: int = _limit(60, 200)  # characters of the title

    # what a cell shows (the limit of each is named in the cut text)
    max_text: int = _limit(20_000, 200_000)  # characters of a text output
    max_stream: int = _limit(64_000, 1_000_000)  # characters of one stream
    max_stream_slack: int = _limit(100, 1_000)  # room for the note at its end
    max_rows: int = _limit(200, 2_000)  # rows of a table
    max_columns: int = _limit(40, 200)  # columns of a table
    max_cell_text: int = _limit(80, 500)  # a value in a cell of a table
    max_cell_value: int = _limit(
        1_000, 10_000
    )  # the whole value of such a cell
    max_column_name: int = _limit(200, 1_000)
    max_source_name: int = _limit(100, 1_000)
    max_error_name: int = _limit(100, 500)
    max_error_message: int = _limit(500, 5_000)
    max_failed_message: int = _limit(
        1_000, 10_000
    )  # why a process could not start
    max_reason: int = _limit(100, 1_000)  # why a container stopped

    # the import of a notebook file. The panel runs `notebook_import_parallel`
    # imports at once (4 by default, at most 8), each holds the file in memory
    # while it is read and parsed, so the highest upload is 256 MB: eight of
    # them are 2 GB of raw bytes.
    max_upload: int = _limit(64 * 1024 * 1024, 256 * 1024 * 1024)  # bytes
    max_file_compressed: int = _limit(8 * 1024 * 1024, 64 * 1024 * 1024)
    max_cell_output: int = _limit(1_048_576, 10_000_000)  # characters
    max_import_title: int = _limit(120, 500)  # characters of the title
    # how many imports run at once; the others are told 'import busy'
    notebook_import_parallel: int = _limit(4, 8)


LIMITS = NotebookLimits()


# The process of a cell (the local child and the container kernel) cuts what
# it makes at these six numbers. The panel gives them to the process: in the
# environment of the local child (`BEANIE_NOTEBOOK_LIMITS`, read once and
# removed) and in the message `session.limits` to the container kernel.
CUT_IN_THE_PROCESS = (
    "max_text",
    "max_stream",
    "max_rows",
    "max_columns",
    "max_cell_text",
    "max_error_message",
)

ENV_NAME = "BEANIE_NOTEBOOK_LIMITS"


def cut_numbers(limits: NotebookLimits) -> dict[str, int]:
    """The numbers the process of a cell needs."""
    return {k: getattr(limits, k) for k in CUT_IN_THE_PROCESS}


def limits_to_env(limits: NotebookLimits) -> str:
    """The numbers the process of a cell needs, as one line of JSON."""
    return json.dumps(cut_numbers(limits))


def limits_from_env(text: str) -> NotebookLimits:
    """The numbers from `limits_to_env`. The panel checked them already; text
    that is not valid (a process started by hand) gives the defaults."""
    try:
        return NotebookLimits.model_validate_json(text)
    except ValidationError:
        return NotebookLimits()


def bounds(field: str) -> tuple[int, int]:
    """The lowest and the highest value a limit may have."""
    info: FieldInfo = NotebookLimits.model_fields[field]
    low = high = 0
    for item in info.metadata:
        low = getattr(item, "ge", low)
        high = getattr(item, "le", high)
    return low, high
