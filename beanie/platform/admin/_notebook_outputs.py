"""
What is stored of the result of a cell.

A result is stored with the notebook unless it must not be: the person set the
notebook not to store results, the process cannot tell what the cell read, or
the cell read a collection that holds sensitive data or is unknown. The admin
setting `store_sensitive_outputs` (off by default) allows the last two. A
result that is not stored says why on the cell: nothing is held back silently.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["OutputPolicy", "limit_reason"]


@dataclass(frozen=True)
class OutputPolicy:
    """`sensitive(name)` is True for a collection that holds sensitive data
    or that no model describes (the safe answer, as `SensitivityIndex`)."""

    sensitive: Callable[[str], bool]
    store_sensitive: bool = False

    def reason(
        self,
        *,
        keep: bool,
        reads_known: bool,
        reads: tuple[str, ...],
        reported: bool = True,
    ) -> str | None:
        """Why the result of this cell is not stored, or None when it is."""
        if not keep:
            return "result not saved: this notebook is set not to save results"
        if self.store_sensitive:
            return None
        if not reported:
            return (
                "result not saved: the run ended without a report of what "
                "the cell read (timeout, crash or stop), so the result is "
                "treated as sensitive (setting store_sensitive_outputs is "
                "off); the cell did not report its reads"
            )
        if not reads_known:
            return (
                "result not saved: this notebook does not tell which "
                "collections a cell reads, so the result is treated as "
                "sensitive (setting store_sensitive_outputs is off)"
            )
        for name in reads:
            if self.sensitive(name):
                return (
                    f"result not saved: the cell read {name}, which holds "
                    "sensitive data or is not described by a model "
                    "(setting store_sensitive_outputs is off)"
                )
        return None


def limit_reason(size: int) -> str:
    """The sentence of a result that does not fit in the file."""
    return (
        "result not saved: the notebook is at its limit of "
        f"{size} bytes compressed (max_file_compressed); delete other "
        "results or export the notebook"
    )
