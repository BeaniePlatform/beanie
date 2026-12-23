"""The library blocker of the optional-import tests (BEANI-1929): a child
process in which the libraries of the extras cannot be imported."""

import json
import textwrap

from tests.support.process import IMPORT_BLOCKER, REPOSITORY, run_python

ROOT = REPOSITORY

# libraries that are blocked in the run of every module (the extras)
BLOCKED = [
    "aiomcache",
    "anyio",
    "authlib",
    "cryptography",
    "docker",
    "fastapi",
    "httpx2",
    "jinja2",
    "joserfc",
    "markupsafe",
    "mcp",
    "multipart",
    "pandas",
    "polars",
    "pyarrow",
    "pydantic_ai",
    "python_multipart",
    "redis",
    "resvg_py",
    "starlette",
    "strawberry",
    "uvicorn",
    "valkey",
    "webauthn",
]


def raised(libraries: set[str], body: str) -> dict[str, str] | None:
    """Run `body` (statements) in a new process that cannot import
    `libraries` (via `IMPORT_BLOCKER`). The error that it raises, as
    `{"kind", "text", "hint"}`, or None when it raises nothing."""
    code = (
        f"import json, sys\nBLOCKED = {libraries!r}\n"
        + IMPORT_BLOCKER
        + "try:\n"
        + textwrap.indent(textwrap.dedent(body), "    ")
        + "\nexcept BaseException as error:\n"
        "    print(json.dumps({'kind': type(error).__name__,\n"
        "        'text': str(error),\n"
        "        'hint': getattr(error, 'beanie_hint', None) or ''}))\n"
        "else:\n"
        "    print('null')\n"
    )
    done = run_python(code, cwd=ROOT, isolated=False, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])
