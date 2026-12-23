"""Median of several runs of scripts/bench_sync.py (or of
scripts/bench_sync_bunnet.py) for #398.

One run of these benchmarks moves by 20 to 30 percent on a laptop-class
machine, so the tables quote the median of several runs:

    python scripts/bench_sync_merge.py out.json run1.json run2.json ...

Every number in the JSON files is replaced by its median over the runs; the
structure of the files must be the same.
"""

import json
import statistics
import sys
from pathlib import Path
from typing import Any


def median_of(values: list[Any]) -> Any:
    first = values[0]
    if isinstance(first, dict):
        return {
            key: median_of([value[key] for value in values]) for key in first
        }
    if isinstance(first, bool) or not isinstance(first, int | float):
        return first
    return statistics.median(values)


def main() -> None:
    target, sources = sys.argv[1], sys.argv[2:]
    runs = [json.loads(Path(source).read_text()) for source in sources]
    merged = median_of(runs)
    merged["runs"] = len(runs)
    Path(target).write_text(json.dumps(merged, indent=1))
    print(f"{target}: median of {len(runs)} runs")


if __name__ == "__main__":
    main()
