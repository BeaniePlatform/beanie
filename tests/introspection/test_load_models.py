"""Loading Document models from importable modules, CLI --root handling,
import error causes, and comma-separated module name parsing."""

import inspect
import sys
import textwrap
import uuid
from pathlib import Path

import click
import pytest

from beanie.exceptions import IntrospectionError, ModelImportError
from beanie.executors._common import load_models_or_stop
from beanie.platform.introspection._import import (
    import_documents,
    module_names,
)
from beanie.platform.introspection._models import load_models
from tests.support.introspection import pythonpath_env
from tests.support.process import run_python

pytestmark = pytest.mark.feature

SAMPLE_MODULE = textwrap.dedent(
    """
    from beanie import Document

    class Gadget(Document):
        name: str
    """
)


def _make_project(tmp_path: Path, package_name: str = "demo_shop") -> Path:
    package = tmp_path / package_name
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "models.py").write_text(SAMPLE_MODULE, encoding="utf-8")
    return tmp_path


# --------------------------------------------------- load_models and sys.path


def test_loading_does_not_touch_the_import_path(tmp_path):
    project = _make_project(tmp_path)
    code = textwrap.dedent(
        """
        import sys
        from beanie.platform.introspection._models import load_models

        before = list(sys.path)
        found = load_models(["demo_shop.models"])
        assert [cls.__name__ for cls in found] == ["Gadget"]
        assert sys.path == before
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


def test_a_folder_that_is_not_importable_is_an_error_with_a_hint(tmp_path):
    _make_project(tmp_path, package_name="unlisted_shop_pkg")
    before = list(sys.path)
    with pytest.raises(IntrospectionError) as error:
        load_models(["unlisted_shop_pkg.models"])
    message = str(error.value)
    assert "unlisted_shop_pkg.models" in message
    assert "project root" in message
    assert "PYTHONPATH" in message
    assert "--root" in message
    assert (
        "Run from the project root, set PYTHONPATH, or pass --root."
        in error.value.beanie_hint
    )
    assert sys.path == before


def test_the_root_argument_is_gone():
    assert list(inspect.signature(load_models).parameters) == ["modules"]


def test_a_broken_module_inside_the_project_keeps_its_own_message(tmp_path):
    project = _make_project(tmp_path)
    (project / "demo_shop" / "broken.py").write_text(
        "import missing_dependency_for_broken_module\n", encoding="utf-8"
    )
    code = textwrap.dedent(
        """
        from beanie.exceptions import IntrospectionError
        from beanie.platform.introspection._models import load_models

        try:
            load_models(["demo_shop.broken"])
        except IntrospectionError as error:
            message = str(error)
            assert "missing_dependency_for_broken_module" in message, message
            assert "--root" not in message, message
            assert (
                "Check the dotted name and that the module imports without an error."
                in error.beanie_hint
            ), error.beanie_hint
        else:
            raise AssertionError("expected IntrospectionError")
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


def test_the_command_adds_the_root_once_at_start(tmp_path):
    project = _make_project(tmp_path)
    code = textwrap.dedent(
        f"""
        import sys
        from click.testing import CliRunner
        from beanie.executors.cli import cli

        root = {str(project)!r}
        for _ in range(2):
            result = CliRunner().invoke(
                cli, ["--root", root, "inspect", "--help"]
            )
            assert result.exit_code == 0, result.output
            assert sys.path.count(root) == 1, sys.path
        """
    )
    result = run_python(code, isolated=False)
    assert result.returncode == 0, result.stderr


def test_the_command_without_root_puts_the_current_folder_on_the_path(
    tmp_path,
):
    project = _make_project(tmp_path)
    code = textwrap.dedent(
        f"""
        import sys
        from click.testing import CliRunner
        from beanie.executors.cli import cli

        result = CliRunner().invoke(cli, ["inspect", "--help"])
        assert result.exit_code == 0, result.output
        assert {str(project)!r} in sys.path, sys.path
        """
    )
    result = run_python(code, cwd=project, isolated=False)
    assert result.returncode == 0, result.stderr


# -------------------------------------------------------- import error cause


def test_an_import_that_fails_keeps_its_error_as_the_cause():
    with pytest.raises(ModelImportError) as caught:
        import_documents(["no_such_beanie_models_module"])
    text = str(caught.value)
    assert "ModuleNotFoundError" in text
    assert "no network and no secret" in text
    assert (
        "read settings inside a function, not at import time"
        in caught.value.beanie_hint
    )
    assert isinstance(caught.value.__cause__, ModuleNotFoundError)


@pytest.mark.parametrize(
    "exc_expr, exc_name",
    [
        ("asyncio.CancelledError()", "CancelledError"),
        ("GeneratorExit()", "GeneratorExit"),
        ("KeyboardInterrupt()", "KeyboardInterrupt"),
    ],
)
def test_import_documents_propagates_base_exceptions(
    tmp_path, exc_expr, exc_name
):
    project = _make_project(tmp_path)
    (project / "demo_shop" / "aborted.py").write_text(
        f"import asyncio\nraise {exc_expr}\n", encoding="utf-8"
    )
    code = textwrap.dedent(
        f"""
        import asyncio
        from beanie.platform.introspection._import import import_documents

        try:
            import_documents(["demo_shop.aborted"])
        except BaseException as error:
            assert type(error).__name__ == {exc_name!r}, type(error)
        else:
            raise AssertionError("expected base exception to propagate")
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


def test_import_documents_wraps_system_exit_as_model_import_error(tmp_path):
    project = _make_project(tmp_path)
    (project / "demo_shop" / "exiting.py").write_text(
        "import sys\nsys.exit(2)\n", encoding="utf-8"
    )
    code = textwrap.dedent(
        """
        from beanie.exceptions import ModelImportError
        from beanie.platform.introspection._import import import_documents

        try:
            import_documents(["demo_shop.exiting"])
        except ModelImportError as error:
            assert "SystemExit" in str(error), str(error)
            assert (
                "read settings inside a function, not at import time"
                in error.beanie_hint
            ), error.beanie_hint
            assert isinstance(error.__cause__, SystemExit), error.__cause__
        else:
            raise AssertionError("expected ModelImportError")
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "module_name, source, exc_name",
    [
        ("bad_syntax", "def broken(:\n", "SyntaxError"),
        (
            "bad_name",
            "missing_value = undefined_symbol_for_test\n",
            "NameError",
        ),
    ],
)
def test_load_models_wraps_module_errors_as_introspection_error(
    tmp_path, module_name, source, exc_name
):
    project = _make_project(tmp_path)
    (project / "demo_shop" / f"{module_name}.py").write_text(
        source, encoding="utf-8"
    )
    code = textwrap.dedent(
        f"""
        import sys
        from beanie.exceptions import IntrospectionError
        from beanie.platform.introspection._models import load_models

        before = list(sys.path)
        try:
            load_models(["demo_shop.{module_name}"])
        except IntrospectionError as error:
            message = str(error)
            assert "demo_shop.{module_name}" in message, message
            assert {exc_name!r} in message, message
            assert (
                "Check the dotted name and that the module imports without an error."
                in error.beanie_hint
            ), error.beanie_hint
            assert type(error.__cause__).__name__ == {exc_name!r}, error.__cause__
            assert sys.path == before
        else:
            raise AssertionError("expected IntrospectionError")
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "exc_expr, exc_name",
    [
        ("asyncio.CancelledError()", "CancelledError"),
        ("GeneratorExit()", "GeneratorExit"),
        ("KeyboardInterrupt()", "KeyboardInterrupt"),
    ],
)
def test_load_models_propagates_base_exceptions(tmp_path, exc_expr, exc_name):
    project = _make_project(tmp_path)
    (project / "demo_shop" / "aborted_load.py").write_text(
        f"import asyncio\nraise {exc_expr}\n", encoding="utf-8"
    )
    code = textwrap.dedent(
        f"""
        import asyncio
        from beanie.platform.introspection._models import load_models

        try:
            load_models(["demo_shop.aborted_load"])
        except BaseException as error:
            assert type(error).__name__ == {exc_name!r}, type(error)
        else:
            raise AssertionError("expected base exception to propagate")
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


# ------------------------------------------------------- module_names helper


def test_a_wrong_module_name_gets_the_comma_example_without_a_wrong_flag():
    with pytest.raises(ModelImportError) as caught:
        module_names("app models", "the modules")
    hint = caught.value.beanie_hint
    assert "app.models,app.users" in hint
    assert "--models" not in hint


def test_the_names_are_split_on_commas():
    assert module_names("app.models, app.users") == [
        "app.models",
        "app.users",
    ]


def test_loading_discovers_views_alongside_documents(tmp_path):
    project = _make_project(tmp_path)
    (project / "demo_shop" / "models.py").write_text(
        textwrap.dedent(
            """
            from pydantic import BaseModel
            from beanie import Document, View

            class HelperPart(BaseModel):
                label: str

            class Gadget(Document):
                name: str
                price: int

            class GadgetView(View):
                name: str
                price: int

                class Settings:
                    name = "tm_gadget_view"
                    source = Gadget
                    pipeline = [{"$match": {"price": {"$gte": 10}}}]
            """
        ),
        encoding="utf-8",
    )
    code = textwrap.dedent(
        """
        from beanie.platform.introspection._models import load_models

        found = load_models(["demo_shop.models"])
        assert [cls.__name__ for cls in found] == ["Gadget", "GadgetView"], [
            cls.__name__ for cls in found
        ]
        """
    )
    result = run_python(code, env=pythonpath_env(project), isolated=False)
    assert result.returncode == 0, result.stderr


def test_load_models_or_stop_filters_views_and_rejects_view_only_module(
    tmp_path: Path,
) -> None:
    pkg_name = f"stop_filter_pkg_{uuid.uuid4().hex[:8]}"
    package = tmp_path / pkg_name
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "mixed.py").write_text(
        textwrap.dedent(
            """
            from beanie import Document, View

            class Gadget(Document):
                name: str

            class GadgetView(View):
                name: str

                class Settings:
                    name = "tm_gadget_view"
                    source = Gadget
                    pipeline = [{"$project": {"name": 1}}]
            """
        ),
        encoding="utf-8",
    )
    (package / "views_only.py").write_text(
        textwrap.dedent(
            """
            from beanie import View

            class SummaryOnlyView(View):
                name: str

                class Settings:
                    name = "summary_only_view"
                    source = "gadgets"
                    pipeline = [{"$project": {"name": 1}}]
            """
        ),
        encoding="utf-8",
    )

    root = str(tmp_path)
    sys.path.insert(0, root)
    try:
        found = load_models_or_stop((f"{pkg_name}.mixed",))
        assert [cls.__name__ for cls in found] == ["Gadget"]

        with pytest.raises(click.ClickException) as caught:
            load_models_or_stop((f"{pkg_name}.views_only",))
        assert "no Beanie documents were found" in caught.value.message
        assert f"{pkg_name}.views_only" in caught.value.message
    finally:
        sys.path.remove(root)
