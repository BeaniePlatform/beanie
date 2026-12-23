"""Benchmark gate: one fixed set of numbers per phase, compared with the
numbers before it (#208).

A phase of the Rust plan is judged on bulk and heavy document numbers. This
script measures a fixed set, writes them as JSON, and compares two such
files. It exits with 1 when a metric got slower than the threshold, with 2 when
the two files cannot be compared: a file that is missing, not JSON, of another
format, without the native key or with native false, or a metric that is in
only one of the two files.

    # before the change (on the old commit), then after it (on the new one)
    python scripts/bench_gate.py run --out before.json
    python scripts/bench_gate.py run --out after.json
    python scripts/bench_gate.py compare before.json after.json

    # or in one step: measure now and compare with a saved baseline
    python scripts/bench_gate.py run --baseline before.json

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017), in a
database with a new name on every run (bench_gate_<hex>), dropped at the
end; no other database is touched. BEANIE_BENCH_DOCS sets N
(default 2000). Numbers depend on the machine, so a baseline is only
compared with a run on the same machine. Files from before the Python twins
were removed carry native false and are refused (exit 2).

The threshold is a fraction: 0.2 means 20 percent slower fails (default).
Noise on a quiet machine (two runs one after the other, 1000 documents) is
about 5 percent for the metrics without the network, 2 percent for the end
to end ones and up to 15 percent for read_heavy, so 0.2 does not cry wolf;
lower it only for a phase that claims a gain.

Metrics (microseconds per document unless the unit says otherwise):
  read_bulk          find_all().to_list() of plain documents
  read_tracked       the same with use_state_management
  read_heavy         one document with 2000 rows of Decimal and datetime (ms)
  encode             Encoder.dump of a document, no database
  validate           parse_obj of an already decoded dict, no database
  insert_many        insert_many of N documents
  save_changes       one changed field on a tracked document, one by one
"""

import argparse
import asyncio
import datetime
import decimal
import gc
import json
import os
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bench_database import unique_database_name

FORMAT = 1
DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
DOCS = int(os.environ.get("BEANIE_BENCH_DOCS", "2000"))
ROUNDS = 7
DEFAULT_THRESHOLD = 0.2

Metrics = dict[str, tuple[float, str]]


# The results file and the comparison (no database needed).


def make_results(native: bool, docs: int, metrics: Metrics) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "python": sys.version.split()[0],
        "native": native,
        "docs": docs,
        "metrics": {
            name: {"value": value, "unit": unit}
            for name, (value, unit) in metrics.items()
        },
    }


def save_results(path: Path, results: dict[str, Any]) -> None:
    path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


class GateError(Exception):
    """Two results files cannot be compared (exit code 2)."""

    def __init__(self, message: str, *, hint: str) -> None:
        self.hint = hint
        super().__init__(f"{message}. Hint: {hint}")


MEASURE_HINT = (
    "measure both with `python scripts/bench_gate.py run --out <file>` on "
    "the current script (the Python twin runs are gone)"
)


def load_results(path: Path) -> dict[str, Any]:
    try:
        results = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise GateError(
            f"{path}: cannot read the results file ({error})",
            hint=MEASURE_HINT,
        ) from error
    if not isinstance(results, dict) or results.get("format") != FORMAT:
        found = results.get("format") if isinstance(results, dict) else None
        raise GateError(
            f"{path}: results format {found!r}, "
            f"this script reads format {FORMAT}",
            hint=MEASURE_HINT,
        )
    if "native" not in results or "metrics" not in results:
        raise GateError(
            f"{path}: the file has no native key or no metrics",
            hint=MEASURE_HINT,
        )
    metrics = results["metrics"]
    if not isinstance(metrics, dict):
        raise GateError(
            f"{path}: metrics must be an object of metrics, not "
            f"{type(metrics).__name__}",
            hint=MEASURE_HINT,
        )
    for name, entry in metrics.items():
        value = entry.get("value") if isinstance(entry, dict) else None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise GateError(
                f"{path}: the metric {name!r} has no numeric value",
                hint=MEASURE_HINT,
            )
    if results["native"] is not True:
        raise GateError(
            f"{path}: the run has native {results['native']!r}; only native "
            "runs are compared",
            hint=MEASURE_HINT,
        )
    return results


@dataclass(frozen=True)
class Row:
    name: str
    unit: str
    old: float
    new: float
    threshold: float

    @property
    def ratio(self) -> float | None:
        if self.old == 0:
            return None
        return self.new / self.old

    @property
    def regressed(self) -> bool:
        ratio = self.ratio
        return ratio is not None and ratio > 1 + self.threshold


def compare(
    old: dict[str, Any], new: dict[str, Any], threshold: float
) -> list[Row]:
    if old["native"] != new["native"]:
        raise GateError(
            "the runs are in different modes (native "
            f"{old['native']} against {new['native']}), not comparable",
            hint=MEASURE_HINT,
        )
    only_one = sorted(old["metrics"].keys() ^ new["metrics"].keys())
    if only_one:
        raise GateError(
            "a metric is in one file only: " + ", ".join(only_one),
            hint="measure both files with the same version of the script",
        )
    rows = []
    for name in sorted(old["metrics"]):
        before = old["metrics"][name]
        after = new["metrics"][name]
        rows.append(
            Row(
                name,
                before.get("unit", ""),
                before["value"],
                after["value"],
                threshold,
            )
        )
    return rows


