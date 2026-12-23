"""One HTTP client in the project: httpx2 (BEANI-1931, decision 112 A of
Roman: pydantic keeps httpx2, so we trust it).

No file of `beanie/` or `tests/` imports the original `httpx`, and the extras
of the package do not ask for it. A third-party package may need it as its own
dependency; that is not ours to remove."""

import ast
import re
import tomllib
from pathlib import Path

from tests.support.process import REPOSITORY

ROOT = REPOSITORY


def _imports_httpx(tree: ast.AST) -> list[int]:
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "httpx" for a in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "httpx":
                lines.append(node.lineno)
    return lines


def test_no_file_imports_the_original_httpx():
    bad = []
    for base in ("beanie", "tests"):
        for path in sorted((ROOT / base).rglob("*.py")):
            if path == Path(__file__):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            bad += [
                f"{path.relative_to(ROOT).as_posix()}:{line}"
                for line in _imports_httpx(tree)
            ]
    assert not bad, f"{len(bad)} imports of httpx, use httpx2: {bad[:10]}"


def _name(requirement: str) -> str:
    found = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    assert found, requirement
    return re.sub(r"[-_.]+", "-", found.group(1)).lower()


def test_no_extra_asks_for_the_original_httpx():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    project = pyproject["project"]
    groups = {"required": project.get("dependencies", [])}
    groups.update(project.get("optional-dependencies", {}))
    for group, texts in pyproject.get("dependency-groups", {}).items():
        groups[f"group {group}"] = [t for t in texts if isinstance(t, str)]
    bad = [
        f"{group}: {text}"
        for group, texts in groups.items()
        for text in texts
        if _name(text) == "httpx"
    ]
    assert not bad, bad


def test_the_name_of_a_requirement_is_read_with_any_marker_or_pin():
    for text in (
        "httpx",
        "httpx<2",
        "HTTPX!=0.1",
        "httpx[http2]>=0.2",
        "httpx ; python_version >= '3.11'",
        "httpx @ https://example.com/h.whl",
        "httpx (>=0.2)",
    ):
        assert _name(text) == "httpx", text
    assert _name("httpx2>=2.13") == "httpx2"
