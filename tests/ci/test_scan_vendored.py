"""The scan of the files that Beanie ships inside its wheel (BEANI-1937).

The scanner of the environment sees only Python packages. The wheel of
Beanie also holds files of other people (htmx, fonts, icons) and files of ours
(scripts, styles). `third_party/vendored.json` (BEANI-1945, the one record of
these files) lists every such file: the scanner reads it, a new file without a
record, a changed file, a missing license file and a license that the policy
does not allow fail. There is no second list.
"""

import datetime
import hashlib
import json

import pytest

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

ROOT = REPOSITORY
SCRIPT = ROOT / "scripts" / "scan_licenses.py"
POLICY_FILE = ROOT / "scripts" / "licenses" / "license-policy.toml"
EXCEPTIONS_FILE = ROOT / "scripts" / "licenses" / "license-exceptions.toml"
VENDORED_FILE = ROOT / "third_party" / "vendored.json"
TODAY = datetime.date(2026, 12, 2)


@pytest.fixture(scope="module")
def scan():
    with loaded_script("scan_licenses", SCRIPT) as module:
        yield module


@pytest.fixture(scope="module")
def policy(scan):
    return scan.load_policy(POLICY_FILE)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package(tmp_path, files):
    """A folder with a `beanie` package that holds the given files."""
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return tmp_path


def vendored(**values):
    base = {
        "kind": "vendored",
        "checked": "2026-12-02",
        "source": "https://example.org/lib",
    }
    return {**base, **values}


def data_file(tmp_path, *entries, lucide=None):
    document = {"about": "test", "checked": "2026-12-02", "files": entries}
    if lucide is not None:
        document["lucide"] = lucide
    path = tmp_path / "vendored.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def check(scan, tmp_path, *entries, profile="runtime", lucide=None):
    found = scan.load_vendored(data_file(tmp_path, *entries, lucide=lucide))
    return {
        row.name: row
        for row in scan.check_vendored(
            tmp_path, found, scan.load_policy(POLICY_FILE), profile
        )
    }


ICONS = "beanie/platform/admin/templates/_icons.html"
LIB = b"/* a library */"
TEXT = b"the license text"
GOOD = {
    "beanie/lib.js": LIB,
    "beanie/lib.LICENSE": TEXT,
}


def good_entries():
    return [
        vendored(
            path="beanie/lib.js",
            name="lib",
            version="1.2",
            spdx="0BSD",
            license_file="beanie/lib.LICENSE",
            sha256=sha(LIB),
        ),
        {
            "path": "beanie/lib.LICENSE",
            "kind": "license-text",
            "of": "lib",
            "source": "https://example.org/LICENSE",
            "source_sha256": sha(TEXT),
            "sha256": sha(TEXT),
            "byte_equal_to_source": True,
            "checked": "2026-12-02",
        },
    ]


# ------------------------------------------------------------- the real data


def test_every_file_of_the_package_is_recorded_and_unchanged(scan, policy):
    found = scan.load_vendored(VENDORED_FILE)
    rows = scan.check_vendored(ROOT, found, policy, "runtime")
    failed = [(r.name, r.reason) for r in rows if r.status == "fail"]
    assert failed == []
    assert len(rows) >= 22


def test_the_known_third_party_files_have_their_licenses(scan, policy):
    found = {e.path: e for e in scan.load_vendored(VENDORED_FILE)}
    expected = {
        "beanie/platform/admin/static/htmx.min.js": "0BSD",
        "beanie/platform/admin/static/fonts/inter-latin.woff2": "OFL-1.1",
        "beanie/platform/admin/static/fonts/jetbrains-mono-latin.woff2": "OFL-1.1",
        "beanie/charts/fonts/Inter-Regular.ttf": "OFL-1.1",
        "beanie/charts/fonts/Inter-SemiBold.ttf": "OFL-1.1",
        "beanie/charts/fonts/Inter-Bold.ttf": "OFL-1.1",
        "beanie/charts/static/beanie-charts-font.js": "OFL-1.1",
    }
    for path, spdx in expected.items():
        assert found[path].kind == "vendored"
        assert found[path].spdx == spdx
        assert (ROOT / found[path].license_file).is_file()
    assert found["beanie/platform/admin/static/htmx.min.js"].version == "2.0.4"


