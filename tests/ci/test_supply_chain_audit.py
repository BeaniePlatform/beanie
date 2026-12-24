"""Supply-chain vulnerability audit: lowest-install CI coverage (BEANI-1942)
and GitHub Advisories + bundled native libraries audit (BEANI-1979).

All tests are offline and deterministic: no live network calls are made.
"""

import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script
from tests.support.servers import FREE_PORT, LOCALHOST

pytestmark = pytest.mark.unit

ROOT = REPOSITORY
AUDIT_SCRIPT = ROOT / "scripts" / "audit_advisories.py"
AUDIT_WORKFLOW = ROOT / ".github" / "workflows" / "audit.yml"


@pytest.fixture(scope="module")
def audit() -> Any:
    with loaded_script("audit_advisories", AUDIT_SCRIPT) as module:
        yield module


def _non_comment_lines(run_block: str) -> list[str]:
    return [
        line.strip()
        for line in run_block.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_audit_workflow_covers_lowest_installs_and_ghsa_native_libs() -> None:
    flow = yaml.safe_load(AUDIT_WORKFLOW.read_text("utf-8"))
    lowest_job = flow["jobs"]["pip-audit-lowest"]
    assert "continue-on-error" not in lowest_job
    lowest_groups = {
        g["name"] for g in lowest_job["strategy"]["matrix"]["group"]
    }
    assert {"core", "driver", "web-and-auth", "doc"} <= lowest_groups

    matching_steps: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
    for job in flow["jobs"].values():
        for step in job.get("steps", []):
            cmd_lines = _non_comment_lines(str(step.get("run", "")))
            audit_lines = [
                line
                for line in cmd_lines
                if "scripts/audit_advisories.py" in line
            ]
            if audit_lines:
                matching_steps.append((job, step, audit_lines))

    assert len(matching_steps) >= 1, (
        "audit.yml must have an active step running scripts/audit_advisories.py"
    )
    for job, step, audit_lines in matching_steps:
        assert "continue-on-error" not in job
        assert "continue-on-error" not in step
        assert any(
            "--check-installed" in line and "--help" not in line
            for line in audit_lines
        ), audit_lines


def test_parse_ghsa_advisories_extracts_entries_and_skips_withdrawn(
    audit: Any,
) -> None:
    payload = [
        {
            "ghsa_id": "GHSA-2xqv-j3jp-fg52",
            "severity": "medium",
            "summary": "libmongocrypt issue fixed in 1.21.2",
            "withdrawn_at": None,
            "vulnerabilities": [
                {
                    "package": {"name": "libmongocrypt", "ecosystem": "other"},
                    "vulnerable_version_range": ">= 1.0.0, < 1.21.2",
                    "patched_versions": "1.21.2",
                }
            ],
        },
        {
            "ghsa_id": "GHSA-j29g-r9cq-fh35",
            "severity": "high",
            "summary": "older libmongocrypt issue with no patch field",
            "vulnerabilities": [
                {
                    "package": {"name": "libmongocrypt"},
                    "vulnerable_version_range": "< 1.20.2",
                    "patched_versions": None,
                },
                {
                    "package": {"name": "unrelated-lib"},
                    "vulnerable_version_range": "< 2.0.0",
                    "patched_versions": "2.0.0",
                },
            ],
        },
        {
            "ghsa_id": "GHSA-withdrawn-0001",
            "severity": "critical",
            "summary": "withdrawn advisory must be ignored",
            "withdrawn_at": "2026-12-01T00:00:00Z",
            "vulnerabilities": [
                {
                    "package": {"name": "libmongocrypt"},
                    "vulnerable_version_range": ">= 0.0.1",
                    "patched_versions": "9.9.9",
                }
            ],
        },
    ]
    advisories = audit.parse_ghsa_advisories(
        payload, default_component="libmongocrypt"
    )
    assert len(advisories) == 3

    first, second, third = advisories
    assert first.advisory_id == "GHSA-2xqv-j3jp-fg52"
    assert first.source == "ghsa"
    assert first.component == "libmongocrypt"
    assert first.severity == "medium"
    assert first.vulnerable_range == ">= 1.0.0, < 1.21.2"
    assert first.patched_version == "1.21.2"
    assert first.summary == "libmongocrypt issue fixed in 1.21.2"

    assert second.advisory_id == "GHSA-j29g-r9cq-fh35"
    assert second.source == "ghsa"
    assert second.component == "libmongocrypt"
    assert second.severity == "high"
    assert second.vulnerable_range == "< 1.20.2"
    assert second.patched_version == ""
    assert second.summary == "older libmongocrypt issue with no patch field"

    assert third.advisory_id == "GHSA-j29g-r9cq-fh35"
    assert third.component == "unrelated-lib"
    assert third.vulnerable_range == "< 2.0.0"
    assert third.patched_version == "2.0.0"


def test_parse_osv_advisories_extracts_ranges_last_affected_and_skips_withdrawn(
    audit: Any,
) -> None:
    payload = {
        "vulns": [
            {
                "id": "PYSEC-2026-9999",
                "summary": "Sample PyPI advisory",
                "database_specific": {"severity": "HIGH"},
                "affected": [
                    {
                        "package": {"name": "aiohttp", "ecosystem": "PyPI"},
                        "ranges": [
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"introduced": "3.0.0"},
                                    {"fixed": "3.14.4"},
                                ],
                            },
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"introduced": "2.0.0"},
                                    {"last_affected": "2.3.10"},
                                ],
                            },
                        ],
                    }
                ],
            },
            {
                "id": "PYSEC-2026-WITHDRAWN",
                "summary": "Withdrawn OSV entry",
                "withdrawn": "2026-12-01T00:00:00Z",
                "affected": [
                    {
                        "package": {"name": "aiohttp", "ecosystem": "PyPI"},
                        "ranges": [
                            {
                                "type": "ECOSYSTEM",
                                "events": [{"introduced": "0"}],
                            }
                        ],
                    }
                ],
            },
        ]
    }
    advisories = audit.parse_osv_advisories(payload, component="aiohttp")
    assert len(advisories) == 2

    first, second = advisories
    assert first.advisory_id == "PYSEC-2026-9999"
    assert first.source == "osv"
    assert first.component == "aiohttp"
    assert first.severity == "HIGH"
    assert first.vulnerable_range == ">= 3.0.0, < 3.14.4"
    assert first.patched_version == "3.14.4"
    assert first.summary == "Sample PyPI advisory"

    assert second.advisory_id == "PYSEC-2026-9999"
    assert second.source == "osv"
    assert second.component == "aiohttp"
    assert second.vulnerable_range == ">= 2.0.0, <= 2.3.10"
    assert second.patched_version == ""


