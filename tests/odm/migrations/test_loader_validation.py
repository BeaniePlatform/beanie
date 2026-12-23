"""Loader validation: typos in Forward/Backward and undecorated async methods."""

from pathlib import Path

import pytest

from beanie.exceptions import MigrationError
from beanie.migrations._runner import _classes_of

pytestmark = pytest.mark.unit


def _load(tmp_path: Path, source: str) -> tuple[type | None, type | None]:
    file = tmp_path / "migration_probe.py"
    file.write_text(source, encoding="utf-8")
    return _classes_of(file)


@pytest.mark.parametrize(
    "written, expected",
    [
        ("Foward", "Forward"),
        ("forward", "Forward"),
        ("Forwards", "Forward"),
        ("Backwards", "Backward"),
        ("Backwrad", "Backward"),
    ],
)
def test_a_misspelled_class_is_refused_with_the_nearest_name(
    tmp_path: Path, written: str, expected: str
) -> None:
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, f"class {written}:\n    pass\n")
    assert written in str(caught.value)
    assert f"did you mean {expected}" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Forward or Backward" in caught.value.beanie_hint


def test_a_typo_next_to_a_good_class_is_still_refused(tmp_path: Path) -> None:
    source = "class Forward:\n    pass\n\n\nclass Backwrad:\n    pass\n"
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, source)
    assert "did you mean Backward" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Forward or Backward" in caught.value.beanie_hint


def test_the_empty_template_is_allowed(tmp_path: Path) -> None:
    forward, backward = _load(tmp_path, "class Forward: ...\n")
    assert forward is not None
    assert backward is None


def test_a_file_with_only_a_backward_class_is_allowed(tmp_path: Path) -> None:
    forward, backward = _load(tmp_path, "class Backward: ...\n")
    assert forward is None
    assert backward is not None


def test_an_empty_file_is_allowed(tmp_path: Path) -> None:
    assert _load(tmp_path, "") == (None, None)


def test_a_helper_class_with_another_name_is_allowed(tmp_path: Path) -> None:
    source = "class Helper:\n    pass\n\n\nclass Forward: ...\n"
    forward, _ = _load(tmp_path, source)
    assert forward is not None


def test_a_class_with_a_good_name_imported_from_elsewhere_is_allowed(
    tmp_path: Path,
) -> None:
    source = "from collections import OrderedDict as Forwards\n"
    assert _load(tmp_path, source) == (None, None)


@pytest.mark.parametrize("side", ["Forward", "Backward"])
def test_an_async_method_without_a_decorator_is_refused(
    tmp_path: Path, side: str
) -> None:
    source = (
        f"class {side}:\n    async def change(self, session):\n        pass\n"
    )
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, source)
    text = str(caught.value)
    assert f"{side}.change" in text
    assert "iterative_migration" in text
    assert "free_fall_migration" in text
    assert caught.value.beanie_hint is not None
    assert "@iterative_migration()" in caught.value.beanie_hint


def test_an_async_method_in_a_base_class_is_refused_too(
    tmp_path: Path,
) -> None:
    source = (
        "class Base:\n"
        "    async def change(self, session):\n"
        "        pass\n\n\n"
        "class Forward(Base): ...\n"
    )
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, source)
    assert "Forward.change" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "@iterative_migration()" in caught.value.beanie_hint


def test_a_decorated_function_is_allowed(tmp_path: Path) -> None:
    source = (
        "from beanie.migrations import free_fall_migration\n\n\n"
        "class Forward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def change(self, session):\n"
        "        pass\n"
    )
    forward, _ = _load(tmp_path, source)
    assert forward is not None


def test_a_plain_method_is_allowed(tmp_path: Path) -> None:
    source = "class Forward:\n    def helper(self):\n        return 1\n"
    forward, _ = _load(tmp_path, source)
    assert forward is not None


@pytest.mark.parametrize(
    "source",
    [
        "class Reward:\n    def total(self):\n        return 1\n\n\n"
        "class Backward: ...\n",
        "class Forwarder:\n    steps = 3\n\n\nclass Backward: ...\n",
        "class Awkward:\n    pass_through = True\n\n\nclass Forward: ...\n",
        "class Backwater:\n    def depth(self):\n        return 2\n\n\n"
        "class Forward: ...\n",
    ],
)
def test_a_helper_class_with_a_real_body_is_not_a_typo(
    tmp_path: Path, source: str
) -> None:
    forward, backward = _load(tmp_path, source)
    assert (forward is None) != (backward is None)


def test_a_misspelled_class_that_holds_a_migration_is_refused(
    tmp_path: Path,
) -> None:
    source = (
        "from beanie.migrations import free_fall_migration\n\n\n"
        "class Foward:\n"
        "    @free_fall_migration(document_models=[])\n"
        "    async def change(self, session):\n"
        "        pass\n"
    )
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, source)
    assert "did you mean Forward" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Forward or Backward" in caught.value.beanie_hint


def test_an_async_method_of_a_base_class_from_another_module_is_allowed(
    tmp_path: Path,
) -> None:
    source = (
        "from unittest import IsolatedAsyncioTestCase\n\n\n"
        "class Forward(IsolatedAsyncioTestCase): ...\n"
    )
    forward, _ = _load(tmp_path, source)
    assert forward is not None


@pytest.mark.parametrize("kind", ["staticmethod", "classmethod"])
def test_an_async_static_or_class_method_without_a_decorator_is_refused(
    tmp_path: Path, kind: str
) -> None:
    argument = "cls" if kind == "classmethod" else "session"
    source = (
        "class Forward:\n"
        f"    @{kind}\n"
        f"    async def change({argument}):\n"
        "        pass\n"
    )
    with pytest.raises(MigrationError) as caught:
        _load(tmp_path, source)
    assert "Forward.change" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "@iterative_migration()" in caught.value.beanie_hint
