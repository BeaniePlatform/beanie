"""The comparison side of the benchmark gate (#208): results format and the
regression rule. The measuring side needs a MongoDB and is run on demand.

S8-002 (BT-298) changed the contract, so three older tests were replaced:
"a file of another format is refused" (it expected a `ValueError` from
`load_results`; the CLI test below pins the exit code 2 that users see),
"a metric missing on one side is listed, not judged" (a metric in one file
only is now not comparable) and "native and pure runs are not compared"
(a `native` false file is refused whole, with or without a partner). The unit
tests of `compare` and `load_results` for the new contract follow them.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pymongo
import pytest

from tests.support.database import server_dsn
from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

SCRIPT = REPOSITORY / "scripts" / "bench_gate.py"
DATABASE_SCRIPT = REPOSITORY / "scripts" / "bench_database.py"


@pytest.fixture(scope="module")
def gate():
    with (
        loaded_script("bench_database", DATABASE_SCRIPT),
        loaded_script("bench_gate", SCRIPT) as module,
    ):
        yield module


def _results(gate, native=True, **metrics):
    return gate.make_results(
        native=native,
        docs=1000,
        metrics={name: (value, "us/doc") for name, value in metrics.items()},
    )


def test_a_result_has_the_fixed_format(gate):
    result = _results(gate, read=20.0)
    assert result["format"] == 1
    assert result["native"] is True
    assert result["docs"] == 1000
    assert result["metrics"] == {"read": {"value": 20.0, "unit": "us/doc"}}


def test_results_round_trip_through_a_file(gate, tmp_path):
    path = tmp_path / "run.json"
    result = _results(gate, read=20.0, save=55.5)
    gate.save_results(path, result)
    assert json.loads(path.read_text()) == result
    assert gate.load_results(path) == result


def test_equal_runs_have_no_regression(gate):
    rows = gate.compare(
        _results(gate, read=20.0), _results(gate, read=20.0), 0.2
    )
    assert [row.regressed for row in rows] == [False]


def test_slower_than_the_threshold_is_a_regression(gate):
    old, new = _results(gate, read=20.0), _results(gate, read=24.1)
    rows = gate.compare(old, new, 0.2)
    assert rows[0].regressed
    assert rows[0].ratio == pytest.approx(1.205)


def test_exactly_on_the_threshold_passes(gate):
    old, new = _results(gate, read=20.0), _results(gate, read=24.0)
    assert not gate.compare(old, new, 0.2)[0].regressed


def test_faster_is_never_a_regression(gate):
    old, new = _results(gate, read=20.0), _results(gate, read=5.0)
    assert not gate.compare(old, new, 0.2)[0].regressed


def test_only_the_slow_metric_is_flagged(gate):
    old = _results(gate, read=20.0, save=50.0)
    new = _results(gate, read=20.5, save=80.0)
    flagged = {
        row.name for row in gate.compare(old, new, 0.2) if row.regressed
    }
    assert flagged == {"save"}


def test_the_report_names_every_metric_and_the_verdict(gate):
    old = _results(gate, read=20.0, save=50.0)
    new = _results(gate, read=20.0, save=80.0)
    text = gate.render(gate.compare(old, new, 0.2), 0.2)
    assert "read" in text
    assert "save" in text
    assert "REGRESSION" in text
    ok = gate.render(gate.compare(old, old, 0.2), 0.2)
    assert "REGRESSION" not in ok


def _gate(*args: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _saved(gate, tmp_path: Path, name: str, **options) -> Path:
    path = tmp_path / name
    metrics = options.pop("metrics", {"read": 20.0})
    gate.save_results(path, _results(gate, **options, **metrics))
    return path


def _refused(done: subprocess.CompletedProcess[str], *words: str) -> None:
    """Exit code 2 (the files cannot be compared, not 'a metric regressed'),
    no traceback, a message that names what is wrong and says what to do."""
    text = done.stdout + done.stderr
    assert done.returncode == 2, text
    assert "Traceback" not in text
    assert re.search(r"(?i)\b(hint|try|use|run|check|pass)\b", text), text
    for word in words:
        assert word in text


def test_equal_files_exit_0_and_a_regression_exits_1(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json", metrics={"read": 20.0})
    same = _saved(gate, tmp_path, "same.json", metrics={"read": 20.0})
    slow = _saved(gate, tmp_path, "slow.json", metrics={"read": 30.0})
    assert _gate("compare", old, same).returncode == 0
    assert _gate("compare", old, slow).returncode == 1


def test_a_file_of_another_format_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json")
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"format": 2, "metrics": {}}))
    _refused(_gate("compare", old, other), "format")


def test_a_file_that_is_not_json_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    _refused(_gate("compare", old, broken), "broken.json")


def test_a_missing_file_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json")
    _refused(_gate("compare", old, tmp_path / "nowhere.json"), "nowhere.json")


def test_a_file_without_the_native_key_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json")
    cut = tmp_path / "cut.json"
    data = json.loads(old.read_text())
    del data["native"]
    cut.write_text(json.dumps(data))
    _refused(_gate("compare", old, cut), "native", "cut.json")


def test_a_file_with_native_false_is_refused_even_against_itself(
    gate, tmp_path
):
    pure = _saved(gate, tmp_path, "pure.json", native=False)
    again = _saved(gate, tmp_path, "again.json", native=False)
    _refused(_gate("compare", pure, again), "native", "pure.json")


def test_a_metric_in_one_file_only_exits_2_and_names_it(gate, tmp_path):
    old = _saved(
        gate, tmp_path, "old.json", metrics={"read": 20.0, "gone": 1.0}
    )
    new = _saved(
        gate, tmp_path, "new.json", metrics={"read": 20.0, "added": 1.0}
    )
    _refused(_gate("compare", old, new), "gone", "added")


def _refusal(call) -> Exception:
    """The error that `call` raises (the type is the script's choice)."""
    try:
        call()
    except Exception as error:
        return error
    pytest.fail("the call did not refuse")


def test_compare_refuses_a_metric_that_is_in_one_file_only(gate):
    old = _results(gate, read=20.0, gone=1.0)
    new = _results(gate, read=20.0, added=1.0)
    error = _refusal(lambda: gate.compare(old, new, 0.2))
    assert "gone" in str(error)
    assert "added" in str(error)


def test_compare_refuses_a_native_run_against_a_pure_one(gate):
    error = _refusal(
        lambda: gate.compare(
            _results(gate, native=True, read=1.0),
            _results(gate, native=False, read=1.0),
            0.2,
        )
    )
    assert "native" in str(error)


def test_load_results_refuses_a_native_false_file(gate, tmp_path):
    path = _saved(gate, tmp_path, "pure.json", native=False)
    error = _refusal(lambda: gate.load_results(path))
    assert "native" in str(error)
    assert "pure.json" in str(error)


def test_load_results_refuses_a_file_of_another_format(gate, tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"format": 2, "metrics": {}}))
    error = _refusal(lambda: gate.load_results(path))
    assert "format" in str(error)
    assert "old.json" in str(error)


