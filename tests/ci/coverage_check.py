"""Per-package coverage check (BEANI-1845).

Rule of Roman: at least 95 percent per package, lines and branches together.
This tool reads the coverage json report (after `coverage combine` of the data
of every CI job, see the job coverage-check) and fails when a package is below
its floor. The floors live in
coverage_floors.json. They start at the numbers of the day the check was
added and only go up (`--update` never lowers a floor) until they reach 95.

Run:

    coverage combine <data files>
    coverage json -o coverage.json
    python -m tests.ci.coverage_check coverage.json
"""

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from beanie.exceptions import BeanieError
from tests.support.process import REPOSITORY

TARGET = 95.0
TOP_LEVEL = "beanie (root)"
GROUP = "platform"
DEFAULT_FLOORS = Path(__file__).with_name("coverage_floors.json")
DEFAULT_SOURCE = REPOSITORY / "beanie"
REPORT_HINT = (
    "create the report again: pytest --cov=beanie, coverage combine, "
    "coverage json -o coverage.json"
)


class CoverageCheckError(BeanieError):
    """The coverage report or the floors file cannot be used."""

    def __init__(self, message: str, hint: str) -> None:
        super().__init__(f"{message}. {hint}")
        self.hint = hint


@dataclass(frozen=True)
class PackageStats:
    statements: int
    covered: int
    branches: int
    covered_branches: int

    @property
    def percent(self) -> float:
        total = self.statements + self.branches
        if total == 0:
            return 100.0
        return 100.0 * (self.covered + self.covered_branches) / total


def package_of(path: str) -> str:
    """The package of a file of the coverage report: the first directory
    under `beanie/`. Modules directly in `beanie/` share one group."""
    parts = path.replace("\\", "/").split("/")
    folders = parts[:-1]
    # the folder of the package is the LAST `beanie` folder of the path: a
    # checkout or a worktree may have a folder with the same name above it
    if "beanie" not in folders:
        raise CoverageCheckError(
            f"{path!r} is not a file of the beanie package",
            hint="measure only the package: pytest --cov=beanie --cov-branch",
        )
    start = len(folders) - folders[::-1].index("beanie")
    rest = parts[start:]
    if rest[0] == GROUP:
        return rest[1] if len(rest) > 2 else TOP_LEVEL
    return rest[0] if len(rest) > 1 else TOP_LEVEL


def discover_packages(source: Path) -> set[str]:
    """Every package (folder with Python files) under `source`, and the
    root group when there are modules directly in it."""
    if not source.is_dir():
        raise CoverageCheckError(
            f"{source} is not a folder",
            hint="point --source at the beanie folder of the repository",
        )
    found: set[str] = set()
    for folder in source.iterdir():
        if not folder.is_dir():
            continue
        inner = (
            [f for f in folder.iterdir() if f.is_dir()]
            if folder.name == GROUP
            else [folder]
        )
        found |= {f.name for f in inner if any(f.rglob("*.py"))}
    if any(source.glob("*.py")):
        found.add(TOP_LEVEL)
    return found


def summarize(report: Any) -> dict[str, PackageStats]:
    files = report.get("files") if isinstance(report, Mapping) else None
    if not isinstance(files, Mapping) or not files:
        raise CoverageCheckError(
            "the coverage report has no files",
            hint=REPORT_HINT,
        )
    sums: dict[str, list[int]] = {}
    for path, data in files.items():
        summary = data.get("summary") if isinstance(data, Mapping) else None
        if not isinstance(summary, Mapping):
            raise CoverageCheckError(
                f"{path}: the report has no summary", hint=REPORT_HINT
            )
        try:
            numbers = [
                int(summary["num_statements"]),
                int(summary["covered_lines"]),
                int(summary["num_branches"]),
                int(summary["covered_branches"]),
            ]
        except KeyError as error:
            raise CoverageCheckError(
                f"{path}: the report has no number {error}",
                hint="measure with branches: pytest --cov=beanie "
                "--cov-branch (branch = true in pyproject.toml)",
            ) from error
        except (TypeError, ValueError) as error:
            raise CoverageCheckError(
                f"{path}: a number of the report is not a number ({error})",
                hint=REPORT_HINT,
            ) from error
        total = sums.setdefault(package_of(path), [0, 0, 0, 0])
        for index, number in enumerate(numbers):
            total[index] += number
    return {name: PackageStats(*total) for name, total in sums.items()}


