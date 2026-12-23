"""`import beanie` must not load the parts that act at import time
(BEANI-1217): `beanie.sync` builds a bridge and registers `atexit` and fork
hooks, so it is loaded only when the user imports it."""

from tests.support.process import REPOSITORY, run_python

ROOT = REPOSITORY

HEAVY = ["beanie.sync", "beanie.platform.admin", "beanie.auth"]


def test_import_beanie_does_not_load_the_parts_with_import_effects():
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r}); import beanie\n"
        f"assert beanie.__file__.startswith({str(ROOT)!r})\n"
        f"print([m for m in {HEAVY!r} if m in sys.modules])"
    )
    done = run_python(code)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]", done.stdout
