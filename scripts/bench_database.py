"""One place for the database name of a benchmark or profile script.

A script that writes to the server of BEANIE_BENCH_DSN uses a new name on
every run and drops only that name, so it can never touch a database that
somebody else made (a fixed name could be one).
"""

from uuid import uuid4

__all__ = ["unique_database_name"]


def unique_database_name(prefix: str) -> str:
    """`<prefix>_<8 hex digits>`, new on every call."""
    return f"{prefix}_{uuid4().hex[:8]}"