def test_parse_osv_advisories_handles_multi_interval_ranges_and_zero(
    audit: Any,
) -> None:
    payload = {
        "vulns": [
            {
                "id": "PYSEC-2026-MULTI",
                "summary": "Multi-interval OSV advisory",
                "database_specific": {"severity": "MEDIUM"},
                "affected": [
                    {
                        "package": {"name": "demo", "ecosystem": "PyPI"},
                        "ranges": [
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"introduced": "1.0.0"},
                                    {"fixed": "1.2.0"},
                                    {"introduced": "2.0.0"},
                                    {"fixed": "2.1.0"},
                                ],
                            },
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"introduced": "0"},
                                    {"fixed": "0.5.0"},
                                ],
                            },
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"introduced": "3.0.0"},
                                    {"introduced": "3.5.0"},
                                ],
                            },
                            {
                                "type": "ECOSYSTEM",
                                "events": [
                                    {"fixed": "0.1.0"},
                                    {"last_affected": "0.0.5"},
                                ],
                            },
                        ],
                    }
                ],
            }
        ]
    }
    advisories = audit.parse_osv_advisories(payload, component="demo")
    ranges = [a.vulnerable_range for a in advisories]
    assert ">= 1.0.0, < 1.2.0" in ranges
    assert ">= 2.0.0, < 2.1.0" in ranges
    assert ">= 0, < 0.5.0" in ranges
    assert ">= 3.0.0" in ranges
    assert ">= 3.5.0" in ranges

    for ver, expected in [
        ("1.1.0", True),
        ("1.2.0", False),
        ("1.5.0", False),
        ("2.0.5", True),
        ("2.1.0", False),
        ("0.4.0", True),
    ]:
        comp = [audit.InstalledComponent(name="demo", version=ver)]
        found = audit.evaluate_advisories(comp, advisories[:3])
        assert bool(found) is expected, (ver, found)


