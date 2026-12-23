"""Audit Python dependencies and bundled native libraries against both
GitHub Security Advisories (GHSA) and OSV.

Supports deterministic offline evaluation (`--offline-ghsa`, `--offline-osv`,
`--components-json`, `--wheel`) as well as live CI checks (`--check-installed`).

Exit codes:
- 0: no vulnerable components found
- 1: one or more vulnerable components found
- 2: invalid arguments, unreadable files, or malformed advisory data
"""

import argparse
import importlib
import json
import re
import sys
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

SO_VERSIONED_RE = re.compile(r"^(?P<name>.+)\.so\.(?P<ver>\d+(?:\.\d+)*)$")
DYLIB_VERSIONED_RE = re.compile(
    r"^(?P<name>.+?)\.(?P<ver>\d+(?:\.\d+)*)\.dylib$"
)
GHSA_SINGLE_EQ_RE = re.compile(r"(?<![<>=!~])=\s*")
COMPONENT_SEP_RE = re.compile(r"[-_.]+")
AUDITWHEEL_HASH_RE = re.compile(r"-[0-9a-f]{8}$")
# a Python extension module (`_native.abi3.so`, `x.cpython-313-....so`)
EXTENSION_MODULE_RE = re.compile(r"\.(?:abi3|cpython-[^.]+|pypy[^.]*)\.so$")
LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
DEFAULT_GHSA_API_BASE = "https://api.github.com"
# 50 pages of 100 advisories: far more than any repository has; a server that
# announces more pages than this is looping or hostile.
MAX_GHSA_PAGES = 50


class AdvisoryAuditError(Exception):
    """Raised when advisory data, version specifiers, or inputs are invalid."""


@dataclass(frozen=True)
class BundledNativeSpec:
    python_package: str
    native_name: str
    github_repo: str
    probe: Callable[[], str | None]


@dataclass(frozen=True)
class InstalledComponent:
    name: str
    version: str
    kind: str = "python"
    parent_package: str = ""


@dataclass(frozen=True)
class Advisory:
    advisory_id: str
    source: str
    component: str
    severity: str
    vulnerable_range: str
    patched_version: str
    summary: str


@dataclass(frozen=True)
class AuditFinding:
    advisory_id: str
    source: str
    component: str
    installed_version: str
    patched_version: str
    severity: str
    parent_package: str
    summary: str
    hint: str


def _norm_component(name: str) -> str:
    return COMPONENT_SEP_RE.sub("", canonicalize_name(name))


def _probe_pymongocrypt(module_name: str = "pymongocrypt") -> str | None:
    try:
        mod = importlib.import_module(module_name)
    except ImportError:
        return None
    fn = getattr(mod, "libmongocrypt_version", None)
    if callable(fn):
        return str(fn())
    return None


BUNDLED_NATIVE_SPECS: tuple[BundledNativeSpec, ...] = (
    BundledNativeSpec(
        python_package="pymongocrypt",
        native_name="libmongocrypt",
        github_repo="mongodb/libmongocrypt",
        probe=_probe_pymongocrypt,
    ),
)


def version_is_vulnerable(version: str, vulnerable_range: str) -> bool:
    """Check whether `version` falls inside a GHSA/OSV specifier range."""
    cleaned_range = vulnerable_range.strip()
    if not cleaned_range:
        raise AdvisoryAuditError(
            "Empty vulnerable version specifier. "
            "Hint: provide a PEP 440 range such as '>= 1.0.0, < 1.21.2'."
        )
    try:
        parsed_ver = Version(version.strip())
    except InvalidVersion as exc:
        raise AdvisoryAuditError(
            f"Invalid component version {version!r}. "
            "Hint: pass a PEP 440 version string such as '1.21.1'."
        ) from exc
    normalized_spec = GHSA_SINGLE_EQ_RE.sub("== ", cleaned_range)
    try:
        spec = SpecifierSet(normalized_spec)
    except InvalidSpecifier as exc:
        raise AdvisoryAuditError(
            f"Invalid version specifier {vulnerable_range!r}. "
            "Hint: use PEP 440 operators such as '>= 1.0.0, < 1.21.2'."
        ) from exc
    return parsed_ver in spec