def test_the_icons_of_lucide_are_a_row_with_their_license_file(scan, policy):
    found = {e.path: e for e in scan.load_vendored(VENDORED_FILE)}
    icons = found["beanie/platform/admin/templates/_icons.html"]
    assert icons.kind == "vendored"
    assert icons.name == "Lucide icons"
    assert icons.version == "1.86.0"
    assert (
        icons.license_file == "beanie/platform/admin/static/icons/LICENSE.txt"
    )


def test_the_v3_admin_logos_are_recorded_as_own(scan, policy):
    found = scan.load_vendored(VENDORED_FILE)
    rows = {
        r.name: r for r in scan.check_vendored(ROOT, found, policy, "runtime")
    }
    assert "beanie/platform/admin/static/beanie-logo.svg" not in rows
    for path in (
        "beanie/platform/admin/static/beanie-icon.svg",
        "beanie/platform/admin/static/beanie-favicon.svg",
    ):
        logo = rows[path]
        assert logo.status == "ok"
        assert logo.license == "ours"


def test_the_files_of_the_package_are_found_without_python_and_templates(scan):
    shipped = scan.shipped_files(ROOT)
    assert "beanie/platform/admin/static/htmx.min.js" in shipped
    assert "beanie/py.typed" in shipped
    assert not any(p.endswith((".py", ".html", ".pyc")) for p in shipped)
    assert not any("__pycache__" in p for p in shipped)
    assert shipped == sorted(shipped)


# --------------------------------------------------------------- the checks


def test_a_recorded_and_unchanged_file_passes(scan, tmp_path):
    package(tmp_path, GOOD)
    rows = check(scan, tmp_path, *good_entries())
    assert rows["beanie/lib.js"].status == "ok"
    assert rows["beanie/lib.js"].license == "0BSD"
    assert rows["beanie/lib.js"].version == "1.2"
    assert rows["beanie/lib.LICENSE"].status == "ok"


