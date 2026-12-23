"""Two modes of the garbage check, one option (BEANI-2001, decision 671 of
Roman): `--gc-mode=module` (the default, for a run on a developer machine)
collects once per test module and is fast; `--gc-mode=test` (CI) collects
after every test, so a client left open is reported on the test that made it.
The mode is an option on the command line, not an environment variable."""

import yaml

from tests.ci import workflow_coverage as rules
from tests.ci.gc_run import LEAKING_MODULE, run_session
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
WORKFLOW = ROOT / ".github" / "workflows" / "github-actions-tests.yml"
LEAKER = "ERROR test_leak.py::test_leaks_a_client_in_a_cycle"
LAST = "ERROR test_leak.py::test_clean_last"


def test_in_test_mode_the_leak_is_reported_on_the_test_that_made_it(tmp_path):
    output, code, seen = run_session(
        tmp_path / "run", {"test_leak.py": LEAKING_MODULE}, "--gc-mode=test"
    )
    assert code != 0
    assert LEAKER in output, output
    assert LAST not in output
    assert seen["full"] >= 4  # a full pass after each of the 4 tests


def test_in_module_mode_the_leak_is_reported_on_the_last_test(tmp_path):
    output, code, seen = run_session(
        tmp_path / "run", {"test_leak.py": LEAKING_MODULE}, "--gc-mode=module"
    )
    assert code != 0
    assert LAST in output, output
    assert LEAKER not in output
    assert seen["full"] <= 8


def test_without_the_option_the_mode_is_module(tmp_path):
    output, code, _ = run_session(
        tmp_path / "run", {"test_leak.py": LEAKING_MODULE}
    )
    assert code != 0
    assert LAST in output, output
    assert LEAKER not in output


def test_a_value_that_is_not_a_mode_is_refused(tmp_path):
    output, code, _ = run_session(
        tmp_path / "run", {"test_leak.py": LEAKING_MODULE}, "--gc-mode=never"
    )
    assert code == 4
    assert "invalid choice" in output
    assert "module" in output
    assert "test" in output


def test_every_run_of_pytest_in_the_workflow_uses_the_test_mode():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    runs = [words for job in jobs.values() for words in rules.pytest_runs(job)]
    assert runs
    assert [" ".join(r) for r in runs if "--gc-mode=test" not in r] == []


def test_the_contributor_page_names_both_modes():
    page = (ROOT / "docs" / "project" / "development.md").read_text(
        encoding="utf-8"
    )
    assert "--gc-mode=module" in page
    assert "--gc-mode=test" in page
