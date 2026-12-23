"""`run_notebook_runner`: the notebook runner started from Python, with an
executor of the caller."""

from __future__ import annotations

from collections.abc import Sequence

from beanie.notebook._container.executor import Executor


def run_notebook_runner(
    executor: Executor | None = None, argv: Sequence[str] = ()
) -> None:
    """
    Start the notebook runner like `beanie notebook-runner ARGS`, and run
    the containers of the notebooks with `executor`, an instance of your own
    subclass of `Executor`, in place of Docker (the default when it is None).

        run_notebook_runner(
            MyExecutor(),
            ["--token-file", "t", "--panel-token-file", "p", "--image", "x"],
        )

    The call serves until the process stops. A value that is not an
    `Executor` raises `AdminSettingsError`.
    """
    # imported here: the command module needs the admin package to be ready
    from beanie.executors._notebook_runner import serve_notebook_runner

    serve_notebook_runner(executor, argv)
