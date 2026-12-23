"""Unit tests enforcing the beanie.notebook._container package boundary and optional deps."""

from __future__ import annotations

import importlib.util
import json

import pytest

from tests.ci.import_scan import imports_of
from tests.support.process import (
    IMPORT_BLOCKER,
    REPOSITORY,
    environment_without_coverage,
    run_python,
)

pytestmark = pytest.mark.unit

BEANIE = REPOSITORY / "beanie"
TESTS = REPOSITORY / "tests"
OLD_CONTAINER_PARTS = ("beanie", "platform", "admin", "_container")
OLD_CONTAINER_PKG = ".".join(OLD_CONTAINER_PARTS)
NEW_CONTAINER_PKG = "beanie.notebook._container"


def _package_of(path_rel_to_root: str) -> str:
    parts = path_rel_to_root.split("/")[:-1]
    return ".".join(parts)


def _container_modules() -> list[str]:
    container_dir = BEANIE / "notebook" / "_container"
    modules = [
        path.stem
        for path in sorted(container_dir.glob("*.py"))
        if path.stem != "__init__"
    ]
    assert modules, f"no python modules found under {container_dir}"
    return modules


def test_container_runtime_imports_without_admin_fastapi_or_jinja2() -> None:
    """beanie.notebook._container and runner executors import without admin, fastapi, or jinja2."""
    modules = _container_modules()
    script = (
        "import importlib, json, sys\n"
        'BLOCKED = ("beanie.platform.admin", "fastapi", "jinja2")\n'
        + IMPORT_BLOCKER
        + """
import beanie.notebook._container
for name in json.loads(sys.argv[1]):
    importlib.import_module("beanie.notebook._container." + name)

import beanie.executors._notebook_login
import beanie.executors._notebook_runner

leaked = [
    m for m in sys.modules
    if any(m == p or m.startswith(p + ".") for p in BLOCKED)
]
print(json.dumps({"leaked": sorted(leaked)}))
"""
    )

    result = run_python(
        script,
        args=[json.dumps(modules)],
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"leaked": []}


def test_old_admin_container_package_is_completely_removed() -> None:
    """Old container package under admin is deleted with zero shims or re-exports."""
    old_dir = REPOSITORY.joinpath(*OLD_CONTAINER_PARTS)
    new_init = (
        REPOSITORY / "beanie" / "notebook" / "_container" / "__init__.py"
    )
    assert not old_dir.exists(), (
        f"old container directory still exists: {old_dir}"
    )
    assert importlib.util.find_spec(OLD_CONTAINER_PKG) is None, (
        f"old container package is still importable: {OLD_CONTAINER_PKG}"
    )
    assert new_init.is_file(), f"new container package missing: {new_init}"
    assert importlib.util.find_spec(NEW_CONTAINER_PKG) is not None


def test_zero_imports_of_old_admin_container_path_in_code_and_tests() -> None:
    """No Python file in beanie/ or tests/ imports the old admin container path."""
    stale: list[str] = []
    for root in (BEANIE, TESTS):
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPOSITORY).as_posix()
            for module, line in imports_of(
                path.read_text(encoding="utf-8"),
                _package_of(rel),
                include_type_checking=True,
            ):
                if module == OLD_CONTAINER_PKG or module.startswith(
                    OLD_CONTAINER_PKG + "."
                ):
                    stale.append(f"{rel}:{line} imports {module}")
    assert stale == [], f"stale imports of old container path: {stale[:10]}"


def test_container_package_has_no_admin_or_web_imports() -> None:
    """Every module in beanie/notebook/_container/ has zero admin, fastapi, or jinja2 imports."""
    container_dir = BEANIE / "notebook" / "_container"
    files = sorted(container_dir.rglob("*.py"))
    assert files, f"no python files found under {container_dir}"
    forbidden = ("beanie.platform.admin", "fastapi", "jinja2")
    violations: list[str] = []
    for path in files:
        rel = path.relative_to(REPOSITORY).as_posix()
        for module, line in imports_of(
            path.read_text(encoding="utf-8"),
            _package_of(rel),
            include_type_checking=True,
        ):
            if any(
                module == prefix or module.startswith(prefix + ".")
                for prefix in forbidden
            ):
                violations.append(f"{rel}:{line} imports {module}")
    assert violations == [], f"forbidden imports in _container: {violations}"


@pytest.mark.parametrize("library", ["starlette", "httpx2"])
def test_container_http_missing_optional_deps_raise_missing_dependency_error_with_hint(
    library: str,
) -> None:
    """Importing beanie.notebook._container.http without starlette or httpx2 raises MissingDependencyError with hint."""
    script = (
        "import importlib, json, sys\n"
        "BLOCKED = (sys.argv[1],)\n"
        + IMPORT_BLOCKER
        + """
from beanie.exceptions import MissingDependencyError

try:
    importlib.import_module("beanie.notebook._container.http")
except BaseException as error:
    print(json.dumps({
        "type": type(error).__name__,
        "is_missing": isinstance(error, MissingDependencyError),
        "message": str(error),
        "hint": getattr(error, "beanie_hint", None),
    }))
else:
    print(json.dumps({"type": "OK", "is_missing": False, "message": "", "hint": None}))
"""
    )
    result = run_python(
        script,
        args=[library],
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["is_missing"] is True, payload
    assert payload["type"] == "MissingDependencyError", payload
    assert library in payload["message"], payload
    assert payload["hint"] == "Run: pip install 'beanie[admin]'."


def test_container_engine_missing_docker_raises_container_error_with_notebook_hint() -> (
    None
):
    """Importing engine without docker succeeds; using DockerExecutor raises ContainerError with notebook hint."""
    script = (
        "import asyncio, json, sys\n"
        'BLOCKED = ("docker",)\n'
        + IMPORT_BLOCKER
        + """
from beanie.exceptions import ContainerError
from beanie.notebook._container.engine import DockerExecutor

executor = DockerExecutor()
try:
    asyncio.run(executor.list_labeled("beanie.runner", "r1"))
except BaseException as error:
    print(json.dumps({
        "type": type(error).__name__,
        "is_container": isinstance(error, ContainerError),
        "code": getattr(error, "beanie_code", None),
        "message": str(error),
        "hint": getattr(error, "beanie_hint", None),
    }))
else:
    print(json.dumps({"type": "OK", "is_container": False, "code": None, "message": "", "hint": None}))
"""
    )
    result = run_python(
        script,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["is_container"] is True, payload
    assert payload["code"] == "engine", payload
    assert "Docker SDK is not installed" in payload["message"], payload
    assert payload["hint"] == "Run: pip install 'beanie[notebook]'."


def test_admin_imports_and_creates_app_without_httpx2_when_notebook_is_off() -> (
    None
):
    """beanie.platform.admin imports and builds an app without httpx2 when notebook mode is off."""
    script = (
        "import json, sys\n"
        'BLOCKED = ("httpx2",)\n'
        + IMPORT_BLOCKER
        + """
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app, new_key

app = create_admin_app(
    AdminConfig(key=new_key(), notebook=NotebookMode.OFF),
    models=[],
)
print(json.dumps({
    "app_type": type(app).__name__,
    "httpx2_loaded": "httpx2" in sys.modules,
}))
"""
    )
    result = run_python(
        script,
        cwd=REPOSITORY,
        env=environment_without_coverage(),
        isolated=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"app_type": "FastAPI", "httpx2_loaded": False}
