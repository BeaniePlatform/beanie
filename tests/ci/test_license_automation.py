"""License and dependency automation across Python, npm, vendored assets,
pre-commit hooks, and CI (BEANI-1944).
"""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

pytestmark = pytest.mark.unit

ROOT = REPOSITORY
SCAN_SCRIPT = ROOT / "scripts" / "scan_licenses.py"
POLICY_FILE = ROOT / "scripts" / "licenses" / "license-policy.toml"
PRE_COMMIT = ROOT / ".pre-commit-config.yaml"
LICENSES_WORKFLOW = ROOT / ".github" / "workflows" / "licenses.yml"


@pytest.fixture(scope="module")
def scan() -> Any:
    with loaded_script("scan_licenses", SCAN_SCRIPT) as module:
        yield module


@pytest.fixture(scope="module")
def policy(scan: Any) -> Any:
    return scan.load_policy(POLICY_FILE)


def _write_npm_project(
    root: Path,
    *,
    deps: dict[str, str] | None = None,
    dev_deps: dict[str, str] | None = None,
    installed: dict[str, dict[str, Any]],
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"name": "sample-js", "private": True}
    if deps:
        manifest["dependencies"] = deps
    if dev_deps:
        manifest["devDependencies"] = dev_deps
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    for pkg_name, meta in installed.items():
        pkg_dir = root / "node_modules" / pkg_name
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "package.json").write_text(
            json.dumps(meta), encoding="utf-8"
        )
    return root


def test_npm_scan_classifies_deps_expressions_and_full_row_fields(
    scan: Any, policy: Any, tmp_path: Path
) -> None:
    project = _write_npm_project(
        tmp_path / "js",
        deps={
            "runtime-mit": "1.2.3",
            "dual-ok": "2.0.0",
            "compound-bad": "3.0.0",
        },
        dev_deps={
            "@scope/tool": "1.0.0",
            "copyleft-lib": "2.0.0",
            "agpl-lib": "1.0.0",
            "mystery-lib": "0.1.0",
        },
        installed={
            "runtime-mit": {
                "name": "runtime-mit",
                "version": "1.2.3",
                "license": "MIT",
            },
            "dual-ok": {
                "name": "dual-ok",
                "version": "2.0.0",
                "license": "MIT OR Apache-2.0",
            },
            "compound-bad": {
                "name": "compound-bad",
                "version": "3.0.0",
                "license": "MIT AND GPL-3.0-only",
            },
            "@scope/tool": {
                "name": "@scope/tool",
                "version": "1.0.0",
                "license": "Apache-2.0",
            },
            "copyleft-lib": {
                "name": "copyleft-lib",
                "version": "2.0.0",
                "license": "GPL-3.0-only",
            },
            "agpl-lib": {
                "name": "agpl-lib",
                "version": "1.0.0",
                "license": "AGPL-3.0-only",
            },
            "mystery-lib": {"name": "mystery-lib", "version": "0.1.0"},
        },
    )

    runtime_rows = {
        r.name: r for r in scan.check_npm(project, policy, profile="runtime")
    }
    assert runtime_rows["runtime-mit"].version == "1.2.3"
    assert runtime_rows["runtime-mit"].license == "MIT"
    assert runtime_rows["runtime-mit"].source == "npm"
    assert runtime_rows["runtime-mit"].status == "ok"
    assert runtime_rows["runtime-mit"].reason == ""

    assert runtime_rows["dual-ok"].status == "ok"
    assert runtime_rows["compound-bad"].status == "fail"
    assert "deny" in runtime_rows["compound-bad"].reason.lower()
    assert runtime_rows["@scope/tool"].status == "ok"
    assert runtime_rows["copyleft-lib"].status == "fail"
    assert runtime_rows["agpl-lib"].status == "fail"
    assert runtime_rows["mystery-lib"].status == "fail"
    assert runtime_rows["mystery-lib"].license == "UNKNOWN"
    assert runtime_rows["mystery-lib"].reason != ""

    tools_rows = {
        r.name: r for r in scan.check_npm(project, policy, profile="tools")
    }
    assert tools_rows["copyleft-lib"].status == "warn"
    assert tools_rows["agpl-lib"].status == "fail"