def parse_ghsa_advisories(
    payload: Sequence[dict[str, Any]],
    *,
    default_component: str = "",
) -> list[Advisory]:
    """Parse GitHub repository/global security advisories JSON."""
    found: list[Advisory] = []
    for entry in payload:
        if entry.get("withdrawn_at"):
            continue
        advisory_id = str(entry.get("ghsa_id") or "")
        severity = str(entry.get("severity") or "unknown")
        summary = str(entry.get("summary") or "")
        for vuln in entry.get("vulnerabilities") or []:
            pkg = vuln.get("package") or {}
            component = str(pkg.get("name") or default_component)
            vuln_range = str(
                vuln.get("vulnerable_version_range") or ""
            ).strip()
            patched = str(vuln.get("patched_versions") or "").strip()
            if advisory_id and component and vuln_range:
                found.append(
                    Advisory(
                        advisory_id=advisory_id,
                        source="ghsa",
                        component=component,
                        severity=severity,
                        vulnerable_range=vuln_range,
                        patched_version=patched,
                        summary=summary,
                    )
                )
    return found


def _osv_range_intervals(
    events: Sequence[dict[str, Any]],
) -> list[tuple[str, str]]:
    """Split an OSV `ranges[].events` list into one `(specifier, patched)`
    pair per `introduced` interval."""
    intervals: list[tuple[str, str]] = []
    introduced: str | None = None
    for event in events:
        if "introduced" in event:
            if introduced is not None:
                intervals.append((f">= {introduced}", ""))
            introduced = str(event["introduced"])
        if "fixed" in event:
            patched = str(event["fixed"])
            spec = (
                f">= {introduced}, < {patched}"
                if introduced is not None
                else f"< {patched}"
            )
            intervals.append((spec, patched))
            introduced = None
        if "last_affected" in event:
            last = str(event["last_affected"])
            spec = (
                f">= {introduced}, <= {last}"
                if introduced is not None
                else f"<= {last}"
            )
            intervals.append((spec, ""))
            introduced = None
    if introduced is not None:
        intervals.append((f">= {introduced}", ""))
    return intervals


def parse_osv_advisories(
    payload: dict[str, Any],
    *,
    component: str,
) -> list[Advisory]:
    """Parse an OSV `/v1/query` response JSON for `component`."""
    found: list[Advisory] = []
    for vuln in payload.get("vulns") or []:
        if vuln.get("withdrawn"):
            continue
        advisory_id = str(vuln.get("id") or "")
        summary = str(vuln.get("summary") or "")
        db_spec = vuln.get("database_specific") or {}
        severity = str(db_spec.get("severity") or "unknown")
        for affected in vuln.get("affected") or []:
            pkg = affected.get("package") or {}
            comp_name = str(pkg.get("name") or component)
            for listed in affected.get("versions") or []:
                if advisory_id and comp_name:
                    found.append(
                        Advisory(
                            advisory_id=advisory_id,
                            source="osv",
                            component=comp_name,
                            severity=severity,
                            vulnerable_range=f"= {listed}",
                            patched_version="",
                            summary=summary,
                        )
                    )
            for rng in affected.get("ranges") or []:
                for spec_str, patched in _osv_range_intervals(
                    rng.get("events") or []
                ):
                    if advisory_id and comp_name and spec_str:
                        found.append(
                            Advisory(
                                advisory_id=advisory_id,
                                source="osv",
                                component=comp_name,
                                severity=severity,
                                vulnerable_range=spec_str,
                                patched_version=patched,
                                summary=summary,
                            )
                        )
    return found