def test_the_report_of_comparable_files_names_every_metric(gate):
    rows = gate.compare(
        _results(gate, read=20.0, save=50.0),
        _results(gate, read=20.0, save=80.0),
        0.2,
    )
    assert [row.name for row in rows] == ["read", "save"]
    assert "REGRESSION" in gate.render(rows, 0.2)


def _measure(*args: Path | str) -> subprocess.CompletedProcess[str]:
    """`bench_gate.py run` on the test server with a small data set."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), "run", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        env={
            **os.environ,
            "BEANIE_BENCH_DSN": server_dsn(),
            "BEANIE_BENCH_DOCS": "50",
        },
    )


def test_a_run_prints_and_saves_the_numbers_and_drops_its_database(
    gate, tmp_path
):
    out = tmp_path / "run.json"
    with pymongo.MongoClient(server_dsn()) as client:
        before = set(client.list_database_names())
        done = _measure("--out", out)
        left = {
            name
            for name in set(client.list_database_names()) - before
            if name.startswith("bench_gate")
        }
        for name in left:
            client.drop_database(name)
    assert done.returncode == 0, done.stderr
    assert "read_bulk" in done.stdout
    assert left == set()
    saved = gate.load_results(out)
    assert saved["native"] is True
    assert saved["docs"] == 50


def test_a_run_against_a_baseline_compares_and_exits_with_the_verdict(
    gate, tmp_path
):
    out = tmp_path / "run.json"
    assert _measure("--out", out).returncode == 0
    same = _measure("--baseline", out, "--threshold", "100")
    assert same.returncode == 0, same.stderr + same.stdout
    assert "verdict" in same.stdout
    tiny = _saved(gate, tmp_path, "tiny.json", metrics={"read_bulk": 0.001})
    fast_baseline = _measure("--baseline", tiny)
    assert fast_baseline.returncode == 2  # the metric sets differ
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    refused = _measure("--baseline", broken)
    _refused(refused, "broken.json")


def _with_metrics(gate, tmp_path: Path, name: str, metrics) -> Path:
    """A results file of the right format whose `metrics` is `metrics`."""
    path = _saved(gate, tmp_path, name)
    data = json.loads(path.read_text())
    data["metrics"] = metrics
    path.write_text(json.dumps(data))
    return path


def test_a_metric_without_a_value_exits_2_and_names_file_and_metric(
    gate, tmp_path
):
    old = _saved(gate, tmp_path, "old.json", metrics={"a": 1.0})
    bad = _with_metrics(gate, tmp_path, "bad.json", {"a": {}})
    _refused(_gate("compare", old, bad), "bad.json", "a")


def test_metrics_that_are_not_an_object_exit_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json", metrics={"a": 1.0})
    bad = _with_metrics(gate, tmp_path, "list.json", [1])
    _refused(_gate("compare", old, bad), "list.json", "metrics")


def test_a_metric_that_is_not_an_object_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json", metrics={"a": 1.0})
    bad = _with_metrics(gate, tmp_path, "number.json", {"a": 5})
    _refused(_gate("compare", old, bad), "number.json", "a")


def test_a_value_that_is_not_a_number_exits_2(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json", metrics={"a": 1.0})
    text = _with_metrics(
        gate, tmp_path, "text.json", {"a": {"value": "fast", "unit": "us"}}
    )
    flag = _with_metrics(
        gate, tmp_path, "flag.json", {"a": {"value": True, "unit": "us"}}
    )
    _refused(_gate("compare", old, text), "text.json", "a")
    _refused(_gate("compare", old, flag), "flag.json", "a")


def test_a_metric_that_was_zero_before_is_listed_not_judged(gate, tmp_path):
    old = _saved(gate, tmp_path, "old.json", metrics={"a": 0.0})
    new = _saved(gate, tmp_path, "new.json", metrics={"a": 5.0})
    done = _gate("compare", old, new)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "not compared" in done.stdout
    rows = gate.compare(gate.load_results(old), gate.load_results(new), 0.2)
    assert rows[0].ratio is None
    assert not rows[0].regressed