def render(rows: list[Row], threshold: float) -> str:
    lines = [
        f"{'metric':<16}{'before':>12}{'after':>12}{'change':>10}  verdict",
    ]
    for row in rows:
        before = f"{row.old:.2f}"
        after = f"{row.new:.2f}"
        ratio = row.ratio
        change = "-" if ratio is None else f"{(ratio - 1) * 100:+.1f}%"
        if row.regressed:
            verdict = f"REGRESSION (limit +{threshold * 100:.0f}%)"
        elif ratio is None:
            verdict = "not compared"
        else:
            verdict = "ok"
        lines.append(
            f"{row.name:<16}{before:>12}{after:>12}{change:>10}  {verdict}"
            f"  [{row.unit}]"
        )
    return "\n".join(lines)


# The measuring side.


def best_of(call: Callable[[], object], gc_off: bool = True) -> float:
    """Minimum of ROUNDS runs, seconds. The minimum is the least noisy
    estimate of what the code costs when nothing else disturbs it."""
    samples = []
    for _ in range(ROUNDS):
        gc.collect()
        if gc_off:
            gc.disable()
        try:
            start = time.perf_counter()
            call()
            samples.append(time.perf_counter() - start)
        finally:
            gc.enable()
    return min(samples)


async def best_of_async(
    run: Callable[[], Awaitable[object]],
    setup: Callable[[], Awaitable[object]] | None = None,
) -> float:
    """Median of ROUNDS runs, seconds, for end to end numbers (the network
    makes the minimum too optimistic). setup is not timed."""
    samples = []
    for _ in range(ROUNDS):
        if setup is not None:
            await setup()
        gc.collect()
        start = time.perf_counter()
        await run()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


async def measure() -> dict[str, Any]:
    from bson.codec_options import CodecOptions
    from bson.raw_bson import RawBSONDocument
    from pydantic import BaseModel
    from pymongo import AsyncMongoClient

    from beanie import Document, init_beanie
    from beanie._odm.utils.encoder import Encoder
    from beanie._odm.utils.parsing import parse_obj
    from beanie.fields import DecimalAnnotation

    sys.path.insert(0, str(Path(__file__).parent))
    import profile_read_stack as stack

    class Item(BaseModel):
        i: int
        name: str
        price: DecimalAnnotation
        tags: list[str]
        when: datetime.datetime

    class Heavy(Document):
        rows: list[Item]

        class Settings:
            name = "bench_gate_heavy"

    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("bench_gate")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[stack.Owner, stack.Product, stack.Tracked, Heavy],
        )
        products = stack.make_products(DOCS)
        per_doc = 1e6 / DOCS
        metrics: Metrics = {}

        metrics["encode"] = (
            best_of(lambda: [Encoder.dump(p) for p in products]) * per_doc,
            "us/doc",
        )

        async def clear_products() -> None:
            await stack.Product.get_pymongo_collection().delete_many({})

        async def insert_all() -> None:
            await stack.Product.insert_many(stack.make_products(DOCS))

        metrics["insert_many"] = (
            await best_of_async(insert_all, clear_products) * per_doc,
            "us/doc",
        )

        # the collection holds DOCS documents from the last insert_many
        metrics["read_bulk"] = (
            await best_of_async(lambda: stack.Product.find_all().to_list())
            * per_doc,
            "us/doc",
        )

        collection = stack.Product.get_pymongo_collection()
        raw = collection.with_options(
            codec_options=CodecOptions(document_class=RawBSONDocument)
        )
        import bson

        decoded = [bson.decode(d.raw) for d in await raw.find({}).to_list()]
        metrics["validate"] = (
            best_of(lambda: [parse_obj(stack.Product, d) for d in decoded])
            * per_doc,
            "us/doc",
        )

        tracked = stack.make_products(DOCS)
        await stack.Tracked.insert_many(
            [
                stack.Tracked(**p.model_dump(exclude={"id", "revision_id"}))
                for p in tracked
            ]
        )
        metrics["read_tracked"] = (
            await best_of_async(lambda: stack.Tracked.find_all().to_list())
            * per_doc,
            "us/doc",
        )

        loaded = await stack.Tracked.find_all().to_list()
        count = min(DOCS, 500)

        async def save_all() -> None:
            for document in loaded[:count]:
                document.quantity += 1
                await document.save_changes()

        metrics["save_changes"] = (
            await best_of_async(save_all) * 1e6 / count,
            "us/doc",
        )

        rows = [
            Item(
                i=i,
                name=f"row {i}",
                price=decimal.Decimal(f"{i}.25"),
                tags=["a", "b"],
                when=datetime.datetime(2026, 1, 1),
            )
            for i in range(2000)
        ]
        await Heavy(rows=rows).insert()
        metrics["read_heavy"] = (
            await best_of_async(lambda: Heavy.find_all().to_list()) * 1e3,
            "ms",
        )
    finally:
        await client.drop_database(database_name)
        await client.close()

    return make_results(native=True, docs=DOCS, metrics=metrics)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="measure now")
    run.add_argument("--out", type=Path, help="write the results here")
    run.add_argument("--baseline", type=Path, help="compare with this file")
    run.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)

    diff = commands.add_parser("compare", help="compare two result files")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    diff.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)

    args = parser.parse_args()
    try:
        if args.command == "run":
            old = load_results(args.baseline) if args.baseline else None
            results = asyncio.run(measure())
            if args.out:
                save_results(args.out, results)
            if old is None:
                for name, entry in results["metrics"].items():
                    print(
                        f"{name:<16}{entry['value']:>12.2f}  [{entry['unit']}]"
                    )
                return 0
            new = results
        else:
            old, new = load_results(args.before), load_results(args.after)
        rows = compare(old, new, args.threshold)
    except GateError as error:
        print(f"cannot compare: {error}", file=sys.stderr)
        return 2
    print(render(rows, args.threshold))
    return 1 if any(row.regressed for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
