"""The Python policy of v3 (#528): the minimum is the oldest Python that
python.org still supports (3.11), and 3.14 and 3.15 are supported. The
package says so in pyproject.toml and needs no backport of tomllib."""

import tomllib

from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def _project() -> dict:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]


def test_requires_python_starts_at_3_11_and_covers_3_15():
    assert _project()["requires-python"] == ">=3.11,<3.16"


def test_classifiers_list_3_11_to_3_15_and_no_3_10():
    versions = {
        item.rsplit("::", 1)[1].strip()
        for item in _project()["classifiers"]
        if item.startswith("Programming Language :: Python :: 3.")
    }
    assert versions == {"3.11", "3.12", "3.13", "3.14", "3.15"}


def test_no_extra_needs_the_tomli_backport():
    project = _project()
    groups = [project["dependencies"]]
    groups += list(project["optional-dependencies"].values())
    assert [
        entry
        for group in groups
        for entry in group
        if entry.startswith("tomli>") or entry.startswith("tomli;")
    ] == []


def test_the_source_imports_tomllib_without_a_fallback():
    found = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "beanie").rglob("*.py")
        if "tomli as" in path.read_text(encoding="utf-8")
    ]
    assert found == []


# the public texts say the same as pyproject.toml (#967)

TEXTS = (
    "README.md",
    "docs/index.md",
    "docs/odm/quickstart.md",
    "docs/odm/native-core.md",
    "docs/project/development.md",
    "rust/README.md",
)


def test_the_public_texts_do_not_promise_python_3_10():
    found = []
    for name in TEXTS:
        text = (ROOT / name).read_text(encoding="utf-8")
        if "Python 3.10" in text or "from 3.10" in text:
            found.append(name)
    assert found == []


def test_the_front_pages_give_the_range_of_pyproject():
    assert _project()["requires-python"] == ">=3.11,<3.16"
    for name in ("README.md", "docs/index.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "Python 3.11 to 3.15" in text, name


def _floor_spec() -> str:
    return _project()["requires-python"].split(",", 1)[0].strip()


def test_beanie_core_requires_python_matches_the_root_floor():
    floor = _floor_spec()
    assert floor == ">=3.11"
    rust_project = tomllib.loads(
        (ROOT / "rust" / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    assert rust_project["requires-python"] == floor


def test_beanie_core_cargo_uses_abi3_for_the_python_floor():
    floor = _floor_spec().removeprefix(">=")
    major, minor = floor.split(".", 1)
    expected_feature = f"abi3-py{major}{minor}"
    cargo = tomllib.loads(
        (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8")
    )
    pyo3 = cargo["dependencies"]["pyo3"]
    features = pyo3["features"]
    assert expected_feature in features
    assert "abi3-py310" not in features


def test_beanie_core_docs_state_python_3_11_and_not_3_10():
    rust_readme = (ROOT / "rust" / "README.md").read_text(encoding="utf-8")
    assert "3.10" not in rust_readme
    assert "Python 3.11+" in rust_readme

    native_core_doc = (ROOT / "docs" / "odm" / "native-core.md").read_text(
        encoding="utf-8"
    )
    assert "3.10" not in native_core_doc
    assert "Python 3.11 to 3.15" in native_core_doc
