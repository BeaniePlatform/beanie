"""Files that come from other projects and ship in the wheel have a record
(BEANI-1945, requirement of Roman: an automatic check for every kind).

`third_party/vendored.json` is the record. Every file of the package that is
not Python code and not a template is in it: either as a vendored file (with
its source, version, SPDX license, license file and SHA256), as the text of a
license (with the SHA256 of the text it was copied from), or as a file of our
own. A new file without a record fails here. The license files are listed in
`license-files` of the project, so they are in `dist-info/licenses` of the
wheel, and NOTICE names every vendored part.

The SHA256 of a text file is taken over its bytes with the line ends written as
LF (a checkout on Windows may write CRLF).
"""

import hashlib
import json
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

from tests.support.process import REPOSITORY

REPO = REPOSITORY
PACKAGE = REPO / "beanie"
RECORD = REPO / "third_party" / "vendored.json"
TEXT_SUFFIXES = {".txt", ".svg", ".css", ".js", ".json", ".md", ".typed"}
KINDS = {"vendored", "license-text", "own", "logo-undecided"}
ICON_RELATIONS = {"identical", "differs-from-pinned-version"}


def _sha256(path: Path) -> str:
    data = path.read_bytes()
    if path.suffix in TEXT_SUFFIXES or path.name.endswith("LICENSE"):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _record() -> dict:
    return json.loads(RECORD.read_text(encoding="utf-8"))


def _shipped_files() -> list[str]:
    """The files of the package that are neither code nor templates."""
    found = []
    for path in sorted(PACKAGE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix in {".py", ".html", ".pyc"}:
            continue
        found.append(path.relative_to(REPO).as_posix())
    return found


def _by_path() -> dict[str, dict]:
    return {entry["path"]: entry for entry in _record()["files"]}


def test_the_record_exists_and_every_entry_has_its_fields():
    entries = _record()["files"]
    assert entries
    for entry in entries:
        assert entry["kind"] in KINDS, entry
        assert (REPO / entry["path"]).is_file(), entry["path"]
        if entry["kind"] == "vendored":
            for field in (
                "name",
                "version",
                "source",
                "spdx",
                "license_file",
                "sha256",
                "checked",
            ):
                assert entry.get(field), (entry["path"], field)
        if entry["kind"] == "license-text":
            for field in (
                "source",
                "source_sha256",
                "sha256",
                "of",
                "checked",
            ):
                assert entry.get(field), (entry["path"], field)


def test_every_shipped_file_is_in_the_record():
    recorded = set(_by_path())
    assert [p for p in _shipped_files() if p not in recorded] == []
    assert [p for p in recorded if p not in set(_shipped_files())] == []


def test_the_sha256_of_every_recorded_file_is_the_one_on_disk():
    wrong = [
        path
        for path, entry in _by_path().items()
        if entry["kind"] in {"vendored", "license-text"}
        and _sha256(REPO / path) != entry["sha256"]
    ]
    assert wrong == []


def test_a_license_text_is_byte_equal_to_its_source_or_says_it_is_not():
    for path, entry in _by_path().items():
        if entry["kind"] != "license-text":
            continue
        same = entry["sha256"] == entry["source_sha256"]
        assert same == entry["byte_equal_to_source"], path
        if path.endswith(("Inter-OFL.txt", "JetBrainsMono-OFL.txt")) or (
            path == "beanie/platform/admin/static/icons/LICENSE.txt"
        ):
            assert same, f"{path} must be the text of its source, byte by byte"


def test_every_license_file_of_a_vendored_file_is_recorded():
    by_path = _by_path()
    for path, entry in by_path.items():
        if entry["kind"] == "vendored":
            licence = by_path.get(entry["license_file"])
            assert licence is not None, path
            assert licence["kind"] == "license-text", path


def test_the_two_fonts_have_separate_license_files_and_the_combined_file_is_gone():
    assert not (PACKAGE / "platform/admin/static/fonts/LICENSE.txt").exists()
    for name in ("Inter-OFL.txt", "JetBrainsMono-OFL.txt"):
        assert (PACKAGE / "platform/admin/static/fonts" / name).is_file()


def test_no_font_license_reserves_a_font_name():
    for name in ("Inter-OFL.txt", "JetBrainsMono-OFL.txt"):
        text = (PACKAGE / "platform/admin/static/fonts" / name).read_text(
            "utf-8"
        )
        assert "with reserved font name" not in text.lower(), name


def test_lucide_is_pinned_and_its_icons_have_a_source_hash():
    lucide = _record()["lucide"]
    assert lucide["tag"] == "1.86.0"
    assert (
        lucide["license_file"]
        == "beanie/platform/admin/static/icons/LICENSE.txt"
    )
    template = (PACKAGE / "platform/admin/templates/_icons.html").read_text(
        "utf-8"
    )
    used = set(re.findall(r'name == "([\w-]+)"', template))
    assert {icon["template_name"] for icon in lucide["icons"]} == used
    for icon in lucide["icons"]:
        assert icon["relation"] in ICON_RELATIONS, icon
        assert re.fullmatch(r"[0-9a-f]{64}", icon["source_sha256"]), icon
        assert icon["source"].startswith(
            "https://raw.githubusercontent.com/lucide-icons/lucide/1.86.0/icons/"
        )
    assert lucide["not_lucide_or_unknown"] == [
        "beanie/platform/admin/templates/base.html",
        "beanie/platform/admin/templates/_outline.html",
        "beanie/platform/admin/static/inline.js",
    ]


def test_the_license_files_are_listed_for_the_wheel():
    project = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))
    listed = set(project["project"]["license-files"])
    needed = {
        path
        for path, entry in _by_path().items()
        if entry["kind"] == "license-text"
    }
    assert needed - listed == set()


