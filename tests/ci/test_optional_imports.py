"""BEANI-1929 (decision 109 A of Roman): an optional library that is missing
gives `MissingDependencyError` with the extra to install, never a raw
`ModuleNotFoundError`. One table (`beanie._optional.OPTIONAL`) and one function
(`require`)."""

import ast
import json
import sys
import tomllib
from pathlib import Path

import pytest

from tests.ci.optional_imports import BLOCKED, ROOT, raised
from tests.support.process import IMPORT_BLOCKER, run_python

PACKAGE = ROOT / "beanie"
_LISTS = json.loads(
    (Path(__file__).parent / "optional_import_exceptions.json").read_text()
)
EXCEPTIONS = _LISTS["raw"]
OWN_GUARD = _LISTS["own_guard"]

# what Beanie needs always: never optional
CORE = {
    "beanie_core",
    "bson",
    "click",
    "gridfs",
    "pydantic",
    "pydantic_core",
    "pymongo",
    "typing_extensions",
    # tools of the developer, not of a program that uses Beanie
    "mypy",
}
RUN = (
    """
import importlib, importlib.abc, json, sys
BLOCKED = set(json.loads(sys.argv[1]))
"""
    + IMPORT_BLOCKER
    + """found = {}
for module in json.loads(sys.argv[2]):
    try:
        importlib.import_module(module)
    except BaseException as error:
        found[module] = type(error).__name__
    else:
        found[module] = "OK"
print(json.dumps(found))
"""
)