def test_fetch_ghsa_and_check_installed_against_loopback_http_server(
    audit: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("pymongocrypt")
    responses: dict[str, tuple[int, Any]] = {
        "/repos/mongodb/libmongocrypt/security-advisories?per_page=100": (
            200,
            [
                {
                    "ghsa_id": "GHSA-loopback-0001",
                    "severity": "medium",
                    "summary": "loopback advisory",
                    "vulnerabilities": [
                        {
                            "package": {"name": "libmongocrypt"},
                            "vulnerable_version_range": ">= 0.0.1",
                            "patched_versions": "99.0.0",
                        }
                    ],
                }
            ],
        ),
        "/repos/bad/repo/security-advisories?per_page=100": (
            200,
            {"message": "not a list"},
        ),
    }

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, body = responses.get(self.path, (404, {}))
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer((LOCALHOST, FREE_PORT), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://{LOCALHOST}:{port}"
        data = audit.fetch_ghsa_repo_advisories(
            "mongodb/libmongocrypt", api_base=base
        )
        assert data[0]["ghsa_id"] == "GHSA-loopback-0001"

        with pytest.raises(audit.AdvisoryAuditError, match="Unexpected GHSA"):
            audit.fetch_ghsa_repo_advisories("bad/repo", api_base=base)

        rc = audit.main(
            ["--check-installed", "--ghsa-api-base", base, "--json"]
        )
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["findings"][0]["advisory_id"] == "GHSA-loopback-0001"
    finally:
        server.shutdown()
        server.server_close()


def test_probe_and_edge_cases_cover_missing_modules_and_empty_args(
    audit: Any, tmp_path: Path
) -> None:
    assert audit._probe_pymongocrypt("beanie_missing_module_xyz") is None
    assert audit._probe_pymongocrypt("json") is None
    wheel = tmp_path / "dir_entry.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pkg/", b"")
        archive.writestr("pkg/libunver.so", b"\x7fELF")
    libs = audit.scan_wheel_native_libs(wheel)
    assert len(libs) == 1
    assert libs[0].version == ""
    assert audit.evaluate_advisories(libs, []) == []

    with pytest.raises(SystemExit) as exc_info:
        audit.main([])
    assert exc_info.value.code == 2


@pytest.mark.parametrize(
    "version,spec,expected",
    [
        ("1.21.1", ">= 1.0.0, < 1.21.2", True),
        ("1.21.2", ">= 1.0.0, < 1.21.2", False),
        ("1.0.0", ">= 1.0.0, < 1.21.2", True),
        ("0.9.9", ">= 1.0.0, < 1.21.2", False),
        ("1.20.1", "< 1.20.2", True),
        ("1.20.2", "< 1.20.2", False),
        ("1.21.1", "= 1.21.1", True),
        ("1.21.2", "= 1.21.1", False),
        ("2.3.10", ">= 2.0.0, <= 2.3.10", True),
        ("2.3.11", ">= 2.0.0, <= 2.3.10", False),
    ],
)
def test_version_is_vulnerable_boundaries(
    audit: Any, version: str, spec: str, expected: bool
) -> None:
    assert audit.version_is_vulnerable(version, spec) is expected


def test_version_is_vulnerable_rejects_empty_and_invalid_inputs_with_hints(
    audit: Any,
) -> None:
    with pytest.raises(audit.AdvisoryAuditError) as empty_exc:
        audit.version_is_vulnerable("1.0.0", "")
    assert "empty" in str(empty_exc.value).lower()
    assert "hint" in str(empty_exc.value).lower()

    with pytest.raises(audit.AdvisoryAuditError) as spec_exc:
        audit.version_is_vulnerable("1.0.0", "not-a-valid-range!!!")
    assert "specifier" in str(spec_exc.value).lower()
    assert "hint" in str(spec_exc.value).lower()

    with pytest.raises(audit.AdvisoryAuditError) as ver_exc:
        audit.version_is_vulnerable("not-a-version", ">= 1.0.0")
    assert "version" in str(ver_exc.value).lower()
    assert "hint" in str(ver_exc.value).lower()


def test_scan_wheel_native_libs_detects_versioned_unversioned_dylib_and_dll(
    audit: Any, tmp_path: Path
) -> None:
    wheel = tmp_path / "pymongocrypt-1.21.3-py3-none-manylinux.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pymongocrypt/__init__.py", b"")
        archive.writestr("pymongocrypt/libmongocrypt.so", b"\x7fELF")
        archive.writestr("pymongocrypt.libs/libcrypto.so.3.4.0", b"\x7fELF")
        archive.writestr(
            "pymongocrypt/libfoo.1.2.3.dylib", b"\xcf\xfa\xed\xfe"
        )
        archive.writestr("pymongocrypt/libbar.dylib", b"\xcf\xfa\xed\xfe")
        archive.writestr("pymongocrypt/mongocrypt.dll", b"MZ")

    libs = audit.scan_wheel_native_libs(wheel)
    by_name = {item.name: item for item in libs}
    assert by_name["libmongocrypt"].version == ""
    assert by_name["libmongocrypt"].parent_package == "pymongocrypt"
    assert by_name["libcrypto"].version == "3.4.0"
    assert by_name["libfoo"].version == "1.2.3"
    assert by_name["libbar"].version == ""
    assert by_name["mongocrypt"].version == ""


