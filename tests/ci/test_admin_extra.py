"""`pip install beanie[admin]` is enough to import the admin package (#784).

The test imports `beanie.platform.admin` in a fresh interpreter in which the packages of
every OTHER extra (those that the required dependencies and the extra `admin`
do not install) cannot be found: they raise `ImportError`, as they do in a
clean environment. The notebook client `beanie_notebook` was imported at the
top of the admin package while only the extra `notebook` had it, so a clean
install of `beanie[admin]` could not start.
"""

import subprocess
import tomllib

from tests.support.process import IMPORT_BLOCKER, REPOSITORY, run_python

REPO = REPOSITORY

# the import name of a distribution, where it differs from its name
IMPORT_NAMES = {
    "python-multipart": "multipart",
    "pydantic-ai-slim": "pydantic_ai",
    "pymongo": "pymongo",
    "beanie-core": "beanie_core",
    "typing-extensions": "typing_extensions",
}
SCRIPT = (
    """
import importlib, importlib.abc, sys

BLOCKED = set(sys.argv[2].split(","))
sys.path.insert(0, sys.argv[3])
"""
    + IMPORT_BLOCKER
    + """
importlib.import_module(sys.argv[1])
print("ok")
"""
)


def _requirement_name(text: str) -> str:
    for char in "<>=!~;[ (":
        text = text.split(char)[0]
    return text.strip().lower()


def _roots(names: list[str]) -> set[str]:
    return {
        IMPORT_NAMES.get(name, name).replace("-", "_")
        for name in map(_requirement_name, names)
    }


def _blocked_roots(extras: list[str]) -> set[str]:
    """Import names of the packages of the other extras, minus the ones that
    the required dependencies and the chosen extras install."""
    project = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))[
        "project"
    ]
    installed = list(project["dependencies"])
    for extra in extras:
        installed += project["optional-dependencies"][extra]
    others: list[str] = []
    for name, items in project["optional-dependencies"].items():
        if name not in extras and name not in ("test", "doc", "ci"):
            others += items
    return _roots(others) - _roots(installed)


def _imports_cleanly(
    module: str, extras: list[str]
) -> subprocess.CompletedProcess:
    allowed = ",".join(sorted(_blocked_roots(extras)))
    return run_python(SCRIPT, args=[module, allowed, str(REPO)], cwd=REPO)


def test_the_admin_package_imports_with_only_the_admin_extra():
    done = _imports_cleanly("beanie.platform.admin", ["admin"])
    assert done.stdout.strip() == "ok", done.stderr[-600:]


def test_the_admin_command_module_imports_with_only_the_admin_extra():
    done = _imports_cleanly("beanie.executors._admin_server", ["admin"])
    assert done.stdout.strip() == "ok", done.stderr[-600:]


def test_the_mcp_package_imports_with_only_the_mcp_extra():
    done = _imports_cleanly("beanie.platform.mcp", ["mcp"])
    assert done.stdout.strip() == "ok", done.stderr[-600:]
