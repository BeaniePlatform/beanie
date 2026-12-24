"""BEANI-1929 slice 2 (decision 109 A of Roman): the text that tells a person
which extra to install is written in ONE place (`beanie._optional`). A lazy
import inside a function (the executors, the encryption, the exports) asks
`require` or `missing`, it does not write its own `pip install` line."""

import ast
import re

from tests.ci.optional_imports import raised
from tests.support.process import IMPORT_BLOCKER, REPOSITORY

PACKAGE = REPOSITORY / "beanie"

# the one file that writes an install command: the table and its helpers.
# Nothing else is allowed, and this stays one file (BEANI-2354).
OWNER = "beanie/_optional.py"
# texts and names of a hand-written install hint
TEXTS = ("pip install", "needs the package", "is not installed: ")
NAMES = re.compile(r"^_*(INSTALL|EXTRA_HINT)\w*$")


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
            ):
                found.add(id(body[0].value))
    return found


def _install_texts() -> list[str]:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        name = path.relative_to(PACKAGE.parent).as_posix()
        if name == OWNER:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in skip
                and any(text in node.value for text in TEXTS)
            ):
                found.append(f"{name}:{node.lineno}")
            if isinstance(node, ast.Name) and NAMES.match(node.id):
                found.append(f"{name}:{node.lineno} {node.id}")
            if isinstance(node, ast.FunctionDef) and NAMES.match(node.name):
                found.append(f"{name}:{node.lineno} {node.name}")
    return found


def test_no_module_writes_its_own_install_command():
    assert _install_texts() == []


def test_missing_names_the_extra_that_the_caller_gives_for_a_library_off_the_table():
    from beanie._optional import missing
    from beanie.exceptions import MissingDependencyError

    error = ModuleNotFoundError("No module named 'msal'", name="msal")
    given = missing(error, extra="auth-entra", package="msal")
    assert isinstance(given, MissingDependencyError)
    assert "the package msal is not installed" in given.message
    assert "pip install 'beanie[auth-entra]'" in given.message


def test_a_namespace_that_is_missing_names_the_library_the_caller_guards():
    from beanie._optional import missing
    from beanie.exceptions import MissingDependencyError

    error = ModuleNotFoundError("No module named 'google'", name="google")
    given = missing(error, extra="auth-google", package="google.auth")
    assert isinstance(given, MissingDependencyError)
    assert "the package google.auth is not installed" in given.message


def test_a_part_of_a_library_off_the_table_keeps_its_own_error():
    from beanie._optional import missing

    error = ModuleNotFoundError(
        "No module named 'google.auth.foo'", name="google.auth.foo"
    )
    assert missing(error, extra="auth-google", package="google.auth") is error


def test_a_caller_extra_does_not_turn_a_part_of_a_table_library_into_a_hint():
    from beanie._optional import missing

    error = ModuleNotFoundError(
        "No module named 'joserfc.errors'", name="joserfc.errors"
    )
    assert missing(error, extra="auth-jwt") is error


def test_missing_and_require_say_the_same_words():
    found = raised(
        {"starlette"},
        """
        from beanie._optional import missing, require
        try:
            require("starlette")
        except Exception as caught:
            wanted = caught
        error = ModuleNotFoundError("No module named 'starlette'", name="starlette")
        said = missing(error)
        assert (said.message, said.beanie_hint) == (
            wanted.message, wanted.beanie_hint)
        raise said
        """,
    )
    assert found is not None
    assert found["kind"] == "MissingDependencyError"
    assert "pip install 'beanie[admin]'" in found["text"]


def test_pip_command_is_the_one_text_of_an_install_line():
    from beanie._optional import install_command, pip_command

    assert pip_command("beanie-core>=0.2,<0.3", upgrade=True) == (
        "pip install -U 'beanie-core>=0.2,<0.3'"
    )
    assert pip_command("beanie") == "pip install 'beanie'"
    assert install_command("admin") == "pip install 'beanie[admin]'"


def test_a_missing_docker_sdk_names_the_extra_of_the_table():
    found = raised(
        {"docker"},
        """
        from beanie.executors._notebook_image import _client
        _client(None)
        """,
    )
    assert found is not None
    assert found["kind"] == "ContainerError"
    said = f"{found['text']} {found['hint']}"
    assert "pip install 'beanie[notebook]'" in said


BROKEN_DOCKER = (
    'BLOCKED = {"docker": ImportError("broken install")}\n' + IMPORT_BLOCKER
)


def test_a_broken_docker_sdk_is_not_called_missing():
    found = raised(
        set(),
        BROKEN_DOCKER
        + """
from beanie.executors._notebook_image import _client
_client(None)
""",
    )
    assert found is not None
    assert found["kind"] == "ContainerError"
    assert "cannot be imported: broken install" in found["text"]


# -- admin and mcp (BEANI-1929 slice 3) ----------------------------------------


def test_a_missing_assistant_package_names_the_extra_of_the_table():
    from beanie._optional import install_command

    found = raised(
        {"anthropic"},
        """
        from beanie.platform.admin._assistant import default_model_factory
        default_model_factory("anthropic", "x", None)
        """,
    )
    assert found is not None
    assert found["kind"] == "AssistantError"
    said = f"{found['text']} {found['hint']}"
    assert install_command("admin-chat") in said
    assert "pip install 'beanie[admin-chat]'.'" not in said


def test_a_missing_docker_sdk_of_the_panel_names_the_extra_of_the_table():
    from beanie._optional import install_command

    found = raised(
        {"docker"},
        """
        from beanie.notebook._container.engine import DockerExecutor
        DockerExecutor()._engine()
        """,
    )
    assert found is not None
    assert found["kind"] == "ContainerError"
    said = f"{found['text']} {found['hint']}"
    assert install_command("notebook") in said
    assert "pip install docker" not in said


def test_a_broken_docker_sdk_of_the_panel_is_not_called_missing():
    found = raised(
        set(),
        BROKEN_DOCKER
        + """
from beanie.notebook._container.engine import DockerExecutor
DockerExecutor()._engine()
""",
    )
    assert found is not None
    assert found["kind"] == "ContainerError"
    assert "cannot be imported: broken install" in found["text"]


def test_the_text_of_an_off_assistant_is_the_command_of_the_table():
    from beanie._optional import install_command
    from beanie.platform.admin import _notebook_setup

    assert (
        install_command("admin-chat")
        in _notebook_setup.ASSISTANT_NEEDS_PACKAGE
    )