def test_discover_bundled_native_libs_probes_real_installed_pymongocrypt(
    audit: Any,
) -> None:
    pymongocrypt = pytest.importorskip("pymongocrypt")
    specs = {s.python_package: s for s in audit.BUNDLED_NATIVE_SPECS}
    assert "pymongocrypt" in specs
    assert specs["pymongocrypt"].native_name == "libmongocrypt"
    assert specs["pymongocrypt"].github_repo == "mongodb/libmongocrypt"

    discovered = audit.discover_bundled_native_libs()
    by_name = {c.name: c for c in discovered}
    assert "libmongocrypt" in by_name
    libmc = by_name["libmongocrypt"]
    assert libmc.version == pymongocrypt.libmongocrypt_version()
    assert libmc.kind == "native"
    assert libmc.parent_package == "pymongocrypt"


def test_evaluate_advisories_checks_all_fields_normalization_and_patched(
    audit: Any,
) -> None:
    advisories = [
        audit.Advisory(
            advisory_id="GHSA-2xqv-j3jp-fg52",
            source="ghsa",
            component="libmongocrypt",
            severity="medium",
            vulnerable_range=">= 1.0.0, < 1.21.2",
            patched_version="1.21.2",
            summary="libmongocrypt vulnerability",
        ),
        audit.Advisory(
            advisory_id="PYSEC-2026-9999",
            source="osv",
            component="aiohttp",
            severity="high",
            vulnerable_range=">= 3.0.0, < 3.14.4",
            patched_version="3.14.4",
            summary="aiohttp vulnerability",
        ),
    ]
    vulnerable_components = [
        audit.InstalledComponent(
            name="Lib_MongoCrypt",
            version="1.21.1",
            kind="native",
            parent_package="pymongocrypt",
        ),
        audit.InstalledComponent(
            name="AioHttp",
            version="3.13.5",
            kind="python",
        ),
    ]
    findings = audit.evaluate_advisories(vulnerable_components, advisories)
    by_id = {f.advisory_id: f for f in findings}
    assert set(by_id) == {"GHSA-2xqv-j3jp-fg52", "PYSEC-2026-9999"}

    ghsa_f = by_id["GHSA-2xqv-j3jp-fg52"]
    assert ghsa_f.source == "ghsa"
    assert ghsa_f.component == "Lib_MongoCrypt"
    assert ghsa_f.installed_version == "1.21.1"
    assert ghsa_f.patched_version == "1.21.2"
    assert ghsa_f.severity == "medium"
    assert ghsa_f.parent_package == "pymongocrypt"
    assert "1.21.2" in ghsa_f.hint

    osv_f = by_id["PYSEC-2026-9999"]
    assert osv_f.source == "osv"
    assert osv_f.component == "AioHttp"
    assert osv_f.installed_version == "3.13.5"
    assert osv_f.patched_version == "3.14.4"
    assert osv_f.severity == "high"
    assert osv_f.parent_package == ""
    assert "3.14.4" in osv_f.hint

    patched_components = [
        audit.InstalledComponent(
            name="libmongocrypt",
            version="1.21.2",
            kind="native",
            parent_package="pymongocrypt",
        ),
        audit.InstalledComponent(
            name="aiohttp",
            version="3.14.4",
            kind="python",
        ),
    ]
    assert audit.evaluate_advisories(patched_components, advisories) == []


