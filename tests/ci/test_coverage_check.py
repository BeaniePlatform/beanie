"""The per-package coverage check (BEANI-1845): tests/ci/coverage_check.py."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.ci import coverage_check as check


def entry(
    statements: int, covered: int, branches: int, covered_branches: int
) -> dict[str, Any]:
    return {
        "summary": {
            "num_statements": statements,
            "covered_lines": covered,
            "num_branches": branches,
            "covered_branches": covered_branches,
        }
    }


def report(files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {"files": files}


def test_package_of_uses_first_directory_under_beanie():
    assert check.package_of("beanie/_odm/state.py") == "_odm"
    assert check.package_of("beanie\\platform\\access\\roles.py") == "access"
    assert check.package_of("src/beanie/platform/mcp/router.py") == "mcp"


def test_package_of_groups_top_level_modules_together():
    assert check.package_of("beanie/fields.py") == check.TOP_LEVEL
    assert check.package_of("beanie/__init__.py") == check.TOP_LEVEL
    assert check.package_of("beanie/platform/__init__.py") == check.TOP_LEVEL


def test_package_of_refuses_a_path_outside_beanie():
    with pytest.raises(check.CoverageCheckError) as caught:
        check.package_of("tests/ci/test_x.py")
    assert "tests/ci/test_x.py" in str(caught.value)
    assert "pytest --cov=beanie" in caught.value.hint


def test_summarize_adds_lines_and_branches_per_package():
    stats = check.summarize(
        report(
            {
                "beanie/platform/access/a.py": entry(10, 9, 4, 2),
                "beanie/platform/access/b.py": entry(10, 10, 6, 6),
                "beanie/auth/c.py": entry(5, 5, 0, 0),
            }
        )
    )
    assert stats["access"].statements == 20
    assert stats["access"].covered == 19
    assert stats["access"].branches == 10
    assert stats["access"].covered_branches == 8
    # (19 + 8) of (20 + 10): lines and branches count together
    assert stats["access"].percent == pytest.approx(90.0)
    assert stats["auth"].percent == pytest.approx(100.0)


def test_a_package_with_nothing_to_measure_counts_as_100():
    stats = check.summarize(
        report({"beanie/platform/explore/x.py": entry(0, 0, 0, 0)})
    )
    assert stats["explore"].percent == pytest.approx(100.0)


def test_summarize_refuses_a_report_without_branch_data():
    broken = {
        "files": {"beanie/auth/c.py": {"summary": {"num_statements": 1}}}
    }
    with pytest.raises(check.CoverageCheckError) as caught:
        check.summarize(broken)
    assert "--cov-branch" in caught.value.hint


def test_summarize_refuses_an_empty_report():
    with pytest.raises(check.CoverageCheckError) as caught:
        check.summarize(report({}))
    assert "coverage combine" in caught.value.hint


def test_check_passes_when_every_package_meets_its_floor():
    stats = check.summarize(report({"beanie/auth/c.py": entry(10, 9, 0, 0)}))
    assert check.find_failures(stats, {"auth": 90.0}) == []


def test_check_lists_every_package_below_its_floor():
    stats = check.summarize(
        report(
            {
                "beanie/auth/c.py": entry(10, 8, 0, 0),
                "beanie/platform/mcp/m.py": entry(10, 5, 0, 0),
                "beanie/platform/explore/q.py": entry(10, 10, 0, 0),
            }
        )
    )
    failures = check.find_failures(
        stats, {"auth": 90.0, "mcp": 90.0, "explore": 95.0}
    )
    assert len(failures) == 2
    assert any(
        line.startswith("auth") and "80.00" in line for line in failures
    )
    assert any(line.startswith("mcp") and "50.00" in line for line in failures)


def test_check_fails_for_a_package_without_a_floor():
    stats = check.summarize(report({"beanie/newpkg/x.py": entry(1, 1, 0, 0)}))
    failures = check.find_failures(stats, {})
    assert len(failures) == 1
    assert "newpkg" in failures[0]
    assert "no floor" in failures[0]


def test_check_fails_for_a_floor_of_a_package_that_is_gone():
    stats = check.summarize(report({"beanie/auth/c.py": entry(1, 1, 0, 0)}))
    failures = check.find_failures(stats, {"auth": 90.0, "ghost": 90.0})
    assert len(failures) == 1
    assert "not measured: ghost" in failures[0]


def test_floors_may_not_be_above_the_target():
    for bad in (96.0, -1.0):
        with pytest.raises(check.CoverageCheckError) as caught:
            check.validate_floors({"auth": bad})
        assert "auth" in str(caught.value)
        assert "outside 0 to 95" in str(caught.value)
        assert "from 0 to 95" in caught.value.hint
    check.validate_floors({"auth": 95.0, "mcp": 0.0})


def test_raise_floors_only_goes_up_and_never_above_target():
    stats = check.summarize(
        report(
            {
                "beanie/auth/c.py": entry(100, 100, 0, 0),
                "beanie/platform/mcp/m.py": entry(100, 50, 0, 0),
                "beanie/platform/explore/q.py": entry(1000, 937, 0, 0),
            }
        )
    )
    floors = check.raise_floors(stats, {"auth": 90.0, "mcp": 70.0})
    assert floors["auth"] == pytest.approx(
        95.0
    )  # 100 measured, capped at the target
    assert floors["mcp"] == pytest.approx(
        70.0
    )  # 50 measured, the floor does not drop
    assert floors["explore"] == pytest.approx(
        93.7
    )  # new package: today's number, rounded down


def test_floors_round_down_so_the_same_run_always_passes():
    stats = check.summarize(report({"beanie/auth/c.py": entry(3, 2, 0, 0)}))
    floors = check.raise_floors(stats, {})
    assert floors["auth"] == pytest.approx(66.66)
    assert check.find_failures(stats, floors) == []


def make_source(
    tmp_path: Path, *packages: str, root_module: bool = False
) -> Path:
    """A fake `beanie/` directory: one folder per package name."""
    source = tmp_path / "beanie"
    source.mkdir()
    for name in packages:
        (source / name).mkdir()
        (source / name / "__init__.py").write_text("", encoding="utf-8")
    (source / "__pycache__").mkdir()
    if root_module:
        (source / "fields.py").write_text("", encoding="utf-8")
    return source


def write_report(tmp_path: Path, files: dict[str, dict[str, Any]]) -> Path:
    data = tmp_path / "coverage.json"
    data.write_text(json.dumps(report(files)), encoding="utf-8")
    return data


def test_the_root_group_is_called_beanie_root():
    assert check.TOP_LEVEL == "beanie (root)"


def test_discover_packages_lists_folders_and_the_root_group(tmp_path):
    source = make_source(tmp_path, "auth", "fastapi", root_module=True)
    assert check.discover_packages(source) == {
        "auth",
        "fastapi",
        check.TOP_LEVEL,
    }


def test_discover_packages_skips_cache_folders_and_empty_root(tmp_path):
    source = make_source(tmp_path, "auth")
    assert check.discover_packages(source) == {"auth"}


def test_discover_packages_refuses_a_missing_source(tmp_path):
    with pytest.raises(check.CoverageCheckError) as caught:
        check.discover_packages(tmp_path / "nope")
    assert "--source" in caught.value.hint


def test_unmeasured_lists_packages_that_have_no_data():
    stats = check.summarize(report({"beanie/auth/c.py": entry(1, 1, 0, 0)}))
    assert check.unmeasured(stats, {"auth", "graphql", "sync"}) == [
        "graphql",
        "sync",
    ]


def test_main_exit_codes_and_output(tmp_path, capsys):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(10, 8, 0, 0)})
    source = make_source(tmp_path, "auth")
    floors = tmp_path / "floors.json"
    args = [str(data), "--floors", str(floors), "--source", str(source)]
    floors.write_text(json.dumps({"auth": 80.0}), encoding="utf-8")
    assert check.main(args) == 0

    floors.write_text(json.dumps({"auth": 90.0}), encoding="utf-8")
    assert check.main(args) == 1
    assert "auth" in capsys.readouterr().out


def test_package_of_maps_folded_kernel_under_notebook():
    for path in (
        "beanie/notebook/_kernel/worker.py",
        r"beanie\notebook\_kernel\worker.py",
        "/repo/beanie/notebook/_kernel/supervisor.py",
        "/work/beanie/beanie/notebook/_kernel/values.py",
    ):
        assert check.package_of(path) == "notebook", path


def test_main_fails_and_names_a_package_without_data(tmp_path, capsys):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(10, 10, 0, 0)})
    source = make_source(tmp_path, "auth", "graphql")
    floors = tmp_path / "floors.json"
    floors.write_text(
        json.dumps({"auth": 90.0, "graphql": 90.0}), encoding="utf-8"
    )
    args = [str(data), "--floors", str(floors), "--source", str(source)]
    assert check.main(args) == 1
    assert "not measured: graphql" in capsys.readouterr().out


def test_main_builds_the_list_from_the_data_not_from_a_fixed_list(
    tmp_path, capsys
):
    data = write_report(
        tmp_path,
        {
            "beanie/odm/a.py": entry(10, 10, 0, 0),
            "beanie/sync/b.py": entry(10, 5, 0, 0),
        },
    )
    source = make_source(tmp_path, "odm", "sync")
    floors = tmp_path / "floors.json"
    floors.write_text(
        json.dumps({"odm": 90.0, "sync": 90.0}), encoding="utf-8"
    )
    args = [str(data), "--floors", str(floors), "--source", str(source)]
    assert check.main(args) == 1
    out = capsys.readouterr().out
    assert "odm: 100.00" in out
    assert "sync: 50.00" in out


def test_main_update_writes_raised_floors(tmp_path):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(10, 9, 0, 0)})
    source = make_source(tmp_path, "auth")
    floors = tmp_path / "floors.json"
    floors.write_text(json.dumps({"auth": 50.0}), encoding="utf-8")
    args = [
        str(data),
        "--floors",
        str(floors),
        "--source",
        str(source),
        "--update",
    ]
    assert check.main(args) == 0
    assert json.loads(floors.read_text(encoding="utf-8")) == {"auth": 90.0}


def test_main_refuses_a_missing_report(tmp_path):
    with pytest.raises(check.CoverageCheckError) as caught:
        check.main([str(tmp_path / "nope.json")])
    assert "pytest --cov=beanie" in caught.value.hint


@pytest.mark.parametrize(
    "broken",
    [[], None, "text", {"files": []}, {"files": "x"}, {"files": {"a": 1}}],
)
def test_summarize_refuses_a_report_of_the_wrong_shape(broken):
    with pytest.raises(check.CoverageCheckError) as caught:
        check.summarize(broken)
    assert "coverage json" in caught.value.hint


def test_summarize_refuses_a_number_that_is_not_a_number():
    broken = {
        "files": {
            "beanie/auth/c.py": {
                "summary": {
                    "num_statements": "x",
                    "covered_lines": 1,
                    "num_branches": 0,
                    "covered_branches": 0,
                }
            }
        }
    }
    with pytest.raises(check.CoverageCheckError) as caught:
        check.summarize(broken)
    assert "beanie/auth/c.py" in str(caught.value)
    assert "coverage json" in caught.value.hint


@pytest.mark.parametrize("broken", [[], None, "text", 5])
def test_floors_must_be_an_object(broken):
    with pytest.raises(check.CoverageCheckError) as caught:
        check.validate_floors(broken)
    assert "coverage_floors.json" in caught.value.hint


@pytest.mark.parametrize("floor", ["90", None, [1], True])
def test_a_floor_must_be_a_number(floor):
    with pytest.raises(check.CoverageCheckError) as caught:
        check.validate_floors({"auth": floor})
    assert "auth" in str(caught.value)
    assert "number" in caught.value.hint


def test_main_fails_for_a_new_folder_without_data_and_without_a_floor(
    tmp_path, capsys
):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(10, 10, 0, 0)})
    source = make_source(tmp_path, "auth", "newpkg")
    floors = tmp_path / "floors.json"
    floors.write_text(json.dumps({"auth": 90.0}), encoding="utf-8")
    args = [str(data), "--floors", str(floors), "--source", str(source)]
    assert check.main(args) == 1
    assert "not measured: newpkg" in capsys.readouterr().out


def test_main_refuses_a_report_that_is_not_json(tmp_path):
    data = tmp_path / "coverage.json"
    data.write_text("{", encoding="utf-8")
    with pytest.raises(check.CoverageCheckError) as caught:
        check.main([str(data)])
    assert str(data) in str(caught.value)
    assert "coverage json -o coverage.json" in caught.value.hint


def test_main_refuses_floors_that_are_not_json(tmp_path):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(1, 1, 0, 0)})
    floors = tmp_path / "floors.json"
    floors.write_text("{", encoding="utf-8")
    with pytest.raises(check.CoverageCheckError) as caught:
        check.main([str(data), "--floors", str(floors)])
    assert str(floors) in str(caught.value)
    assert "tests/ci/coverage_floors.json" in caught.value.hint


def test_main_refuses_a_missing_floors_file(tmp_path):
    data = write_report(tmp_path, {"beanie/auth/c.py": entry(1, 1, 0, 0)})
    with pytest.raises(check.CoverageCheckError) as caught:
        check.main([str(data), "--floors", str(tmp_path / "nope.json")])
    assert "nope.json" in str(caught.value)
    assert "tests/ci/coverage_floors.json" in caught.value.hint


def test_package_of_works_with_an_absolute_path_that_has_beanie_in_it():
    # a checkout folder called beanie, the package folder inside it
    assert (
        check.package_of(
            "/home/runner/work/beanie/beanie/beanie/platform/mcp/a.py"
        )
        == "mcp"
    )
    assert (
        check.package_of(r"c:\Projects\beanie\.worktrees\x\beanie\_odm\a.py")
        == "_odm"
    )
    assert (
        check.package_of("/home/runner/work/beanie/beanie/beanie/fields.py")
        == check.TOP_LEVEL
    )
