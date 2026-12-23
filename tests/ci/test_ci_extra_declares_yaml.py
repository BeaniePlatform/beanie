"""The `ci` extra declares PyYAML and its stubs because tests/ci import yaml.

This test is intentionally conditional: it asserts the declaration only while
a test of tests/ci really imports `yaml` (found by parsing the files, not by
searching their text), and fails when none does, so the extra is dropped with
the last import. PyYAML before 5.4 has a code-execution advisory
(CVE-2020-14343); 6.0.1 is the first release that also builds with Cython 3,
so it is the lower bound.
"""

import ast
import tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from tests.ci.dependency_bounds import lowest
from tests.support.process import REPOSITORY


def imports_yaml(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "yaml" for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and (node.module or "").split(".")[0] == "yaml":
                return True
    return False


def ci_requirements() -> dict[str, Requirement]:
    project = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))
    found = [
        Requirement(t)
        for t in project["project"]["optional-dependencies"]["ci"]
    ]
    return {canonicalize_name(r.name): r for r in found}


def test_the_ci_extra_declares_pyyaml_when_a_ci_test_imports_it():
    importers = [
        path.name
        for path in sorted((REPOSITORY / "tests" / "ci").glob("*.py"))
        if imports_yaml(path.read_text("utf-8"))
    ]
    assert importers, "no CI test imports yaml: drop this test and the extra"
    declared = ci_requirements().get("pyyaml")
    assert declared is not None, (
        f"{importers} import yaml; the ci extra has none"
    )
    bound = lowest(declared)
    assert bound is not None
    assert bound >= Version("6.0.1")


def test_the_ci_extra_declares_the_stubs_of_pyyaml():
    assert "types-pyyaml" in ci_requirements()