def test_the_license_files_are_in_the_wheel(tmp_path):
    # flit_core is in the test dependencies: a wheel that cannot be built is a
    # failure of this test, never a skip
    built = subprocess.run(
        [sys.executable, "-m", "flit_core.wheel", "--outdir", str(tmp_path)],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    wheel = next(tmp_path.glob("beanie-*.whl"))
    names = zipfile.ZipFile(wheel).namelist()
    licences = {n for n in names if "/licenses/" in n}
    for path, entry in _by_path().items():
        if entry["kind"] == "license-text":
            assert any(n.endswith("/licenses/" + path) for n in licences), path


def test_notice_names_every_vendored_part_and_says_it_is_not_busl():
    notice = " ".join((REPO / "NOTICE").read_text("utf-8").split())
    assert "are not covered by BUSL-1.1" in notice
    for word in ("htmx 2.0.4", "Inter", "JetBrains Mono", "Lucide"):
        assert word in notice, word
    for path, entry in _by_path().items():
        if entry["kind"] == "license-text":
            assert path.rsplit("/", 1)[-1] in notice or path in notice, path


@pytest.mark.parametrize(
    "path",
    [
        "beanie/platform/admin/static/fonts/Inter-OFL.txt",
        "beanie/platform/admin/static/fonts/JetBrainsMono-OFL.txt",
    ],
)
def test_the_copyright_line_of_a_font_in_notice_is_the_one_of_its_license(
    path,
):
    text = (REPO / path).read_text("utf-8")
    line = text.splitlines()[0]
    assert line.startswith("Copyright")
    notice = (REPO / "NOTICE").read_text("utf-8")
    assert line.split(" (https")[0] in notice


def test_every_record_has_a_date_of_the_check():
    for entry in _record()["files"]:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry.get("checked", "")), (
            entry["path"]
        )


def test_a_vendored_file_names_the_tag_of_its_source_and_the_hash_of_the_source():
    for entry in _record()["files"]:
        if entry["kind"] != "vendored":
            continue
        assert entry.get("source_tag"), entry["path"]
        source_sha = entry.get("source_sha256")
        if source_sha is None:
            assert entry.get("source_sha256_note"), entry["path"]
        else:
            assert re.fullmatch(r"[0-9a-f]{64}", source_sha), entry["path"]


def test_htmx_and_the_inter_files_of_the_charts_are_checked_against_their_source():
    by_path = _by_path()
    htmx = by_path["beanie/platform/admin/static/htmx.min.js"]
    assert htmx["source_sha256"] == htmx["sha256"]
    notice = (PACKAGE / "charts/fonts/NOTICE.txt").read_text("utf-8")
    for name in ("Regular", "SemiBold", "Bold"):
        entry = by_path[f"beanie/charts/fonts/Inter-{name}.ttf"]
        assert entry["source_sha256"] in notice, name
        assert entry["source_file"].endswith(f"Inter-{name}.woff2")


def test_an_icon_that_differs_from_the_pinned_version_has_an_attribution_note():
    for icon in _record()["lucide"]["icons"]:
        if icon["relation"] == "differs-from-pinned-version":
            assert icon["note"] == "from an earlier Lucide release (ISC/MIT)", icon


def test_the_tags_of_jetbrains_mono_that_were_compared_are_recorded():
    entry = _by_path()[
        "beanie/platform/admin/static/fonts/JetBrainsMono-OFL.txt"
    ]
    compared = entry["tags_compared"]
    assert compared["v2.210"] == compared["v2.221"] == compared["v2.242"]
    assert compared["v2.304"] != compared["v2.210"]
    assert compared["v2.210"] == entry["sha256"]
    assert entry["tag_of_the_font_version"] == "none: the font says 2.211"


def test_the_font_script_header_names_the_license_by_a_path_in_the_wheel():
    path = PACKAGE / "charts/static/beanie-charts-font.js"
    header = path.read_text("utf-8").split("\n", 1)[0]
    for part in (
        "Inter",
        "Copyright (c) 2016 The Inter Project Authors",
        "SIL Open Font License 1.1",
        "beanie/charts/fonts/Inter-OFL.txt",
    ):
        assert part in header, part
    assert "beanie-odm.com" not in header