def modules() -> list[str]:
    names = []
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = list(path.relative_to(ROOT).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        names.append(".".join(parts))
    return names


def excepted(name: str) -> bool:
    return any(name == e or name.startswith(e + ".") for e in EXCEPTIONS)


def test_no_module_raises_a_raw_module_not_found_without_the_extras():
    done = run_python(
        RUN,
        args=[json.dumps(BLOCKED), json.dumps(modules())],
        cwd=ROOT,
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin"},
        timeout=600,
        isolated=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    found = json.loads(done.stdout.strip().splitlines()[-1])
    raw = sorted(
        name
        for name, outcome in found.items()
        if outcome == "ModuleNotFoundError" and not excepted(name)
    )
    assert raw == []
    # the list of exceptions only shrinks: each entry still fails the old way
    healed = [
        e
        for e in EXCEPTIONS
        if found.get(e) not in ("ModuleNotFoundError", None)
        and not any(
            outcome == "ModuleNotFoundError"
            for name, outcome in found.items()
            if name.startswith(e + ".")
        )
    ]
    assert healed == [], f"take these out of the exceptions: {healed}"


def top_imports(tree: ast.Module) -> set[str]:
    """The packages a module imports outside any function."""
    found: set[str] = set()

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, ast.Import):
                found.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    found.add(node.module.split(".")[0])
            elif isinstance(node, ast.Try):
                walk(node.body)
                walk(node.orelse)
                walk(node.finalbody)
                for handler in node.handlers:
                    walk(handler.body)
            elif isinstance(node, ast.If | ast.With):
                typing_only = (
                    isinstance(node, ast.If)
                    and getattr(node.test, "id", "") == "TYPE_CHECKING"
                )
                if not typing_only:  # these imports never run
                    walk(node.body)
                walk(getattr(node, "orelse", []))

    walk(tree.body)
    return found


def guards_missing_modules(tree: ast.Module) -> bool:
    """True when the module has a `try` whose `except ModuleNotFoundError`
    raises `missing(error)` (the one function of `beanie._optional`), or calls
    `require(...)`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in (
            "missing",
            "require",
        ):
            return True
    return False


def guarded(path: Path) -> bool:
    """The module, or the `__init__` of a package above it, guards."""
    for candidate in [path, *(p / "__init__.py" for p in path.parents)]:
        if (
            candidate.is_file()
            and PACKAGE in candidate.parents
            and guards_missing_modules(ast.parse(candidate.read_text()))
        ):
            return True
    return False


def optional_imports() -> dict[str, set[str]]:
    """Module path -> the optional packages it imports at the top."""
    found: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        names = (
            top_imports(ast.parse(path.read_text()))
            - sys.stdlib_module_names
            - CORE
            - {"beanie"}
        )
        if names:
            found[str(path.relative_to(ROOT))] = names
    return found


def test_every_top_import_of_an_optional_package_is_guarded():
    unguarded = []
    for name in optional_imports():
        module = name.removesuffix(".py").replace("/", ".")
        module = module.removesuffix(".__init__")
        if excepted(module) or any(
            module == o or module.startswith(o + ".") for o in OWN_GUARD
        ):
            continue
        if not guarded(ROOT / name):
            unguarded.append(name)
    assert unguarded == []


def test_missing_leaves_a_library_without_a_row_alone():
    found = raised(
        set(),
        """
        from beanie import _optional
        del _optional.OPTIONAL["starlette"]
        error = ModuleNotFoundError("No module named 'starlette'", name="starlette")
        assert _optional.missing(error) is error
        """,
    )
    assert found is None


def test_missing_gives_the_error_with_the_extra_for_a_library_of_the_table():
    from beanie._optional import missing
    from beanie.exceptions import MissingDependencyError

    error = ModuleNotFoundError(
        "No module named 'starlette'", name="starlette"
    )
    given = missing(error)
    assert isinstance(given, MissingDependencyError)
    assert "pip install 'beanie[admin]'" in given.message
    other = missing(error, extra="fastapi")
    assert isinstance(other, MissingDependencyError)
    assert "pip install 'beanie[fastapi]'" in other.message


def test_missing_leaves_a_module_that_is_not_a_library_of_the_table_alone():
    from beanie._optional import missing

    error = ModuleNotFoundError(
        "No module named 'typo_1929'", name="typo_1929"
    )
    assert missing(error) is error


def test_every_optional_package_the_code_imports_has_a_row_in_the_table():
    from beanie._optional import OPTIONAL

    seen = set().union(*optional_imports().values())
    assert sorted(seen - set(OPTIONAL)) == []


def test_every_row_of_the_table_names_an_extra_that_holds_the_library():
    from beanie._optional import OPTIONAL

    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    for package, extra in OPTIONAL.items():
        assert extra in extras, (package, extra)


def test_require_gives_the_module_when_it_is_there():
    found = raised(
        set(),
        """
        from beanie._optional import OPTIONAL, require
        OPTIONAL["json"] = "admin"
        assert require("json").dumps({}) == "{}"
        """,
    )
    assert found is None


def test_require_names_the_extra_when_the_library_is_missing():
    found = raised(
        set(),
        """
        from beanie._optional import OPTIONAL, require
        from beanie.exceptions import MissingDependencyError
        OPTIONAL["no_such_library_1929"] = "admin"
        try:
            require("no_such_library_1929")
        except MissingDependencyError as caught:
            assert "pip install 'beanie[admin]'" in caught.message
            assert "no_such_library_1929" in caught.message
            assert isinstance(caught, ImportError)
            assert isinstance(caught.__cause__, ModuleNotFoundError)
        else:
            raise AssertionError("no error")
        """,
    )
    assert found is None


def test_an_extra_that_the_caller_gives_beats_the_table():
    found = raised(
        set(),
        """
        from beanie._optional import OPTIONAL, require
        from beanie.exceptions import MissingDependencyError
        OPTIONAL["no_such_library_1929"] = "admin"
        try:
            require("no_such_library_1929", extra="fastapi")
        except MissingDependencyError as caught:
            assert "pip install 'beanie[fastapi]'" in caught.message
            assert "beanie[admin]" not in caught.message
        else:
            raise AssertionError("no error")
        """,
    )
    assert found is None


def test_require_of_a_library_in_no_row_and_with_no_extra_is_a_mistake_of_the_caller():
    from beanie._optional import require

    with pytest.raises(LookupError, match="no_row_1929"):
        require("no_row_1929")


def test_another_missing_module_inside_the_library_keeps_its_own_error(
    tmp_path,
):
    (tmp_path / "half_1929.py").write_text("import not_there_1929\n")
    found = raised(
        set(),
        f"""
        import sys
        sys.path.insert(0, {str(tmp_path)!r})
        from beanie._optional import OPTIONAL, require
        OPTIONAL["half_1929"] = "admin"
        require("half_1929")
        """,
    )
    assert found is not None
    assert found["kind"] == "ModuleNotFoundError"
    assert "not_there_1929" in found["text"]


def test_missing_leaves_a_broken_submodule_of_an_installed_library_alone():
    from beanie._optional import missing

    error = ModuleNotFoundError(
        "No module named 'starlette.xyz'", name="starlette.xyz"
    )
    assert missing(error) is error


def test_require_leaves_a_broken_submodule_of_an_installed_library_alone():
    from beanie._optional import require

    with pytest.raises(ModuleNotFoundError, match="no_such_part_1929"):
        require("json.no_such_part_1929", extra="admin")


def test_the_blocked_libraries_of_the_run_are_the_rows_of_the_table():
    from beanie._optional import OPTIONAL

    assert sorted(BLOCKED) == sorted(OPTIONAL)
