"""
BEANI-2352 (decision 1028 A of Roman): the claims of our own HS256 tokens are
judged by joserfc, so `JWTConfig(secret=...)` needs the extra `auth-jwt`.
Without joserfc, `import beanie.auth` still works and the config gives
`MissingDependencyError` with the command to install it, never a raw
`ModuleNotFoundError`.
"""

from tests.support.process import IMPORT_BLOCKER, REPOSITORY, run_python

RUN = (
    "import importlib.abc, sys\nBLOCKED = {'joserfc'}\n"
    + IMPORT_BLOCKER
    + """
from beanie.auth import JWTConfig
from beanie.exceptions import MissingDependencyError
try:
    JWTConfig(secret="s" * 40, issuer="https://x.example", audience="api")
except MissingDependencyError as error:
    print(type(error).__name__, error.message, error.beanie_hint)
else:
    print("no error")
"""
)


def test_the_secret_path_without_joserfc_gives_the_missing_extra_error() -> (
    None
):
    done = run_python(
        RUN,
        cwd=REPOSITORY,
        env={"PYTHONPATH": str(REPOSITORY), "PATH": "/usr/bin"},
        isolated=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = done.stdout.strip().splitlines()[-1]
    assert line.startswith("MissingDependencyError ")
    assert "pip install 'beanie[auth-jwt]'" in line