def validate_floors(floors: Any) -> None:
    if not isinstance(floors, Mapping):
        raise CoverageCheckError(
            "the floors file is not a json object",
            hint="coverage_floors.json maps a package name to a number, "
            'for example {"auth": 95.0}',
        )
    for package, floor in floors.items():
        if isinstance(floor, bool) or not isinstance(floor, int | float):
            raise CoverageCheckError(
                f"floor of {package} is {floor!r}, not a number",
                hint=f"a floor is a number from 0 to {TARGET:g}",
            )
        if not 0.0 <= floor <= TARGET:
            raise CoverageCheckError(
                f"floor of {package} is {floor}, outside 0 to {TARGET:g}",
                hint=f"a floor is a number from 0 to {TARGET:g}",
            )


def unmeasured(
    stats: Mapping[str, PackageStats], discovered: set[str]
) -> list[str]:
    """Packages that exist on disk but have no data in the report."""
    return sorted(discovered - set(stats))


def find_failures(
    stats: Mapping[str, PackageStats], floors: Mapping[str, float]
) -> list[str]:
    failures: list[str] = []
    for package in sorted(stats):
        if package not in floors:
            failures.append(
                f"{package}: no floor in coverage_floors.json "
                f"(measured {stats[package].percent:.2f})"
            )
        elif stats[package].percent < floors[package]:
            failures.append(
                f"{package}: {stats[package].percent:.2f} percent, "
                f"floor {floors[package]:.2f}"
            )
    for package in sorted(set(floors) - set(stats)):
        failures.append(
            f"not measured: {package} (it has a floor, the report has no "
            "data: package removed, or its jobs sent no coverage data)"
        )
    return failures


def raise_floors(
    stats: Mapping[str, PackageStats], floors: Mapping[str, float]
) -> dict[str, float]:
    """Floors for the next run: today's number rounded DOWN to two digits,
    never below the old floor, never above the target."""
    result = dict(floors)
    for package, stat in stats.items():
        today = min(TARGET, math.floor(stat.percent * 100 + 1e-9) / 100)
        result[package] = max(result.get(package, 0.0), today)
    return dict(sorted(result.items()))


def _read_json(path: Path, hint: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CoverageCheckError(
            f"cannot read {path}: {error}", hint=hint
        ) from error


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the coverage of every package against its floor."
    )
    parser.add_argument("report", type=Path, help="coverage json report")
    parser.add_argument("--floors", type=Path, default=DEFAULT_FLOORS)
    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_SOURCE,
        help="the beanie folder: every package in it must be in the report",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="raise the floors to today's numbers (never lowers one)",
    )
    args = parser.parse_args(argv)

    stats = summarize(
        _read_json(
            args.report,
            hint="create it: pytest --cov=beanie, coverage combine, "
            "coverage json -o coverage.json",
        )
    )
    floors = _read_json(
        args.floors, hint="the floors file is tests/ci/coverage_floors.json"
    )
    validate_floors(floors)

    if args.update:
        args.floors.write_text(
            json.dumps(raise_floors(stats, floors), indent=2) + "\n",
            encoding="utf-8",
        )
        return 0

    for package in sorted(stats):
        print(f"{package}: {stats[package].percent:.2f}")
    failures = find_failures(stats, floors)
    for package in unmeasured(stats, discover_packages(args.source)):
        if package not in floors:
            failures.append(
                f"not measured: {package} (the folder exists, the report "
                "has no data for it)"
            )
    if failures:
        print("\nCoverage below the floor:")
        for line in failures:
            print(f"  {line}")
        return 1
    print("\nCoverage check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
