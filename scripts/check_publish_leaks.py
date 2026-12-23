"""Verify that nothing unintended leaks into published Beanie artifacts.

Checks:
- Built `beanie` wheel and sdist archives (no secrets, internal dirs,
  unrecorded vendored assets, or foreign packages).
- Wheel `METADATA` `Requires-Dist` headers (no test/tool-only packages such as
  `dramatiq` reachable from core or runtime extras).
- Built `beanie-core` wheels and `rust/python` source layout.
- Container image lock files and Dockerfiles under `images/`.
- `docs/` and `examples/` trees (no secrets, internal dirs, or copied/imported
  test/tool-only packages).

Exit codes:
- 0: clean
- 1: one or more leaks found
- 2: invalid arguments or unreadable input
"""

import argparse
import ast
import fnmatch
import importlib.util
import re
import sys
import tarfile
import tomllib
import zipfile
from collections.abc import Sequence
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent


def _load_scan_licenses() -> Any:
    script = Path(__file__).resolve().with_name("scan_licenses.py")
    spec = importlib.util.spec_from_file_location(
        "_beanie_scan_licenses", script
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_SCAN_LICENSES = _load_scan_licenses()
NOT_LISTED_SUFFIXES: frozenset[str] = frozenset(
    _SCAN_LICENSES.NOT_LISTED_SUFFIXES
)
TOOLS_EXTRAS = frozenset({"test", "doc", "ci"})
# Kinds of file that hold a secret, matched on the name (lower case) of every
# member of an archive. A name that only says "this is an example" is not one.
FORBIDDEN_NAME_PATTERNS = (
    ".pypirc",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    ".npmrc",
    "beanie.toml",
)
EXAMPLE_SUFFIXES = (".example", ".sample", ".template")
# `credentials.json` and the like; never a module or a page about them
CREDENTIAL_DATA_SUFFIXES = frozenset(
    {"", ".json", ".yaml", ".yml", ".txt", ".ini", ".cfg", ".toml"}
)
FORBIDDEN_SEGMENTS = frozenset(
    {
        ".worktrees",
        "tests",
        "beanie-wiki",
        "planning",
        "audit",
        "node_modules",
        ".git",
        "__pycache__",
    }
)
ALLOWED_SDIST_TOP_LEVEL = frozenset(
    {
        "beanie",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "NOTICE",
        "PKG-INFO",
        ".gitignore",
    }
)
EXAMPLE_APP_PACKAGES = frozenset({"pydantic-settings"})
EXTRA_MARKER_RE = re.compile(r"""extra\s*==\s*['"]([^'"]+)['"]""")
DOCKER_FORBIDDEN_RE = re.compile(
    r"(?:^|[\s/'\"])(\.pypirc|\.env|\.worktrees|beanie-wiki|tests/|\[(?:test|doc|ci)\])"
)
LOCK_PIN_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*(?:==|>=|<=|~=|!=|<|>)")


class PublishLeakError(Exception):
    """Raised when an input archive or manifest cannot be read."""


def _load_project_table(root: Path) -> dict[str, Any]:
    """Read `[project]` from `root/pyproject.toml`, falling back to repo root."""
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        pyproject_path = ROOT / "pyproject.toml"
    return tomllib.loads(pyproject_path.read_text(encoding="utf-8"))["project"]


def _derive_tool_only_packages(root: Path) -> set[str]:
    """Derive packages that belong only to test/doc/ci extras or test-only
    license exceptions, using pyproject.toml and
    scripts/licenses/license-exceptions.toml as the single source of truth."""
    project = _load_project_table(root)
    runtime_names: set[str] = set()
    tool_names: set[str] = set()
    for text in project.get("dependencies", []):
        runtime_names.add(canonicalize_name(Requirement(text).name))
    for extra, texts in project.get("optional-dependencies", {}).items():
        target = tool_names if extra in TOOLS_EXTRAS else runtime_names
        for text in texts:
            target.add(canonicalize_name(Requirement(text).name))
    tool_only = tool_names - runtime_names

    exceptions_path = root / "scripts" / "licenses" / "license-exceptions.toml"
    if exceptions_path.is_file():
        data = tomllib.loads(exceptions_path.read_text(encoding="utf-8"))
        for entry in data.get("exception", []):
            where = str(entry.get("where", "")).lower()
            pkg = str(entry.get("package", "")).strip()
            if pkg and ("test" in where or "tool" in where):
                norm = canonicalize_name(pkg)
                if norm not in runtime_names:
                    tool_only.add(norm)
    return tool_only


def _runtime_extras(root: Path) -> set[str]:
    project = _load_project_table(root)
    return {
        extra
        for extra in project.get("optional-dependencies", {})
        if extra not in TOOLS_EXTRAS
    }


def _load_vendored_paths(root: Path) -> set[str]:
    record_path = root / "third_party" / "vendored.json"
    if not record_path.is_file():
        record_path = ROOT / "third_party" / "vendored.json"
    return {entry.path for entry in _SCAN_LICENSES.load_vendored(record_path)}


def _is_secret_name(name: str) -> bool:
    lower = name.lower()
    if lower.endswith(EXAMPLE_SUFFIXES):
        return False
    if any(fnmatch.fnmatchcase(lower, pat) for pat in FORBIDDEN_NAME_PATTERNS):
        return True
    suffix = PurePosixPath(lower).suffix
    return "credentials" in lower and suffix in CREDENTIAL_DATA_SUFFIXES


def _forbidden_member_reason(rel_path: str) -> str | None:
    clean = rel_path.strip("/")
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return None
    if any(_is_secret_name(part) for part in parts):
        return f"forbidden secret/config file in artifact: {clean}"
    for segment in parts:
        if segment in FORBIDDEN_SEGMENTS:
            suffix = "/" if segment == "tests" else ""
            return f"forbidden internal directory '{segment}{suffix}' in artifact: {clean}"
    return None


def _open_zip(path: Path) -> zipfile.ZipFile:
    if not path.is_file():
        raise PublishLeakError(
            f"Archive not found: {path}. "
            "Hint: pass an existing .whl file built by flit or maturin."
        )
    try:
        return zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PublishLeakError(
            f"Cannot read wheel archive {path}: {exc}. "
            "Hint: rebuild the wheel and verify it is a valid zip file."
        ) from exc


def _open_tar(path: Path) -> tarfile.TarFile:
    if not path.is_file():
        raise PublishLeakError(
            f"Source archive not found: {path}. "
            "Hint: pass an existing .tar.gz sdist built by flit."
        )
    try:
        return tarfile.open(path, "r:*")
    except (OSError, tarfile.TarError) as exc:
        raise PublishLeakError(
            f"Cannot read sdist archive {path}: {exc}. "
            "Hint: rebuild the sdist and verify it is a valid tar.gz file."
        ) from exc


def check_wheel_archive(wheel_path: Path, *, root: Path = ROOT) -> list[str]:
    """Verify every member of a built `beanie` wheel is allowed."""
    vendored = _load_vendored_paths(root)
    tool_only = _derive_tool_only_packages(root)
    problems: list[str] = []
    with _open_zip(wheel_path) as archive:
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            reason = _forbidden_member_reason(name)
            if reason is not None:
                problems.append(reason)
                continue
            top = name.split("/", 1)[0]
            if top.startswith("beanie-") and top.endswith(".dist-info"):
                continue
            if top != "beanie":
                problems.append(
                    f"unexpected top-level entry in beanie wheel: {name}"
                )
                continue
            parts = name.split("/")
            if len(parts) >= 2 and canonicalize_name(parts[1]) in tool_only:
                problems.append(
                    f"foreign/test-only package inside beanie wheel: {name}"
                )
                continue
            suffix = Path(name).suffix
            if suffix not in NOT_LISTED_SUFFIXES and name not in vendored:
                problems.append(
                    f"unrecorded non-code asset in beanie wheel: {name} "
                    "(add to third_party/vendored.json or remove)"
                )
    return problems


def _is_reachable_in_runtime(
    req: Requirement, runtime_extras: set[str]
) -> list[str]:
    """Return runtime scopes (e.g. 'core' or extra names) where `req` applies."""
    if req.marker is None:
        return ["core"]
    marker_text = str(req.marker)
    referenced_extras = set(EXTRA_MARKER_RE.findall(marker_text))
    candidate_extras = (runtime_extras | referenced_extras) - TOOLS_EXTRAS
    reachable: list[str] = []
    for py_ver in ("3.11", "3.14"):
        if req.marker.evaluate(
            {
                "extra": "",
                "python_version": py_ver,
                "python_full_version": f"{py_ver}.0",
            }
        ):
            reachable.append("core")
            break
    for extra in sorted(candidate_extras):
        for py_ver in ("3.11", "3.14"):
            if req.marker.evaluate(
                {
                    "extra": extra,
                    "python_version": py_ver,
                    "python_full_version": f"{py_ver}.0",
                }
            ):
                reachable.append(extra)
                break
    return reachable


def check_wheel_metadata(wheel_path: Path, *, root: Path = ROOT) -> list[str]:
    """Verify wheel METADATA `Requires-Dist` does not pull test/tool-only
    packages into core or published runtime extras."""
    tool_only = _derive_tool_only_packages(root)
    runtime_extras = _runtime_extras(root)
    problems: list[str] = []
    with _open_zip(wheel_path) as archive:
        meta_paths = [
            n for n in archive.namelist() if n.endswith(".dist-info/METADATA")
        ]
        if not meta_paths:
            raise PublishLeakError(
                f"Wheel {wheel_path} has no .dist-info/METADATA. "
                "Hint: rebuild the wheel with flit_core."
            )
        metadata = BytesParser().parsebytes(archive.read(meta_paths[0]))
    for raw in metadata.get_all("Requires-Dist") or []:
        req = Requirement(raw)
        norm = canonicalize_name(req.name)
        if norm not in tool_only:
            continue
        scopes = _is_reachable_in_runtime(req, runtime_extras)
        if scopes:
            problems.append(
                f"test/tool-only dependency '{req.name}' leaks into runtime "
                f"scopes {scopes}: {raw}"
            )
    return problems


def check_sdist_archive(sdist_path: Path, *, root: Path = ROOT) -> list[str]:
    """Verify every member of a built `beanie` sdist is allowed."""
    tool_only = _derive_tool_only_packages(root)
    problems: list[str] = []
    with _open_tar(sdist_path) as archive:
        for member in archive.getmembers():
            if member.isdir():
                continue
            parts = member.name.strip("/").split("/", 1)
            rel = parts[1] if len(parts) == 2 else parts[0]
            reason = _forbidden_member_reason(rel)
            if reason is not None:
                problems.append(reason)
                continue
            top = rel.split("/", 1)[0]
            if canonicalize_name(top) in tool_only:
                problems.append(
                    f"foreign/test-only package in beanie sdist: {rel}"
                )
                continue
            if top not in ALLOWED_SDIST_TOP_LEVEL:
                problems.append(
                    f"unexpected top-level entry in beanie sdist: {rel}"
                )
    return problems


def check_core_wheel_archive(wheel_path: Path) -> list[str]:
    """Verify every member of a built `beanie-core` wheel is allowed."""
    problems: list[str] = []
    with _open_zip(wheel_path) as archive:
        for name in archive.namelist():
            if name.endswith("/"):
                continue
            reason = _forbidden_member_reason(name)
            if reason is not None:
                problems.append(reason)
                continue
            top = name.split("/", 1)[0]
            if top == "beanie_core" or (
                top.startswith("beanie_core-") and top.endswith(".dist-info")
            ):
                continue
            problems.append(
                f"unexpected top-level entry in beanie-core wheel: {name}"
            )
    return problems


def check_core_source(root: Path = ROOT) -> list[str]:
    """Verify `rust/python/` contains only `beanie_core/` and no leaks."""
    base = root / "rust" / "python"
    if not base.is_dir():
        return []
    problems: list[str] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(base).as_posix()
        reason = _forbidden_member_reason(rel)
        if reason is not None:
            problems.append(reason)
            continue
        top = rel.split("/", 1)[0]
        if top != "beanie_core":
            problems.append(
                f"unexpected entry in rust/python source tree: {rel}"
            )
    return problems


def _parse_lock_entries(
    lock_file: Path,
) -> list[tuple[str, int, list[str]]]:
    """Parse pinned packages and their `# via` parent names from a lockfile."""
    entries: list[tuple[str, int, list[str]]] = []
    current_pkg: str | None = None
    current_line = 0
    current_via: list[str] = []
    in_via = False
    for lineno, line in enumerate(
        lock_file.read_text(encoding="utf-8").splitlines(), start=1
    ):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# via"):
            in_via = True
            rest = stripped.removeprefix("# via").strip()
            if rest:
                current_via.append(rest.split()[0])
            continue
        if stripped.startswith("#"):
            if in_via:
                parent = stripped.lstrip("#").strip()
                if parent:
                    current_via.append(parent.split()[0])
            continue
        in_via = False
        match = LOCK_PIN_RE.match(stripped)
        if match:
            if current_pkg is not None:
                entries.append((current_pkg, current_line, current_via))
            current_pkg = canonicalize_name(match.group(1))
            current_line = lineno
            current_via = []
    if current_pkg is not None:
        entries.append((current_pkg, current_line, current_via))
    return entries


def check_images(root: Path = ROOT) -> list[str]:
    """Verify container image lock files and Dockerfiles contain no leaks."""
    images_dir = root / "images"
    if not images_dir.is_dir():
        return []
    tool_only = _derive_tool_only_packages(root)
    problems: list[str] = []
    for lock_file in sorted(images_dir.rglob("*.lock")):
        rel = lock_file.relative_to(root).as_posix()
        for pkg, lineno, via_parents in _parse_lock_entries(lock_file):
            if pkg not in tool_only:
                continue
            via_norms = [canonicalize_name(p) for p in via_parents]
            is_transitive_runtime = bool(via_norms) and all(
                p != "beanie" and p not in tool_only for p in via_norms
            )
            if not is_transitive_runtime:
                problems.append(
                    f"test/tool-only dependency '{pkg}' leaked into "
                    f"{rel}:{lineno}"
                )
    for dockerfile in sorted(images_dir.rglob("Dockerfile*")):
        if not dockerfile.is_file():
            continue
        rel = dockerfile.relative_to(root).as_posix()
        for lineno, line in enumerate(
            dockerfile.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            found = DOCKER_FORBIDDEN_RE.search(stripped)
            if found:
                problems.append(
                    f"forbidden reference '{found.group(1)}' in {rel}:{lineno}"
                )
    return problems


def _python_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".", 1)[0])
    return names