def test_cli_offline_mode_combines_ghsa_and_osv_and_reports_errors(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ghsa_file = tmp_path / "ghsa.json"
    ghsa_file.write_text(
        json.dumps(
            {
                "libmongocrypt": [
                    {
                        "ghsa_id": "GHSA-2xqv-j3jp-fg52",
                        "severity": "medium",
                        "summary": "libmongocrypt bug",
                        "vulnerabilities": [
                            {
                                "package": {"name": "libmongocrypt"},
                                "vulnerable_version_range": ">= 1.0.0, < 1.21.2",
                                "patched_versions": "1.21.2",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    osv_file = tmp_path / "osv.json"
    osv_file.write_text(
        json.dumps(
            {
                "aiohttp": {
                    "vulns": [
                        {
                            "id": "PYSEC-2026-9999",
                            "summary": "aiohttp bug",
                            "database_specific": {"severity": "HIGH"},
                            "affected": [
                                {
                                    "package": {
                                        "name": "aiohttp",
                                        "ecosystem": "PyPI",
                                    },
                                    "ranges": [
                                        {
                                            "type": "ECOSYSTEM",
                                            "events": [
                                                {"introduced": "3.0.0"},
                                                {"fixed": "3.14.4"},
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    vuln_comp = tmp_path / "vuln_components.json"
    vuln_comp.write_text(
        json.dumps(
            [
                {
                    "name": "libmongocrypt",
                    "version": "1.21.1",
                    "kind": "native",
                    "parent_package": "pymongocrypt",
                },
                {
                    "name": "aiohttp",
                    "version": "3.13.5",
                    "kind": "python",
                },
            ]
        ),
        encoding="utf-8",
    )
    rc = audit.main(
        [
            "--components-json",
            str(vuln_comp),
            "--offline-ghsa",
            str(ghsa_file),
            "--offline-osv",
            str(osv_file),
            "--json",
        ]
    )
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    found_ids = {item["advisory_id"] for item in report["findings"]}
    assert found_ids == {"GHSA-2xqv-j3jp-fg52", "PYSEC-2026-9999"}

    wheel = tmp_path / "pymongocrypt-1.21.3-py3-none-manylinux.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pymongocrypt/libmongocrypt.so.1.21.1", b"\x7fELF")
    rc_wheel = audit.main(
        [
            "--wheel",
            str(wheel),
            "--offline-ghsa",
            str(ghsa_file),
            "--offline-osv",
            str(osv_file),
            "--json",
        ]
    )
    assert rc_wheel == 1
    wheel_report = json.loads(capsys.readouterr().out)
    assert wheel_report["findings"][0]["advisory_id"] == "GHSA-2xqv-j3jp-fg52"

    safe_comp = tmp_path / "safe_components.json"
    safe_comp.write_text(
        json.dumps(
            [
                {
                    "name": "libmongocrypt",
                    "version": "1.21.2",
                    "kind": "native",
                    "parent_package": "pymongocrypt",
                },
                {
                    "name": "aiohttp",
                    "version": "3.14.4",
                    "kind": "python",
                },
            ]
        ),
        encoding="utf-8",
    )
    rc_ok = audit.main(
        [
            "--components-json",
            str(safe_comp),
            "--offline-ghsa",
            str(ghsa_file),
            "--offline-osv",
            str(osv_file),
            "--json",
        ]
    )
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["findings"] == []

    rc_err = audit.main(["--components-json", str(tmp_path / "missing.json")])
    assert rc_err == 2
    err_text = capsys.readouterr().err
    assert "missing.json" in err_text
    assert "hint" in err_text.lower()

    # Plain-text (non-JSON) output + unpatched advisory hint
    unpatched_ghsa = tmp_path / "unpatched.json"
    unpatched_ghsa.write_text(
        json.dumps(
            {
                "libmongocrypt": [
                    {
                        "ghsa_id": "GHSA-0000-0000-0001",
                        "severity": "low",
                        "summary": "unpatched issue",
                        "vulnerabilities": [
                            {
                                "package": {"name": "libmongocrypt"},
                                "vulnerable_version_range": ">= 1.0.0",
                                "patched_versions": None,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    rc_txt = audit.main(
        [
            "--components-json",
            str(vuln_comp),
            "--offline-ghsa",
            str(unpatched_ghsa),
        ]
    )
    assert rc_txt == 1
    txt_out = capsys.readouterr().out
    assert "GHSA-0000-0000-0001" in txt_out
    assert "no patched version" in txt_out

    # Corrupt wheel and malformed JSON inputs exit 2 with hints
    bad_whl = tmp_path / "bad.whl"
    bad_whl.write_bytes(b"not-a-zip")
    assert audit.main(["--wheel", str(bad_whl)]) == 2
    assert "hint" in capsys.readouterr().err.lower()

    assert audit.main(["--wheel", str(tmp_path / "no_such.whl")]) == 2
    assert "hint" in capsys.readouterr().err.lower()

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{broken", encoding="utf-8")
    assert audit.main(["--components-json", str(bad_json)]) == 2
    assert "hint" in capsys.readouterr().err.lower()

    not_list = tmp_path / "not_list.json"
    not_list.write_text("{}", encoding="utf-8")
    assert audit.main(["--components-json", str(not_list)]) == 2
    assert "hint" in capsys.readouterr().err.lower()

    not_dict = tmp_path / "not_dict.json"
    not_dict.write_text("[]", encoding="utf-8")
    assert (
        audit.main(
            [
                "--components-json",
                str(safe_comp),
                "--offline-ghsa",
                str(not_dict),
            ]
        )
        == 2
    )
    assert "hint" in capsys.readouterr().err.lower()
    assert (
        audit.main(
            [
                "--components-json",
                str(safe_comp),
                "--offline-osv",
                str(not_dict),
            ]
        )
        == 2
    )
    assert "hint" in capsys.readouterr().err.lower()


def test_a_bundled_library_that_cannot_be_probed_is_an_error_not_a_green_run(
    audit: Any,
) -> None:
    spec = audit.BundledNativeSpec(
        python_package="missing",
        native_name="libmissing",
        github_repo="org/missing",
        probe=lambda: None,
    )
    with pytest.raises(audit.AdvisoryAuditError, match="libmissing") as caught:
        audit.discover_bundled_native_libs([spec])
    assert "Hint:" in str(caught.value)


def test_one_library_that_cannot_be_probed_fails_the_whole_discovery(
    audit: Any,
) -> None:
    good = audit.BundledNativeSpec(
        python_package="good",
        native_name="libgood",
        github_repo="org/good",
        probe=lambda: "1.2.3",
    )
    gone = audit.BundledNativeSpec(
        python_package="gone",
        native_name="libgone",
        github_repo="org/gone",
        probe=lambda: None,
    )
    with pytest.raises(audit.AdvisoryAuditError, match="libgone"):
        audit.discover_bundled_native_libs([good, gone])


def test_a_component_without_a_version_is_an_error_when_an_advisory_names_it(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wheel = tmp_path / "fake-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pymongocrypt/libmongocrypt.so", b"\x7fELF")
    ghsa = tmp_path / "ghsa.json"
    ghsa.write_text(
        json.dumps(
            {
                "libmongocrypt": [
                    {
                        "ghsa_id": "GHSA-none-0001",
                        "severity": "high",
                        "summary": "bug",
                        "vulnerabilities": [
                            {
                                "package": {"name": "libmongocrypt"},
                                "vulnerable_version_range": "< 99.0.0",
                                "patched_versions": "99.0.0",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    code = audit.main(["--wheel", str(wheel), "--offline-ghsa", str(ghsa)])
    assert code != 0, "a library whose version is unknown must not pass"
    err = capsys.readouterr().err
    assert "libmongocrypt" in err
    assert "hint" in err.lower()


def test_the_hash_of_auditwheel_is_not_part_of_the_library_name(
    audit: Any, tmp_path: Path
) -> None:
    wheel = tmp_path / "fake-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("fake.libs/libssl-0f3a9c1d.so.3", b"\x7fELF")
    (item,) = audit.scan_wheel_native_libs(wheel)
    assert item.name == "libssl"
    assert item.version == "3"


def test_an_osv_entry_that_lists_versions_and_no_ranges_is_matched(
    audit: Any,
) -> None:
    payload = {
        "vulns": [
            {
                "id": "OSV-LIST-1",
                "summary": "listed versions",
                "affected": [
                    {
                        "package": {"name": "libfoo", "ecosystem": "PyPI"},
                        "versions": ["1.12.0"],
                    }
                ],
            }
        ]
    }
    advisories = audit.parse_osv_advisories(payload, component="libfoo")
    component = audit.InstalledComponent(name="libfoo", version="1.12.0")
    findings = audit.evaluate_advisories([component], advisories)
    assert [f.advisory_id for f in findings] == ["OSV-LIST-1"]


class _PagedAdvisories(BaseHTTPRequestHandler):
    """Serves `pages` (set on the class before the server starts): page n is
    asked with `page=n`; a Link header with rel="next" names the next page."""

    pages: list[list[dict[str, Any]]] = []
    link_on_first: bool = True

    def do_GET(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        number = int(query.get("page", ["1"])[0])
        body = self.pages[number - 1]
        data = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if number < len(self.pages) and (number > 1 or self.link_on_first):
            base = f"http://{self.headers['Host']}"
            url = f"{base}/repos/o/r/security-advisories?per_page=100&page={number + 1}"
            self.send_header("Link", f'<{url}>; rel="next"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.mark.parametrize("count", [1, 2, 3, 50])
def test_every_page_of_the_advisories_of_a_repository_is_read(
    audit: Any, count: int
) -> None:
    # a subclass per test: the class attributes carry the pages to the handler,
    # which the server builds itself for every request
    handler = type(
        "Handler",
        (_PagedAdvisories,),
        {
            "pages": [
                [{"ghsa_id": f"GHSA-page-{n}"}] for n in range(1, count + 1)
            ]
        },
    )
    server = HTTPServer((LOCALHOST, FREE_PORT), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://{LOCALHOST}:{server.server_address[1]}"
        data = audit.fetch_ghsa_repo_advisories("o/r", api_base=base)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert [x["ghsa_id"] for x in data] == [
        f"GHSA-page-{n}" for n in range(1, count + 1)
    ]


def test_a_second_page_that_the_first_does_not_announce_is_not_read(
    audit: Any,
) -> None:
    # a subclass per test: the class attributes carry the pages to the handler,
    # which the server builds itself for every request
    handler = type(
        "Handler",
        (_PagedAdvisories,),
        {
            "pages": [[{"ghsa_id": "GHSA-a"}], [{"ghsa_id": "GHSA-b"}]],
            "link_on_first": False,
        },
    )
    server = HTTPServer((LOCALHOST, FREE_PORT), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://{LOCALHOST}:{server.server_address[1]}"
        data = audit.fetch_ghsa_repo_advisories("o/r", api_base=base)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert [x["ghsa_id"] for x in data] == ["GHSA-a"]


def test_an_osv_entry_without_an_id_gives_no_advisory(audit: Any) -> None:
    payload = {
        "vulns": [
            {
                "summary": "no id",
                "affected": [
                    {"package": {"name": "libfoo"}, "versions": ["1.12.0"]}
                ],
            }
        ]
    }
    assert audit.parse_osv_advisories(payload, component="libfoo") == []


class _FixedLink(BaseHTTPRequestHandler):
    """Answers every request with an empty list and the Link header `link`
    (class attribute; `{base}` is the address of this server)."""

    link: str = ""

    def do_GET(self) -> None:
        base = f"http://{self.headers['Host']}"
        data = b"[]"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Link", self.link.format(base=base))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        return


def _fetch_with_link(audit: Any, link: str) -> None:
    # a subclass per test: the class attribute carries the header
    handler = type("Handler", (_FixedLink,), {"link": link})
    server = HTTPServer((LOCALHOST, FREE_PORT), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://{LOCALHOST}:{server.server_address[1]}"
        audit.fetch_ghsa_repo_advisories("o/r", api_base=base)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    "link",
    [
        '<https://api.github.com.evil/repos/o/r/security-advisories>; rel="next"',
        '<http://other.example/repos/o/r/security-advisories>; rel="next"',
        '<{base}@evil.example/repos/o/r/security-advisories>; rel="next"',
    ],
)
def test_a_next_page_on_another_host_is_refused_with_a_hint(
    audit: Any, link: str
) -> None:
    with pytest.raises(audit.AdvisoryAuditError, match="not on") as caught:
        _fetch_with_link(audit, link)
    assert "Hint:" in str(caught.value)


def test_a_server_that_announces_pages_for_ever_is_stopped_with_a_hint(
    audit: Any,
) -> None:
    link = '<{base}/repos/o/r/security-advisories?per_page=100>; rel="next"'
    with pytest.raises(audit.AdvisoryAuditError, match="More than") as caught:
        _fetch_with_link(audit, link)
    assert str(audit.MAX_GHSA_PAGES) in str(caught.value)
    assert "Hint:" in str(caught.value)


def test_the_extension_modules_of_a_wheel_are_not_bundled_libraries(
    audit: Any, tmp_path: Path
) -> None:
    wheel = tmp_path / "beanie_core-0.9.9-cp311-abi3-manylinux.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("beanie_core/__init__.py", b"")
        archive.writestr("beanie_core/_native.abi3.so", b"\x7fELF")
        archive.writestr(
            "beanie_core/_other.cpython-313-x86_64-linux-gnu.so", b"\x7fELF"
        )
        archive.writestr("beanie_core.libs/libssl.so.3.4.0", b"\x7fELF")

    names = [item.name for item in audit.scan_wheel_native_libs(wheel)]
    assert names == ["libssl"]


def test_a_component_without_a_version_in_components_json_is_an_error(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    components = tmp_path / "components.json"
    components.write_text(
        json.dumps([{"name": "libwhatever", "version": ""}]),
        encoding="utf-8",
    )
    code = audit.main(["--components-json", str(components)])
    assert code == 2, "a component with no version must not pass"
    err = capsys.readouterr().err
    assert "libwhatever" in err
    assert "hint" in err.lower()


def test_a_component_with_no_version_key_is_an_error_with_a_hint(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    components = tmp_path / "components.json"
    components.write_text(json.dumps([{"name": "libnover"}]), encoding="utf-8")
    code = audit.main(["--components-json", str(components)])
    assert code == 2
    err = capsys.readouterr().err
    assert "libnover" in err
    assert "hint" in err.lower()


def test_a_component_with_a_null_version_is_an_error_with_a_hint(
    audit: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    components = tmp_path / "components.json"
    components.write_text(
        json.dumps([{"name": "libnull", "version": None}]), encoding="utf-8"
    )
    code = audit.main(["--components-json", str(components)])
    assert code == 2
    err = capsys.readouterr().err
    assert "libnull" in err
    assert "hint" in err.lower()
