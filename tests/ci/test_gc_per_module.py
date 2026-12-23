"""The conftest collects garbage once per test MODULE, not after every test
(BEANI-2001). A full pass costs time in proportion to the objects alive, and
that number grows during a run: a full pass after each of 7700 tests made the
area tests/odm take 777 s against 123 s with one pass per module."""

from tests.ci.gc_run import run_session

MODULES = 3
TESTS_PER_MODULE = 100
KEPT_PER_MODULE = 1000


def _module() -> str:
    tests = "\n".join(
        f"def test_{number}():\n    pass\n"
        for number in range(TESTS_PER_MODULE)
    )
    # a test makes objects that stay alive after the module: the freeze must
    # take them out of the view of the next pass
    return (
        f"KEPT = []\n\n\ndef test_keeps():\n"
        f"    KEPT.extend([] for _ in range({KEPT_PER_MODULE}))\n\n\n" + tests
    )


def _run(tmp_path):
    modules = {f"test_m{number}.py": _module() for number in range(MODULES)}
    output, code, seen = run_session(tmp_path / "many", modules)
    assert code == 0, output
    assert f"{MODULES * (TESTS_PER_MODULE + 1)} passed" in output
    return seen


def test_a_module_gets_one_full_pass_not_one_per_test(tmp_path):
    full = _run(tmp_path)["full"]
    # one pass at collection and one per module; the interpreter makes
    # a few by itself (0 to 3 seen): one per test would be 300
    assert full <= MODULES + 5, full


def test_what_a_module_keeps_alive_is_frozen_after_the_module(tmp_path):
    seen = _run(tmp_path)
    gained = seen["frozen_at_end"] - seen["frozen_at_start"]
    assert gained >= MODULES * KEPT_PER_MODULE, seen
