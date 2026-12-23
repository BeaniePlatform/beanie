"""Where a unix socket may live (shared by the runner and the gateway)."""

from __future__ import annotations

import os
import stat
import sys


def private_directory_problem(socket_path: str) -> str | None:
    """
    None when the folder of the socket is one only this user can enter, else a
    sentence that says what to do. The folder is made (mode 0700) when it is
    missing. uvicorn makes the socket itself writable for everybody, so the
    folder is what keeps others out.
    """
    if sys.platform == "win32":
        return None
    directory = os.path.dirname(os.path.abspath(socket_path))
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        info = os.lstat(directory)
    except OSError as error:
        return (
            f"cannot use the folder {directory} for the socket: "
            f"{error.strerror}"
        )
    if not stat.S_ISDIR(info.st_mode):
        return (
            f"the folder {directory} for the socket is a link, not a "
            "directory: choose a real private folder (for example "
            "$XDG_RUNTIME_DIR)"
        )
    if info.st_uid != os.getuid() or info.st_mode & (
        stat.S_IRWXG | stat.S_IRWXO
    ):
        return (
            f"the folder {directory} can be entered by other users, and the "
            "socket inside it could be used by them: choose a private folder "
            "(for example $XDG_RUNTIME_DIR) or `chmod 700` it"
        )
    return None
