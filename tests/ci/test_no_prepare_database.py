"""BEANI-1908, decision 554 A: `prepare_database` is `add_database`; the old
name is nowhere (the function is not in 2.2.0, so there is no alias). The scan
reads the Python code with `ast` (names, attributes, imports, strings) and the
docs and tables as text."""

import ast
import pathlib
import subprocess

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
OLD = "prepare_database"


def files(*suffixes: str, root: pathlib.Path = ROOT):
    """The tracked files of the repository with these suffixes (an untracked
    folder, for example the worktree of an agent, is not scanned)."""
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        check=True,
        capture_output=True,
    ).stdout.decode("utf8")
    for name in listing.split("\0"):
        path = root / name
        if name and path.suffix in suffixes and path.is_file():
            yield path


def python_uses(source: str) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(source)):
        names = []
        if isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(
            node, (ast.alias, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            names = [node.name]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        if any(OLD in name for name in names):
            lines.append(getattr(node, "lineno", 0))
    return lines


def test_the_scan_finds_each_kind_of_use():
    source = (
        "from x import prepare_database\n"
        "prepare_database(1)\n"
        "y.prepare_database(2)\n"
        "z = 'use prepare_database'\n"
        "def prepare_database(): ...\n"
    )
    assert sorted(python_uses(source)) == [1, 2, 3, 4, 5]


def test_the_old_name_is_not_in_the_python_code():
    found = []
    for path in files(".py"):
        if path == pathlib.Path(__file__):
            continue
        try:
            source = path.read_text(encoding="utf8")
        except UnicodeDecodeError:
            continue
        if OLD not in source:
            continue
        found.extend(
            f"{path.relative_to(ROOT)}:{n}" for n in python_uses(source)
        )
    assert found == []


def test_the_old_name_is_not_in_the_docs_and_the_tables():
    found = [
        str(path.relative_to(ROOT))
        for path in files(".md", ".json", ".yml", ".yaml", ".toml")
        if OLD in path.read_text(encoding="utf8", errors="replace")
    ]
    assert found == []


def test_files_are_the_tracked_files_only(tmp_path):
    """An untracked folder (a worktree of an agent, a scratch copy) is not
    part of the repository and is not scanned."""

    def git(*args):
        subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "kept.py").write_text("x = 1\n")
    (tmp_path / "loose").mkdir()
    (tmp_path / "loose" / "other.py").write_text("y = 2\n")
    git("add", "kept.py")
    found = [path.name for path in files(".py", root=tmp_path)]
    assert found == ["kept.py"]
