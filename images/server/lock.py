"""Rewrite the two lock files of the server images (#744).

    python images/server/lock.py

It asks the package index, so it needs the network and the tool `uv`. Run it
when pyproject.toml changes the extras below or a dependency must move: the
command carries `--upgrade`, so every run moves all pins to the newest
version the extras allow (review the diff of the lock files).

admin.lock: the admin panel in server mode with login (admin, auth-starlette,
auth-jwt, auth-oauth). mcp.lock: the MCP server (mcp, auth-jwt).
Not in an image: `notebook` (it needs the Docker socket), `admin-chat` (it
calls an AI provider), the vector and cache extras.
beanie and beanie-core are not in the locks: build.py puts their wheels into
wheels/ and the Dockerfile installs them without an index.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

LOCKS = {
    "admin.lock": ("admin", "auth-starlette", "auth-jwt", "auth-oauth"),
    "mcp.lock": ("mcp", "auth-jwt"),
}


def command(name: str, extras: tuple[str, ...]) -> list[str]:
    return [
        "uv",
        "pip",
        "compile",
        "pyproject.toml",
        *[part for extra in extras for part in ("--extra", extra)],
        "--python-version",
        "3.14",
        "--python-platform",
        "linux",
        "--upgrade",
        "--generate-hashes",
        "--no-header",
        "-o",
        f"images/server/{name}",
    ]


def main() -> int:
    for name, extras in LOCKS.items():
        subprocess.run(command(name, extras), cwd=ROOT, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