def test_npm_scan_rejects_malformed_json_with_license_scan_error(
    scan: Any, policy: Any, tmp_path: Path
) -> None:
    bad = tmp_path / "malformed"
    bad.mkdir()
    (bad / "package.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match=r"package\.json"):
        scan.check_npm(bad, policy, profile="tools")

    not_obj = tmp_path / "not_obj"
    not_obj.mkdir()
    (not_obj / "package.json").write_text("[]", encoding="utf-8")
    with pytest.raises(scan.LicenseScanError, match="JSON object"):
        scan.check_npm(not_obj, policy, profile="tools")

    legacy_lic = _write_npm_project(
        tmp_path / "legacy",
        deps={"old-pkg": "1.0.0"},
        installed={
            "old-pkg": {
                "name": "old-pkg",
                "version": "1.0.0",
                "license": {"type": "MIT"},
            }
        },
    )
    rows = scan.check_npm(legacy_lic, policy, profile="runtime")
    assert rows[0].license == "MIT"
    assert rows[0].status == "ok"

    v1_lock = tmp_path / "v1_lock"
    v1_lock.mkdir()
    (v1_lock / "package.json").write_text(
        json.dumps({"name": "v1", "dependencies": {"pkg-a": "1.0.0"}}),
        encoding="utf-8",
    )
    (v1_lock / "package-lock.json").write_text(
        json.dumps({"name": "v1", "lockfileVersion": 1}), encoding="utf-8"
    )
    v1_rows = scan.check_npm(v1_lock, policy, profile="runtime")
    assert v1_rows[0].license == "UNKNOWN"
    assert v1_rows[0].status == "fail"


def test_npm_scan_reads_package_lock_and_real_repo_js_manifests(
    scan: Any, policy: Any, tmp_path: Path
) -> None:
    project = tmp_path / "lock_only"
    project.mkdir()
    (project / "package.json").write_text(
        json.dumps(
            {"name": "lock-only", "devDependencies": {"terser": "5.36.0"}}
        ),
        encoding="utf-8",
    )
    (project / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "lock-only",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "lock-only"},
                    "node_modules/terser": {
                        "version": "5.36.0",
                        "license": "BSD-2-Clause",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    rows = {
        r.name: r for r in scan.check_npm(project, policy, profile="tools")
    }
    assert rows["terser"].status == "ok"
    assert rows["terser"].version == "5.36.0"
    assert rows["terser"].license == "BSD-2-Clause"
    assert rows["terser"].source == "npm"

    for js_dir in (ROOT / "tests/admin/js", ROOT / "tests/charts/js"):
        real_rows = scan.check_npm(js_dir, policy, profile="tools")
        assert real_rows, f"Expected npm rows from {js_dir}"
        failed = [r for r in real_rows if r.status == "fail"]
        assert failed == [], f"Unexpected failures in {js_dir}: {failed}"


def test_cli_npm_flag_exit_codes_output_and_error_hints(
    scan: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean_dir = _write_npm_project(
        tmp_path / "clean",
        dev_deps={"jsdom": "24.1.2"},
        installed={
            "jsdom": {"name": "jsdom", "version": "24.1.2", "license": "MIT"},
        },
    )
    report_path = tmp_path / "npm-report.json"
    rc = scan.main(
        [
            "--npm",
            str(clean_dir),
            "--profile",
            "tools",
            "--report-json",
            str(report_path),
        ]
    )
    assert rc == 0
    report = json.loads(report_path.read_text("utf-8"))
    assert report["packages"][0]["name"] == "jsdom"
    assert report["packages"][0]["status"] == "ok"
    capsys.readouterr()

    bad_dir = _write_npm_project(
        tmp_path / "bad",
        dev_deps={"agpl-lib": "1.0.0"},
        installed={
            "agpl-lib": {
                "name": "agpl-lib",
                "version": "1.0.0",
                "license": "AGPL-3.0-only",
            },
        },
    )
    assert scan.main(["--npm", str(bad_dir), "--profile", "tools"]) == 1
    out_fail = capsys.readouterr().out
    assert "fail: agpl-lib" in out_fail
    assert "AGPL-3.0-only" in out_fail

    missing = tmp_path / "missing"
    assert scan.main(["--npm", str(missing), "--profile", "tools"]) == 2
    err_text = capsys.readouterr().err
    assert "error:" in err_text
    assert "missing" in err_text
    assert "hint:" in err_text.lower()


def test_pre_commit_has_active_local_vendored_license_hook() -> None:
    config = yaml.safe_load(PRE_COMMIT.read_text("utf-8"))
    local_hooks = [
        hook
        for repo in config["repos"]
        if repo["repo"] == "local"
        for hook in repo["hooks"]
    ]
    matching = [
        hook
        for hook in local_hooks
        if "scripts/scan_licenses.py" in hook.get("entry", "")
        and "--only-vendored" in hook.get("entry", "")
    ]
    assert len(matching) == 1
    hook = matching[0]
    assert hook.get("language") == "system"
    assert hook.get("pass_filenames") is False
    assert hook.get("always_run") is True
    assert {"pre-commit", "pre-push"} <= set(hook.get("stages", []))


def test_licenses_workflow_triggers_and_scans_npm_manifests() -> None:
    flow = yaml.safe_load(LICENSES_WORKFLOW.read_text("utf-8"))
    triggers = flow["on"] if "on" in flow else flow[True]
    paths = triggers["pull_request"]["paths"]
    assert "tests/**/package.json" in paths
    assert "scripts/licenses/license-baseline.toml" in paths

    npm_steps = [
        (job, step)
        for job in flow["jobs"].values()
        for step in job.get("steps", [])
        if "scripts/scan_licenses.py" in str(step.get("run", ""))
        and "--npm" in str(step.get("run", ""))
    ]
    assert npm_steps, "licenses.yml must run scripts/scan_licenses.py --npm"
    combined_cmds = "\n".join(
        str(step.get("run", "")) for _, step in npm_steps
    )
    assert "tests/admin/js" in combined_cmds
    assert "tests/charts/js" in combined_cmds
    for job, step in npm_steps:
        assert "continue-on-error" not in job
        assert "continue-on-error" not in step