def test_the_hash_of_a_text_file_ignores_the_line_ends(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/lib.js": b"one\r\ntwo\r\n"})
    entries = good_entries()
    entries[0]["sha256"] = sha(b"one\ntwo\n")
    assert check(scan, tmp_path, *entries)["beanie/lib.js"].status == "ok"


def test_a_new_file_without_a_record_fails(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/static/new.png": b"\x89PNG"})
    rows = check(scan, tmp_path, *good_entries())
    assert rows["beanie/static/new.png"].status == "fail"
    assert "no record" in rows["beanie/static/new.png"].reason


def test_python_files_and_templates_need_no_record(scan, tmp_path):
    package(
        tmp_path,
        {
            **GOOD,
            "beanie/code.py": b"x = 1",
            "beanie/page.html": b"<p>",
            "beanie/__pycache__/code.cpython-313.pyc": b"\x00",
        },
    )
    rows = check(scan, tmp_path, *good_entries())
    assert set(rows) == {"beanie/lib.js", "beanie/lib.LICENSE"}


def test_a_changed_file_fails(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/lib.js": LIB + b" "})
    rows = check(scan, tmp_path, *good_entries())
    assert rows["beanie/lib.js"].status == "fail"
    assert "SHA256" in rows["beanie/lib.js"].reason


def test_a_changed_license_text_fails(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/lib.LICENSE": TEXT + b"!"})
    rows = check(scan, tmp_path, *good_entries())
    assert rows["beanie/lib.LICENSE"].status == "fail"


def test_a_recorded_file_that_is_gone_fails(scan, tmp_path):
    package(tmp_path, {"beanie/lib.LICENSE": TEXT})
    rows = check(scan, tmp_path, *good_entries())
    assert rows["beanie/lib.js"].status == "fail"
    assert "not in the package" in rows["beanie/lib.js"].reason


def test_a_missing_license_file_fails(scan, tmp_path):
    package(tmp_path, {"beanie/lib.js": LIB})
    rows = check(scan, tmp_path, good_entries()[0])
    assert rows["beanie/lib.js"].status == "fail"
    assert "license file" in rows["beanie/lib.js"].reason


def test_a_license_text_that_nothing_uses_fails(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/extra.LICENSE": b"unused"})
    rows = check(
        scan,
        tmp_path,
        *good_entries(),
        {
            "path": "beanie/extra.LICENSE",
            "kind": "license-text",
            "of": "unused",
            "sha256": sha(b"unused"),
            "checked": "2026-12-02",
        },
    )
    assert rows["beanie/extra.LICENSE"].status == "fail"
    assert "no file uses it" in rows["beanie/extra.LICENSE"].reason


@pytest.mark.parametrize(
    "spdx, status",
    [
        ("MIT", "ok"),
        ("OFL-1.1", "ok"),
        ("ISC AND MIT", "ok"),
        ("ISC AND LGPL-3.0-only", "warn"),
        ("MPL-2.0", "warn"),
        ("GPL-3.0-only", "fail"),
        ("CC-BY-NC-4.0", "fail"),
        ("UNKNOWN", "fail"),
    ],
)
def test_the_license_of_a_file_follows_the_policy(
    scan, tmp_path, spdx, status
):
    package(tmp_path, GOOD)
    first, second = good_entries()
    first["spdx"] = spdx
    rows = check(scan, tmp_path, first, second)
    assert rows["beanie/lib.js"].status == status


def test_a_copyleft_file_in_the_tools_profile_only_warns(scan, tmp_path):
    package(tmp_path, GOOD)
    first, second = good_entries()
    first["spdx"] = "GPL-3.0-only"
    rows = check(scan, tmp_path, first, second, profile="tools")
    assert rows["beanie/lib.js"].status == "warn"


def test_a_file_of_ours_needs_a_record_but_no_hash(scan, tmp_path):
    package(tmp_path, {"beanie/own.js": b"one", **GOOD})
    entries = [
        *good_entries(),
        {"path": "beanie/own.js", "kind": "own", "checked": "2026-12-02"},
    ]
    rows = check(scan, tmp_path, *entries)
    assert rows["beanie/own.js"].status == "ok"
    assert rows["beanie/own.js"].license == "ours"
    package(tmp_path, {"beanie/own.js": b"two"})  # an edit of our own file
    assert check(scan, tmp_path, *entries)["beanie/own.js"].status == "ok"


def test_a_file_whose_author_is_not_decided_is_pending(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/logo.svg": b"<svg/>"})
    entries = [
        *good_entries(),
        {
            "path": "beanie/logo.svg",
            "kind": "logo-undecided",
            "checked": "2026-12-02",
        },
    ]
    rows = check(scan, tmp_path, *entries)
    assert rows["beanie/logo.svg"].status == "pending"
    assert "Roman" in rows["beanie/logo.svg"].reason


def test_the_icons_of_lucide_are_checked_by_their_license(scan, tmp_path):
    package(tmp_path, {**GOOD, ICONS: b"<svg/>"})
    lucide = {
        "tag": "1.86.0",
        "license_file": "beanie/lib.LICENSE",
        "spdx": "ISC AND MIT",
        "icons": [],
    }
    rows = check(scan, tmp_path, *good_entries(), lucide=lucide)
    row = rows[ICONS]
    assert row.license == "ISC AND MIT"
    assert row.version == "1.86.0"
    assert row.status == "ok"
    lucide["license_file"] = "beanie/none.LICENSE"
    rows = check(scan, tmp_path, *good_entries(), lucide=lucide)
    assert rows[ICONS].status == "fail"


def test_the_icons_without_a_license_in_the_record_are_pending(scan, tmp_path):
    package(tmp_path, {**GOOD, ICONS: b"<svg/>"})
    lucide = {"tag": "1.86.0", "license_file": "beanie/lib.LICENSE"}
    rows = check(scan, tmp_path, *good_entries(), lucide=lucide)
    row = rows[ICONS]
    assert row.status == "pending"
    assert "spdx" in row.reason


# ------------------------------------------------------------ a broken file


@pytest.mark.parametrize(
    "bad, message",
    [
        (vendored(path="a", name="x"), "version"),
        ({"path": "a", "kind": "mystery"}, "kind"),
        ({"kind": "own"}, "path"),
        (
            vendored(
                path="a",
                name="x",
                version="1",
                spdx="MIT",
                license_file="b",
                sha256="not-a-hash",
            ),
            "sha256",
        ),
        (
            {"path": "a", "kind": "license-text", "sha256": "0" * 64},
            "of",
        ),
    ],
)
def test_an_entry_with_a_bad_field_is_refused(scan, tmp_path, bad, message):
    with pytest.raises(scan.LicenseScanError, match=message):
        scan.load_vendored(data_file(tmp_path, bad))


def test_the_same_file_twice_is_refused(scan, tmp_path):
    one = {"path": "beanie/a.js", "kind": "own", "checked": "2026-12-02"}
    with pytest.raises(scan.LicenseScanError, match="twice"):
        scan.load_vendored(data_file(tmp_path, one, one))


def test_a_missing_or_broken_record_is_refused(scan, tmp_path):
    with pytest.raises(scan.LicenseScanError, match="not found"):
        scan.load_vendored(tmp_path / "nothing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{ not json", encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match="JSON"):
        scan.load_vendored(broken)
    wrong = tmp_path / "wrong.json"
    wrong.write_text('{"about": "x"}', encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match="files"):
        scan.load_vendored(wrong)


# -------------------------------------------------------------- the command


def run_main(scan, tmp_path, *args):
    return scan.main(
        [
            "--policy",
            str(POLICY_FILE),
            "--exceptions",
            str(EXCEPTIONS_FILE),
            *args,
        ],
        today=TODAY,
    )


def test_the_command_checks_the_real_files_and_passes(scan):
    assert run_main(scan, None, "--only-vendored") == 0


def test_the_real_files_also_pass_as_a_release(scan):
    # the license of the Lucide icons is known (NOTICE: ISC), so no row of the
    # real record waits for a person to read it
    assert run_main(scan, None, "--only-vendored", "--release") == 0


def test_the_command_fails_for_a_new_file(scan, tmp_path, capsys):
    package(tmp_path, {**GOOD, "beanie/static/new.png": b"\x89PNG"})
    path = data_file(tmp_path, *good_entries())
    report = tmp_path / "report.json"
    code = run_main(
        scan,
        tmp_path,
        "--only-vendored",
        "--vendored",
        str(path),
        "--root",
        str(tmp_path),
        "--report-json",
        str(report),
    )
    assert code == 1
    assert "no record" in capsys.readouterr().out
    names = {p["name"] for p in json.loads(report.read_text())["packages"]}
    assert "beanie/static/new.png" in names


def test_a_release_does_not_pass_with_a_file_that_is_pending(scan, tmp_path):
    package(tmp_path, {**GOOD, "beanie/logo.svg": b"<svg/>"})
    entries = [
        *good_entries(),
        {
            "path": "beanie/logo.svg",
            "kind": "logo-undecided",
            "checked": "2026-12-02",
        },
    ]
    path = data_file(tmp_path, *entries)
    args = ["--only-vendored", "--vendored", str(path)]
    args += ["--root", str(tmp_path)]
    assert run_main(scan, tmp_path, *args) == 0
    assert run_main(scan, tmp_path, *args, "--release") == 1


def test_the_command_adds_the_files_to_the_scan_of_an_environment(
    scan, tmp_path
):
    package(tmp_path / "root", GOOD)
    site = tmp_path / "site"
    site.mkdir()
    folder = site / "good-1.0.dist-info"
    folder.mkdir()
    (folder / "METADATA").write_text(
        "Metadata-Version: 2.4\nName: good\nVersion: 1.0\n"
        "License-Expression: MIT\n",
        encoding="utf-8",
    )
    path = data_file(tmp_path, *good_entries())
    args = ["--path", str(site), "--vendored", str(path)]
    assert (
        run_main(scan, tmp_path, *args, "--root", str(tmp_path / "root")) == 0
    )
    (tmp_path / "root" / "beanie" / "lib.js").write_bytes(b"changed")
    assert (
        run_main(scan, tmp_path, *args, "--root", str(tmp_path / "root")) == 1
    )


def test_the_command_needs_something_to_scan(scan, capsys):
    with pytest.raises(SystemExit) as stopped:
        scan.main([])
    assert stopped.value.code == 2
    assert "--only-vendored" in capsys.readouterr().err