def check_docs_and_examples(root: Path = ROOT) -> list[str]:
    """Verify `docs/` and `examples/` contain no secrets, internal dirs,
    copied foreign packages, or Python files importing excluded packages."""
    excluded = _derive_tool_only_packages(root) - EXAMPLE_APP_PACKAGES
    problems: list[str] = []
    for folder_name in ("docs", "examples"):
        base = root / folder_name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            reason = _forbidden_member_reason(rel)
            if reason is not None:
                problems.append(reason)
                continue
            parts = path.relative_to(base).parts
            if len(parts) >= 2 and canonicalize_name(parts[0]) in excluded:
                problems.append(
                    f"copied test/tool-only package directory in {rel}"
                )
                continue
            if path.suffix == ".py":
                for mod in sorted(_python_imports(path)):
                    if canonicalize_name(mod) in excluded:
                        problems.append(
                            f"test/tool-only package '{mod}' imported in {rel}"
                        )
    return problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check published Beanie artifacts for unintended leaks."
    )
    parser.add_argument(
        "--wheel", action="append", type=Path, default=[], help="beanie wheel"
    )
    parser.add_argument(
        "--sdist", action="append", type=Path, default=[], help="beanie sdist"
    )
    parser.add_argument(
        "--core-wheel",
        action="append",
        type=Path,
        default=[],
        help="beanie-core wheel",
    )
    parser.add_argument(
        "--images",
        action="store_true",
        help="check images/ locks & Dockerfiles",
    )
    parser.add_argument(
        "--docs", action="store_true", help="check docs/ and examples/"
    )
    parser.add_argument(
        "--core-source", action="store_true", help="check rust/python/ tree"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="repository root holding pyproject.toml and third_party/",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not (
        args.wheel
        or args.sdist
        or args.core_wheel
        or args.images
        or args.docs
        or args.core_source
    ):
        parser.error(
            "pass at least one of --wheel, --sdist, --core-wheel, "
            "--images, --docs, --core-source"
        )
    problems: list[str] = []
    try:
        for wheel in args.wheel:
            problems.extend(check_wheel_archive(wheel, root=args.root))
            problems.extend(check_wheel_metadata(wheel, root=args.root))
        for sdist in args.sdist:
            problems.extend(check_sdist_archive(sdist, root=args.root))
        for core_wheel in args.core_wheel:
            problems.extend(check_core_wheel_archive(core_wheel))
        if args.core_source:
            problems.extend(check_core_source(args.root))
        if args.images:
            problems.extend(check_images(args.root))
        if args.docs:
            problems.extend(check_docs_and_examples(args.root))
    except (PublishLeakError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for item in problems:
        print(f"leak: {item}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