def scan_wheel_native_libs(wheel_path: Path) -> list[InstalledComponent]:
    """Inspect a wheel archive for bundled native shared libraries
    (`.so`, `.so.<ver>`, `.dylib`, `.dll`)."""
    if not wheel_path.is_file():
        raise AdvisoryAuditError(
            f"Wheel not found: {wheel_path}. "
            "Hint: pass an existing .whl file path."
        )
    components: list[InstalledComponent] = []
    try:
        archive = zipfile.ZipFile(wheel_path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise AdvisoryAuditError(
            f"Cannot read wheel {wheel_path}: {exc}. "
            "Hint: verify the file is a valid zip wheel."
        ) from exc
    with archive:
        for member in archive.namelist():
            if member.endswith("/"):
                continue
            parts = member.split("/")
            parent = parts[0].removesuffix(".libs") if len(parts) > 1 else ""
            filename = parts[-1]
            name = ""
            version = ""
            so_match = SO_VERSIONED_RE.match(filename)
            dylib_match = DYLIB_VERSIONED_RE.match(filename)
            if EXTENSION_MODULE_RE.search(filename):
                continue  # code of the package itself, not a bundled library
            if so_match:
                name = so_match.group("name")
                version = so_match.group("ver")
            elif filename.endswith(".so"):
                name = filename.removesuffix(".so")
            elif dylib_match:
                name = dylib_match.group("name")
                version = dylib_match.group("ver")
            elif filename.endswith(".dylib"):
                name = filename.removesuffix(".dylib")
            elif filename.endswith(".dll"):
                name = filename.removesuffix(".dll")
            if name:
                name = AUDITWHEEL_HASH_RE.sub("", name)
                components.append(
                    InstalledComponent(
                        name=name,
                        version=version,
                        kind="native",
                        parent_package=parent,
                    )
                )
    return components


def discover_bundled_native_libs(
    specs: Sequence[BundledNativeSpec] = BUNDLED_NATIVE_SPECS,
) -> list[InstalledComponent]:
    """Probe installed Python packages for bundled native library versions."""
    discovered: list[InstalledComponent] = []
    for spec in specs:
        ver = spec.probe()
        if ver is None:
            raise AdvisoryAuditError(
                f"Cannot read the version of {spec.native_name} from "
                f"{spec.python_package}. Hint: install {spec.python_package} "
                "(with its extra) before the audit, so that the library is "
                "checked and the run is not green by default."
            )
        discovered.append(
            InstalledComponent(
                name=spec.native_name,
                version=ver,
                kind="native",
                parent_package=spec.python_package,
            )
        )
    return discovered


def evaluate_advisories(
    components: Sequence[InstalledComponent],
    advisories: Sequence[Advisory],
) -> list[AuditFinding]:
    """Match installed components against GHSA and OSV advisories."""
    by_norm: dict[str, list[Advisory]] = {}
    for adv in advisories:
        by_norm.setdefault(_norm_component(adv.component), []).append(adv)
    findings: list[AuditFinding] = []
    for comp in components:
        known = by_norm.get(_norm_component(comp.name), ())
        if not comp.version and known:
            raise AdvisoryAuditError(
                f"The version of {comp.name} is unknown, so advisory "
                f"{known[0].advisory_id} cannot be checked. Hint: pass the "
                "version in --components-json, or use --check-installed."
            )
        for adv in known:
            if version_is_vulnerable(comp.version, adv.vulnerable_range):
                if adv.patched_version:
                    hint = (
                        f"Upgrade {comp.parent_package or comp.name} so "
                        f"{comp.name} is >= {adv.patched_version} "
                        f"({adv.advisory_id})."
                    )
                else:
                    hint = (
                        f"Review {adv.advisory_id} for {comp.name} "
                        f"{comp.version}: no patched version listed yet."
                    )
                findings.append(
                    AuditFinding(
                        advisory_id=adv.advisory_id,
                        source=adv.source,
                        component=comp.name,
                        installed_version=comp.version,
                        patched_version=adv.patched_version,
                        severity=adv.severity,
                        parent_package=comp.parent_package,
                        summary=adv.summary,
                        hint=hint,
                    )
                )
    return findings


def fetch_ghsa_repo_advisories(
    repo: str, *, api_base: str = DEFAULT_GHSA_API_BASE
) -> list[dict[str, Any]]:
    """Fetch published security advisories for a GitHub repository."""
    base = api_base.rstrip("/")
    url: str | None = f"{base}/repos/{repo}/security-advisories?per_page=100"
    collected: list[dict[str, Any]] = []
    pages = 0
    while url is not None:
        pages += 1
        if pages > MAX_GHSA_PAGES:
            raise AdvisoryAuditError(
                f"More than {MAX_GHSA_PAGES} pages of advisories for {repo}. "
                "Hint: check GitHub API status or use --offline-ghsa."
            )
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "beanie-supply-chain-audit",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            link = LINK_NEXT_RE.search(resp.headers.get("Link") or "")
        if not isinstance(data, list):
            raise AdvisoryAuditError(
                f"Unexpected GHSA response for {repo}. "
                "Hint: check GitHub API status or use --offline-ghsa."
            )
        collected.extend(data)
        url = link.group(1) if link else None
        if url is not None and not url.startswith(base + "/"):
            raise AdvisoryAuditError(
                f"The next page of {repo} is not on {base}. "
                "Hint: check GitHub API status or use --offline-ghsa."
            )
    return collected


def _load_json_file(path: Path, label: str) -> Any:
    if not path.is_file():
        raise AdvisoryAuditError(
            f"{label} file not found: {path}. "
            f"Hint: verify the path passed to --{label}."
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AdvisoryAuditError(
            f"Cannot parse {label} JSON {path}: {exc}. "
            "Hint: provide valid UTF-8 JSON."
        ) from exc


def _load_components(args: argparse.Namespace) -> list[InstalledComponent]:
    components: list[InstalledComponent] = []
    if args.components_json:
        raw = _load_json_file(args.components_json, "components-json")
        if not isinstance(raw, list):
            raise AdvisoryAuditError(
                "components-json must contain a JSON list. "
                "Hint: supply a list of {name, version, kind, parent_package}."
            )
        for item in raw:
            name = str(item["name"])
            version = item.get("version")
            if not isinstance(version, str) or not version.strip():
                raise AdvisoryAuditError(
                    f"The version of {name} is missing in components-json. "
                    "Hint: give every component a version string such as "
                    "'1.21.1'; a component without one cannot be checked."
                )
            components.append(
                InstalledComponent(
                    name=name,
                    version=version,
                    kind=str(item.get("kind", "python")),
                    parent_package=str(item.get("parent_package", "")),
                )
            )
    for wheel in args.wheel:
        components.extend(scan_wheel_native_libs(wheel))
    if args.check_installed:
        components.extend(discover_bundled_native_libs())
    return components


def _load_advisories(args: argparse.Namespace) -> list[Advisory]:
    advisories: list[Advisory] = []
    if args.offline_ghsa:
        ghsa_map = _load_json_file(args.offline_ghsa, "offline-ghsa")
        if not isinstance(ghsa_map, dict):
            raise AdvisoryAuditError(
                "offline-ghsa must be a JSON object mapping component -> list. "
                "Hint: key each list by component name."
            )
        for comp, entries in ghsa_map.items():
            advisories.extend(
                parse_ghsa_advisories(entries, default_component=comp)
            )
    elif args.check_installed:
        for spec in BUNDLED_NATIVE_SPECS:
            raw = fetch_ghsa_repo_advisories(
                spec.github_repo, api_base=args.ghsa_api_base
            )
            advisories.extend(
                parse_ghsa_advisories(raw, default_component=spec.native_name)
            )
    if args.offline_osv:
        osv_map = _load_json_file(args.offline_osv, "offline-osv")
        if not isinstance(osv_map, dict):
            raise AdvisoryAuditError(
                "offline-osv must be a JSON object mapping component -> OSV payload. "
                "Hint: key each OSV query object by component name."
            )
        for comp, payload in osv_map.items():
            advisories.extend(parse_osv_advisories(payload, component=comp))
    return advisories


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Audit Python and bundled native libraries against GHSA and OSV."
        )
    )
    parser.add_argument("--components-json", type=Path)
    parser.add_argument("--wheel", action="append", type=Path, default=[])
    parser.add_argument("--check-installed", action="store_true")
    parser.add_argument("--offline-ghsa", type=Path)
    parser.add_argument("--offline-osv", type=Path)
    parser.add_argument("--ghsa-api-base", default=DEFAULT_GHSA_API_BASE)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not (args.components_json or args.wheel or args.check_installed):
        parser.error(
            "pass at least one of --components-json, --wheel, --check-installed"
        )
    try:
        components = _load_components(args)
        advisories = _load_advisories(args)
        findings = evaluate_advisories(components, advisories)
    except (AdvisoryAuditError, OSError, KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(
            json.dumps(
                {
                    "components": [asdict(c) for c in components],
                    "findings": [asdict(f) for f in findings],
                },
                indent=2,
            )
        )
    else:
        for finding in findings:
            print(
                f"{finding.source.upper()} {finding.advisory_id} "
                f"[{finding.severity}] {finding.component} "
                f"{finding.installed_version}: {finding.hint}"
            )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
