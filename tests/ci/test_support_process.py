"""tests/support/process.py: code that reads the folder or the environment
runs in a real child process with its own folder and exactly the given env."""

import json
import subprocess
from pathlib import Path

import pytest

from tests.support.process import (
    IMPORT_BLOCKER,
    REPOSITORY,
    environment_without_coverage,
    run_pytest,
    run_python,
    run_python_json,
)

pytestmark = pytest.mark.unit


def test_the_child_runs_in_the_given_folder(tmp_path):
    done = run_python("import os; print(os.getcwd())", cwd=tmp_path)
    assert done.returncode == 0
    assert done.stdout.strip() == str(tmp_path.resolve())


def test_the_child_gets_exactly_the_given_environment():
    done = run_python(
        "import os; print(sorted(k for k in os.environ if k.startswith('ONLY')))",
        env={"ONLY_ONE": "1"},
    )
    assert done.stdout.strip() == "['ONLY_ONE']"


def test_a_failing_child_keeps_its_error_text():
    done = run_python("raise SystemExit(3)")
    assert done.returncode == 3


def test_a_child_that_runs_too_long_raises_the_timeout():
    with pytest.raises(subprocess.TimeoutExpired):
        run_python("import time; time.sleep(30)", timeout=0.5)


def test_json_comes_back_as_a_value():
    assert run_python_json(
        "import json; print(json.dumps({'a': [1, 2]}))"
    ) == {"a": [1, 2]}


def test_a_child_that_fails_raises_with_its_stderr():
    with pytest.raises(AssertionError, match="boom"):
        run_python_json("raise RuntimeError('boom')")


def test_a_plain_child_imports_this_checkout_of_beanie():
    where = run_python_json(
        "import beanie, json; print(json.dumps(beanie.__file__))",
        cwd=REPOSITORY,
        isolated=False,
    )
    assert str(where).startswith(str(REPOSITORY))


def test_the_arguments_come_to_the_child_as_argv(tmp_path):
    done = run_python(
        "import sys; print(sys.argv[1:])", args=["one", "two words"]
    )
    assert done.stdout.strip() == "['one', 'two words']"


def test_a_pytest_child_runs_in_the_given_folder(tmp_path):
    (tmp_path / "test_here.py").write_text(
        "from pathlib import Path\n\n"
        f"def test_folder():\n    assert Path.cwd().name == {tmp_path.name!r}\n"
    )
    done = run_pytest(
        "-q",
        "-p",
        "no:cacheprovider",
        "--rootdir",
        str(tmp_path),
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPOSITORY)},
    )
    assert done.returncode == 0, done.stdout


def test_the_environment_without_coverage_drops_only_the_coverage_variables(
    monkeypatch,
):
    monkeypatch.setenv("COV_CORE_SOURCE", "beanie")
    monkeypatch.setenv("COVERAGE_PROCESS_CONFIG", "x")
    monkeypatch.setenv("BEANIE_KEEP_THIS", "1")
    env = environment_without_coverage()
    assert "COV_CORE_SOURCE" not in env
    assert "COVERAGE_PROCESS_CONFIG" not in env
    assert env["BEANIE_KEEP_THIS"] == "1"


def _write_sample_packages(root: Path) -> None:
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("VALUE = 'pkg'\n")
    (root / "pkg" / "other.py").write_text("VALUE = 'other'\n")
    (root / "pkg" / "sub").mkdir()
    (root / "pkg" / "sub" / "__init__.py").write_text("VALUE = 'sub'\n")
    (root / "pkg" / "sub" / "child.py").write_text("VALUE = 'child'\n")
    (root / "pkg" / "sub_other.py").write_text("VALUE = 'sub_other'\n")
    (root / "pkg_other.py").write_text("VALUE = 'pkg_other'\n")


