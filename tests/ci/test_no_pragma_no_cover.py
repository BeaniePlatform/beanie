"""No `pragma: no cover` in the code (rule of Roman, BEANI-1877)."""

from tests.support.process import REPOSITORY

ROOT = REPOSITORY
MARK = "pragma: no " + "cover"  # written in two pieces: this file is no hit


def test_no_source_file_carries_the_mark():
    hits = []
    for path in sorted((ROOT / "beanie").rglob("*.py")):
        for number, text in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if MARK in text:
                hits.append(f"{path.relative_to(ROOT)}:{number}")
    assert hits == [], "no pragma without the word of Roman: " + ", ".join(
        hits
    )