def _probe_imports(
    root: Path,
    blocked_code: str,
    targets: list[str],
    *,
    preimport: tuple[str, ...] = (),
) -> dict[str, dict[str, str]]:
    preimport_code = "".join(f"__import__({name!r})\n" for name in preimport)
    code = (
        f"{preimport_code}"
        "import importlib.abc, sys\n"
        f"{blocked_code}\n" + IMPORT_BLOCKER + "\nimport importlib, json\n"
        "results = {}\n"
        f"for target in {targets!r}:\n"
        "    try:\n"
        "        mod = importlib.import_module(target)\n"
        "    except BaseException as error:\n"
        "        results[target] = {\n"
        "            'status': 'error',\n"
        "            'kind': type(error).__name__,\n"
        "            'name': getattr(error, 'name', '') or '',\n"
        "            'text': str(error),\n"
        "        }\n"
        "    else:\n"
        "        results[target] = {'status': 'ok', 'value': mod.VALUE}\n"
        "print(json.dumps(results))\n"
    )
    done = run_python(code, cwd=root, isolated=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _assert_module_not_found(
    entry: dict[str, str], expected_name: str
) -> None:
    assert entry["status"] == "error"
    assert entry["kind"] == "ModuleNotFoundError"
    assert entry["name"] == expected_name
    assert expected_name in entry["text"]


def test_import_blocker_blocks_dotted_prefix_and_children_only(
    tmp_path: Path,
) -> None:
    _write_sample_packages(tmp_path)

    dotted = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg.sub'}",
        ["pkg", "pkg.other", "pkg.sub_other", "pkg.sub", "pkg.sub.child"],
    )
    assert dotted["pkg"] == {"status": "ok", "value": "pkg"}
    assert dotted["pkg.other"] == {"status": "ok", "value": "other"}
    assert dotted["pkg.sub_other"] == {"status": "ok", "value": "sub_other"}
    _assert_module_not_found(dotted["pkg.sub"], "pkg.sub")
    # With pkg.sub uncached, importing pkg.sub.child fails on parent pkg.sub first.
    _assert_module_not_found(dotted["pkg.sub.child"], "pkg.sub")

    dotted_child = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg.sub'}",
        ["pkg.sub.child", "pkg.sub_other"],
        preimport=("pkg.sub",),
    )
    _assert_module_not_found(dotted_child["pkg.sub.child"], "pkg.sub.child")
    assert dotted_child["pkg.sub_other"] == {
        "status": "ok",
        "value": "sub_other",
    }

    multi = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg.sub', 'pkg.other'}",
        ["pkg", "pkg.sub_other", "pkg.sub", "pkg.other"],
    )
    assert multi["pkg"] == {"status": "ok", "value": "pkg"}
    assert multi["pkg.sub_other"] == {"status": "ok", "value": "sub_other"}
    _assert_module_not_found(multi["pkg.sub"], "pkg.sub")
    _assert_module_not_found(multi["pkg.other"], "pkg.other")

    multi_child = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg.sub', 'pkg.other'}",
        ["pkg.sub.child"],
        preimport=("pkg.sub",),
    )
    _assert_module_not_found(multi_child["pkg.sub.child"], "pkg.sub.child")

    root = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg'}",
        ["pkg_other", "pkg", "pkg.sub", "pkg.sub.child"],
    )
    assert root["pkg_other"] == {"status": "ok", "value": "pkg_other"}
    _assert_module_not_found(root["pkg"], "pkg")
    _assert_module_not_found(root["pkg.sub"], "pkg")
    _assert_module_not_found(root["pkg.sub.child"], "pkg")

    root_sub = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg'}",
        ["pkg.sub", "pkg_other"],
        preimport=("pkg",),
    )
    _assert_module_not_found(root_sub["pkg.sub"], "pkg.sub")
    assert root_sub["pkg_other"] == {"status": "ok", "value": "pkg_other"}

    root_child = _probe_imports(
        tmp_path,
        "BLOCKED = {'pkg'}",
        ["pkg.sub.child"],
        preimport=("pkg.sub",),
    )
    _assert_module_not_found(root_child["pkg.sub.child"], "pkg.sub.child")

    empty = _probe_imports(
        tmp_path,
        "BLOCKED = set()",
        [
            "pkg_other",
            "pkg",
            "pkg.other",
            "pkg.sub_other",
            "pkg.sub",
            "pkg.sub.child",
        ],
    )
    assert empty["pkg_other"] == {"status": "ok", "value": "pkg_other"}
    assert empty["pkg"] == {"status": "ok", "value": "pkg"}
    assert empty["pkg.other"] == {"status": "ok", "value": "other"}
    assert empty["pkg.sub_other"] == {"status": "ok", "value": "sub_other"}
    assert empty["pkg.sub"] == {"status": "ok", "value": "sub"}
    assert empty["pkg.sub.child"] == {"status": "ok", "value": "child"}


def test_import_blocker_supports_custom_error_per_prefix(
    tmp_path: Path,
) -> None:
    _write_sample_packages(tmp_path)

    results = _probe_imports(
        tmp_path,
        'BLOCKED = {"pkg.sub": ImportError("broken pkg.sub"), '
        '"pkg.other": ImportError("broken pkg.other")}',
        ["pkg", "pkg.sub_other", "pkg.sub", "pkg.other"],
    )
    assert results["pkg"] == {"status": "ok", "value": "pkg"}
    assert results["pkg.sub_other"] == {"status": "ok", "value": "sub_other"}
    assert results["pkg.sub"]["status"] == "error"
    assert results["pkg.sub"]["kind"] == "ImportError"
    assert "broken pkg.sub" in results["pkg.sub"]["text"]
    assert results["pkg.other"]["status"] == "error"
    assert results["pkg.other"]["kind"] == "ImportError"
    assert "broken pkg.other" in results["pkg.other"]["text"]

    child_results = _probe_imports(
        tmp_path,
        'BLOCKED = {"pkg.sub": ImportError("broken pkg.sub"), '
        '"pkg.other": ImportError("broken pkg.other")}',
        ["pkg.sub.child", "pkg.sub_other"],
        preimport=("pkg.sub",),
    )
    assert child_results["pkg.sub.child"]["status"] == "error"
    assert child_results["pkg.sub.child"]["kind"] == "ImportError"
    assert "broken pkg.sub" in child_results["pkg.sub.child"]["text"]
    assert child_results["pkg.sub_other"] == {
        "status": "ok",
        "value": "sub_other",
    }

    empty = _probe_imports(
        tmp_path,
        "BLOCKED = {}",
        ["pkg", "pkg.sub_other", "pkg.sub", "pkg.sub.child"],
    )
    assert empty["pkg"] == {"status": "ok", "value": "pkg"}
    assert empty["pkg.sub_other"] == {"status": "ok", "value": "sub_other"}
    assert empty["pkg.sub"] == {"status": "ok", "value": "sub"}
    assert empty["pkg.sub.child"] == {"status": "ok", "value": "child"}


def test_import_blocker_is_defined_only_in_support_process() -> None:
    owner = Path("tests/support/process.py")
    self_file = Path("tests/ci/test_support_process.py")
    offenders: list[str] = []
    for path in sorted((REPOSITORY / "tests").rglob("*.py")):
        rel = path.relative_to(REPOSITORY)
        if rel in (owner, self_file):
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if "def find_spec(" in line or "sys.meta_path" in line:
                offenders.append(f"{rel.as_posix()}:{lineno}")
    assert offenders == []
