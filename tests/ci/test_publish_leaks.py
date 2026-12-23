"""Nothing unintended leaks into published artifacts (BEANI-1954).

Verifies that built beanie wheel/sdist, beanie-core wheels and sources,
container image lock files / Dockerfiles, and docs/examples contain no
secrets, no internal directories, no foreign packages, and no test/tool-only
dependencies (such as dramatiq, per Decision 560 A) in runtime metadata.
"""

import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.support.process import REPOSITORY
from tests.support.process_state import loaded_script

pytestmark = pytest.mark.unit

ROOT = REPOSITORY
SCRIPT = ROOT / "scripts" / "check_publish_leaks.py"


@pytest.fixture(scope="module")
def checker() -> Any:
    with loaded_script("check_publish_leaks", SCRIPT) as module:
        yield module


@pytest.fixture(scope="module")
def built_artifacts(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, Path]:
    outdir = tmp_path_factory.mktemp("beanie_dist")
    wheel_res = subprocess.run(
        [sys.executable, "-m", "flit_core.wheel", "--outdir", str(outdir)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert wheel_res.returncode == 0, wheel_res.stderr
    sdist_res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; from flit_core.buildapi import build_sdist; "
                "build_sdist(sys.argv[1])"
            ),
            str(outdir),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert sdist_res.returncode == 0, sdist_res.stderr
    wheel = next(outdir.glob("beanie-*.whl"))
    sdist = next(outdir.glob("beanie-*.tar.gz"))
    return wheel, sdist


def _make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _make_tar_gz(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members.items():
            tmp = path.parent / "_member_tmp"
            tmp.write_bytes(content)
            archive.add(tmp, arcname=name)
            tmp.unlink()
    return path


def test_real_beanie_wheel_has_no_leaks(
    checker: Any, built_artifacts: tuple[Path, Path]
) -> None:
    wheel, _ = built_artifacts
    assert checker.check_wheel_archive(wheel, root=ROOT) == []


def test_real_beanie_sdist_has_no_leaks(
    checker: Any, built_artifacts: tuple[Path, Path]
) -> None:
    _, sdist = built_artifacts
    assert checker.check_sdist_archive(sdist, root=ROOT) == []


def test_real_beanie_wheel_metadata_excludes_test_and_tool_deps_from_runtime(
    checker: Any, built_artifacts: tuple[Path, Path]
) -> None:
    wheel, _ = built_artifacts
    assert checker.check_wheel_metadata(wheel, root=ROOT) == []


def test_real_core_source_images_and_docs_have_no_leaks(checker: Any) -> None:
    assert checker.check_core_source(ROOT) == []
    assert checker.check_images(ROOT) == []
    assert checker.check_docs_and_examples(ROOT) == []


@pytest.mark.parametrize(
    "leaked_path,expected_fragment",
    [
        ("dramatiq/__init__.py", "dramatiq"),
        ("beanie/dramatiq/__init__.py", "dramatiq"),
        (".pypirc", ".pypirc"),
        (".env", ".env"),
        ("beanie/.env", ".env"),
        ("tests/test_leak.py", "tests/"),
        ("beanie-wiki/Dev-Process.md", "beanie-wiki"),
        (".worktrees/agent/x.py", ".worktrees"),
        ("beanie/platform/admin/static/unrecorded.js", "unrecorded.js"),
    ],
)
def test_wheel_mutation_is_caught(
    checker: Any,
    tmp_path: Path,
    leaked_path: str,
    expected_fragment: str,
) -> None:
    wheel = _make_zip(
        tmp_path / "beanie-3.0.0-py3-none-any.whl",
        {
            "beanie/__init__.py": b'__version__ = "3.0.0"\n',
            "beanie-3.0.0.dist-info/METADATA": (
                b"Metadata-Version: 2.3\nName: beanie\nVersion: 3.0.0\n"
            ),
            leaked_path: b"leaked\n",
        },
    )
    problems = checker.check_wheel_archive(wheel, root=ROOT)
    assert problems, f"Expected leak {leaked_path!r} to fail"
    assert any(expected_fragment in p for p in problems), problems


@pytest.mark.parametrize(
    "metadata_line,should_fail",
    [
        ("Requires-Dist: dramatiq>=1.17", True),
        ('Requires-Dist: dramatiq>=1.17; extra == "admin"', True),
        (
            "Requires-Dist: hypothesis>=6.100; extra == 'admin' and python_version >= '3.11'",
            True,
        ),
        (
            'Requires-Dist: zensical>=0.1.1; extra == "mcp" or extra == "admin"',
            True,
        ),
        ('Requires-Dist: types-requests; extra == "cache-redis"', True),
        ('Requires-Dist: dramatiq>=1.17; extra == "test"', False),
        ('Requires-Dist: mkdocstrings>=0.29.0; extra == "doc"', False),
        ('Requires-Dist: mkdocstrings>=0.29.0; extra == "admin"', True),
        ('Requires-Dist: types-requests; extra == "ci"', False),
        ("Requires-Dist: pydantic>=2.7,<3.0", False),
    ],
)
def test_metadata_mutation_derives_tool_deps_and_handles_compound_markers(
    checker: Any,
    tmp_path: Path,
    metadata_line: str,
    should_fail: bool,
) -> None:
    metadata = (
        "Metadata-Version: 2.3\n"
        "Name: beanie\n"
        "Version: 3.0.0\n"
        f"{metadata_line}\n"
    ).encode()
    wheel = _make_zip(
        tmp_path / "beanie-3.0.0-py3-none-any.whl",
        {
            "beanie/__init__.py": b'__version__ = "3.0.0"\n',
            "beanie-3.0.0.dist-info/METADATA": metadata,
        },
    )
    problems = checker.check_wheel_metadata(wheel, root=ROOT)
    if should_fail:
        assert problems, f"Expected {metadata_line!r} to fail"
    else:
        assert problems == [], (
            f"Unexpected failure for {metadata_line!r}: {problems}"
        )


def test_metadata_mutation_honors_license_exceptions_test_only_entries(
    checker: Any, tmp_path: Path
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "beanie"\ndependencies = ["pydantic>=2.7"]\n'
        '[project.optional-dependencies]\ntest = ["pytest>=9.0"]\n',
        encoding="utf-8",
    )
    exceptions_dir = tmp_path / "scripts" / "licenses"
    exceptions_dir.mkdir(parents=True)
    (exceptions_dir / "license-exceptions.toml").write_text(
        '[[exception]]\npackage = "some-lgpl-tool"\n'
        'where = "test extra; imported by the tests only, not shipped"\n',
        encoding="utf-8",
    )
    wheel = _make_zip(
        tmp_path / "beanie-3.0.0-py3-none-any.whl",
        {
            "beanie/__init__.py": b'__version__ = "3.0.0"\n',
            "beanie-3.0.0.dist-info/METADATA": (
                b"Metadata-Version: 2.3\nName: beanie\nVersion: 3.0.0\n"
                b"Requires-Dist: some-lgpl-tool>=1.0\n"
            ),
        },
    )
    problems = checker.check_wheel_metadata(wheel, root=tmp_path)
    assert any("some-lgpl-tool" in p for p in problems), problems


@pytest.mark.parametrize(
    "leaked_path,expected_fragment",
    [
        ("beanie-3.0.0/.pypirc", ".pypirc"),
        ("beanie-3.0.0/.env", ".env"),
        ("beanie-3.0.0/tests/test_x.py", "tests/"),
        ("beanie-3.0.0/.worktrees/foo/bar.py", ".worktrees"),
        ("beanie-3.0.0/beanie-wiki/index.md", "beanie-wiki"),
        ("beanie-3.0.0/dramatiq/__init__.py", "dramatiq"),
    ],
)
def test_sdist_mutation_is_caught(
    checker: Any,
    tmp_path: Path,
    leaked_path: str,
    expected_fragment: str,
) -> None:
    sdist = _make_tar_gz(
        tmp_path / "beanie-3.0.0.tar.gz",
        {
            "beanie-3.0.0/pyproject.toml": b"[project]\nname = 'beanie'\n",
            "beanie-3.0.0/beanie/__init__.py": b'__version__ = "3.0.0"\n',
            leaked_path: b"leaked\n",
        },
    )
    problems = checker.check_sdist_archive(sdist, root=ROOT)
    assert problems, f"Expected sdist leak {leaked_path!r} to fail"
    assert any(expected_fragment in p for p in problems), problems


def test_core_wheel_clean_and_mutated(checker: Any, tmp_path: Path) -> None:
    clean = _make_zip(
        tmp_path / "beanie_core-0.9.8-cp314-abi3-manylinux.whl",
        {
            "beanie_core/__init__.py": b'__version__ = "0.9.8"\n',
            "beanie_core/_native.abi3.so": b"\x7fELF",
            "beanie_core-0.9.8.dist-info/METADATA": (
                b"Metadata-Version: 2.3\nName: beanie-core\nVersion: 0.9.8\n"
            ),
            "beanie_core-0.9.8.dist-info/WHEEL": b"Wheel-Version: 1.0\n",
            "beanie_core-0.9.8.dist-info/RECORD": b"",
            "beanie_core-0.9.8.dist-info/licenses/LICENSE": b"BUSL-1.1\n",
        },
    )
    assert checker.check_core_wheel_archive(clean) == []

    leaky = _make_zip(
        tmp_path / "beanie_core-leaky.whl",
        {
            "beanie_core/__init__.py": b'__version__ = "0.9.8"\n',
            "dramatiq/__init__.py": b"leaked\n",
            "tests/test_native.py": b"assert True\n",
            ".env": b"SECRET=1\n",
        },
    )
    problems = checker.check_core_wheel_archive(leaky)
    assert any("dramatiq" in p for p in problems), problems
    assert any("tests/" in p for p in problems), problems
    assert any(".env" in p for p in problems), problems


def test_image_lock_and_dockerfile_mutation_is_caught(
    checker: Any, tmp_path: Path
) -> None:
    img_dir = tmp_path / "images" / "server"
    img_dir.mkdir(parents=True)
    (img_dir / "admin.lock").write_text(
        "fastapi==0.133.0\ndramatiq==1.17.0\n", encoding="utf-8"
    )
    (img_dir / "Dockerfile").write_text(
        "FROM python:3.14-slim\nCOPY .env /app/.env\n", encoding="utf-8"
    )
    problems = checker.check_images(tmp_path)
    assert any("dramatiq" in p for p in problems), problems
    assert any(".env" in p for p in problems), problems


def test_docs_and_examples_mutation_catches_leaks_and_copied_code(
    checker: Any, tmp_path: Path
) -> None:
    (tmp_path / "docs" / "dramatiq").mkdir(parents=True)
    (tmp_path / "docs" / "dramatiq" / "__init__.py").write_text(
        "# copied package\n", encoding="utf-8"
    )
    (tmp_path / "examples").mkdir(parents=True)
    (tmp_path / "examples" / ".env").write_text(
        "TOKEN=secret\n", encoding="utf-8"
    )
    (tmp_path / "examples" / "copied_test_dep.py").write_text(
        "import dramatiq\n", encoding="utf-8"
    )
    problems = checker.check_docs_and_examples(tmp_path)
    assert any("dramatiq" in p and "__init__.py" in p for p in problems), (
        problems
    )
    assert any(".env" in p for p in problems), problems
    assert any("copied_test_dep.py" in p for p in problems), problems


def test_cli_flags_exit_codes_and_error_hints(
    checker: Any,
    built_artifacts: tuple[Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wheel, sdist = built_artifacts
    core_wheel = _make_zip(
        tmp_path / "beanie_core-0.9.8-cp314-abi3-manylinux.whl",
        {
            "beanie_core/__init__.py": b'__version__ = "0.9.8"\n',
            "beanie_core-0.9.8.dist-info/METADATA": (
                b"Name: beanie-core\nVersion: 0.9.8\n"
            ),
        },
    )
    rc_ok = checker.main(
        [
            "--wheel",
            str(wheel),
            "--sdist",
            str(sdist),
            "--core-wheel",
            str(core_wheel),
            "--images",
            "--docs",
            "--root",
            str(ROOT),
        ]
    )
    assert rc_ok == 0
    capsys.readouterr()

    leaky = _make_zip(
        tmp_path / "leaky.whl",
        {
            "beanie/__init__.py": b"",
            ".pypirc": b"token\n",
            "beanie-3.0.0.dist-info/METADATA": (
                b"Name: beanie\nVersion: 3.0.0\n"
            ),
        },
    )
    assert checker.main(["--wheel", str(leaky), "--root", str(ROOT)]) == 1
    out_leak = capsys.readouterr().out
    assert ".pypirc" in out_leak

    rc_err = checker.main(
        ["--wheel", str(tmp_path / "missing.whl"), "--root", str(ROOT)]
    )
    assert rc_err == 2
    err_text = capsys.readouterr().err
    assert "missing.whl" in err_text
    assert "hint" in err_text.lower()

    corrupt_whl = tmp_path / "corrupt.whl"
    corrupt_whl.write_bytes(b"not a zip")
    assert (
        checker.main(["--wheel", str(corrupt_whl), "--root", str(ROOT)]) == 2
    )
    assert "hint" in capsys.readouterr().err.lower()

    corrupt_tar = tmp_path / "corrupt.tar.gz"
    corrupt_tar.write_bytes(b"not a tar")
    assert (
        checker.main(["--sdist", str(corrupt_tar), "--root", str(ROOT)]) == 2
    )
    assert "hint" in capsys.readouterr().err.lower()

    assert (
        checker.main(
            ["--sdist", str(tmp_path / "missing.tar.gz"), "--root", str(ROOT)]
        )
        == 2
    )
    assert "hint" in capsys.readouterr().err.lower()

    no_meta = _make_zip(
        tmp_path / "no_meta.whl",
        {"beanie/__init__.py": b""},
    )
    assert checker.main(["--wheel", str(no_meta), "--root", str(ROOT)]) == 2
    assert "metadata" in capsys.readouterr().err.lower()

    assert checker.main(["--core-source", "--root", str(ROOT)]) == 0
    bad_core = tmp_path / "bad_core_repo"
    (bad_core / "rust" / "python" / "rogue").mkdir(parents=True)
    (bad_core / "rust" / "python" / "rogue" / "x.py").write_text(
        "", encoding="utf-8"
    )
    (bad_core / "rust" / "python" / ".env").write_text(
        "S=1\n", encoding="utf-8"
    )
    assert checker.main(["--core-source", "--root", str(bad_core)]) == 1
    out_core = capsys.readouterr().out
    assert "rogue/x.py" in out_core
    assert ".env" in out_core

    # Edge cases: empty path, directory entries in zip/tar, core-reachable
    # marker, non-tool unexpected sdist entry, absent dirs, Dockerfile dir,
    # missing CLI args, and root fallback without third_party/vendored.json.
    assert checker._forbidden_member_reason("") is None
    assert checker.check_core_source(tmp_path / "no_rust") == []
    assert checker.check_images(tmp_path / "no_images") == []
    assert checker.check_docs_and_examples(tmp_path / "no_docs") == []

    dir_whl = _make_zip(
        tmp_path / "dir_entries.whl",
        {
            "beanie/": b"",
            "beanie/__init__.py": b"",
            "beanie-3.0.0.dist-info/METADATA": (
                b"Metadata-Version: 2.3\nName: beanie\nVersion: 3.0.0\n"
                b'Requires-Dist: dramatiq>=1.17; python_version >= "3.11"\n'
            ),
        },
    )
    assert checker.check_wheel_archive(dir_whl, root=tmp_path) == []
    meta_problems = checker.check_wheel_metadata(dir_whl, root=tmp_path)
    assert any("core" in p and "dramatiq" in p for p in meta_problems)

    dir_core = _make_zip(
        tmp_path / "dir_core.whl",
        {"beanie_core/": b"", "beanie_core/__init__.py": b""},
    )
    assert checker.check_core_wheel_archive(dir_core) == []

    sdist_dir_tar = tmp_path / "sdist_extra.tar.gz"
    with tarfile.open(sdist_dir_tar, "w:gz") as archive:
        dinfo = tarfile.TarInfo("beanie-3.0.0/beanie/")
        dinfo.type = tarfile.DIRTYPE
        archive.addfile(dinfo)
        tmp_f = tmp_path / "_f"
        tmp_f.write_bytes(b"x\n")
        archive.add(tmp_f, arcname="beanie-3.0.0/extra_unknown/file.txt")
    sdist_problems = checker.check_sdist_archive(sdist_dir_tar, root=ROOT)
    assert any("extra_unknown/file.txt" in p for p in sdist_problems)

    img_edge = tmp_path / "img_edge"
    (img_edge / "images" / "Dockerfile.d").mkdir(parents=True)
    (img_edge / "images" / "sample.lock").write_text(
        "\n# header comment\n\n"
        "dramatiq==1.17.0 \\\n"
        "    # via\n"
        "    #   pymongo\n"
        "    #\n"
        "    #   beanie\n",
        encoding="utf-8",
    )
    img_edge_problems = checker.check_images(img_edge)
    assert any("dramatiq" in p for p in img_edge_problems)

    with pytest.raises(SystemExit) as exc_info:
        checker.main([])
    assert exc_info.value.code == 2


def test_release_and_ci_workflows_run_publish_leak_check() -> None:
    publish = yaml.safe_load(
        (
            ROOT
            / ".github"
            / "workflows"
            / "github-actions-publish-project.yml"
        ).read_text(encoding="utf-8")
    )
    steps = publish["jobs"]["publish_project"]["steps"]
    build_idx = next(
        i for i, s in enumerate(steps) if "flit build" in str(s.get("run", ""))
    )
    leak_idx = next(
        (
            i
            for i, s in enumerate(steps)
            if "scripts/check_publish_leaks.py" in str(s.get("run", ""))
        ),
        None,
    )
    upload_idx = next(
        i
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish")
    )
    assert leak_idx is not None, (
        "publish workflow must run scripts/check_publish_leaks.py"
    )
    assert build_idx < leak_idx < upload_idx
    assert "continue-on-error" not in steps[leak_idx]
    leak_cmd = steps[leak_idx]["run"]
    assert "--wheel" in leak_cmd
    assert "--sdist" in leak_cmd

    core = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "beanie-core-release.yml").read_text(
            encoding="utf-8"
        )
    )
    core_steps = core["jobs"]["build"]["steps"]
    maturin_idx = next(
        i
        for i, s in enumerate(core_steps)
        if str(s.get("uses", "")).startswith("PyO3/maturin-action")
    )
    core_leak_idx = next(
        (
            i
            for i, s in enumerate(core_steps)
            if "scripts/check_publish_leaks.py" in str(s.get("run", ""))
        ),
        None,
    )
    attest_idx = next(
        i
        for i, s in enumerate(core_steps)
        if str(s.get("uses", "")).startswith("actions/attest-build-provenance")
    )
    assert core_leak_idx is not None
    assert maturin_idx < core_leak_idx < attest_idx
    assert "--core-wheel" in core_steps[core_leak_idx]["run"]
    assert "continue-on-error" not in core_steps[core_leak_idx]

    ci_tests = yaml.safe_load(
        (
            ROOT / ".github" / "workflows" / "github-actions-tests.yml"
        ).read_text(encoding="utf-8")
    )
    ci_runs = [
        (job, step)
        for job in ci_tests["jobs"].values()
        for step in job.get("steps", [])
        if "tests/ci" in str(step.get("run", ""))
    ]
    assert ci_runs, "github-actions-tests.yml must run tests/ci"
    for job, step in ci_runs:
        assert "continue-on-error" not in job
        assert "continue-on-error" not in step


@pytest.mark.parametrize(
    "leaked_path",
    [
        "beanie-3.0.0/beanie/.env.local",
        "beanie-3.0.0/beanie/.env.production",
        "beanie-3.0.0/beanie/jwt.pem",
        "beanie-3.0.0/beanie/server.key",
        "beanie-3.0.0/beanie/id_rsa",
        "beanie-3.0.0/beanie/.netrc",
        "beanie-3.0.0/beanie/.npmrc",
        "beanie-3.0.0/beanie/credentials.json",
        "beanie-3.0.0/beanie/platform/admin/beanie.toml",
    ],
)
def test_sdist_secret_by_kind_of_file_is_caught(
    checker: Any, tmp_path: Path, leaked_path: str
) -> None:
    """The check names kinds of secret files, not only `.env` and `.pypirc`
    (audit S6-409); `beanie auth keys new > jwt.pem` makes such a file."""
    sdist = _make_tar_gz(
        tmp_path / "beanie-3.0.0.tar.gz",
        {
            "beanie-3.0.0/pyproject.toml": b"[project]\nname = 'beanie'\n",
            "beanie-3.0.0/beanie/__init__.py": b'__version__ = "3.0.0"\n',
            leaked_path: b"secret\n",
        },
    )
    problems = checker.check_sdist_archive(sdist, root=ROOT)
    name = leaked_path.rsplit("/", 1)[1]
    assert any(name in p for p in problems), (
        f"{leaked_path} passed the leak check: {problems}"
    )


@pytest.mark.parametrize(
    "clean_path",
    [
        "beanie-3.0.0/beanie/py.typed",
        "beanie-3.0.0/beanie/platform/admin/admin.example.toml",
        "beanie-3.0.0/beanie/.env.example",
        "beanie-3.0.0/beanie/auth/jwt-pem.md",
        "beanie-3.0.0/beanie/auth/keys.py",
    ],
)
def test_sdist_files_that_only_look_like_secrets_are_not_flagged(
    checker: Any, tmp_path: Path, clean_path: str
) -> None:
    """Control of the test above: the names of secret files are caught by
    kind, and a name that only holds the word is not a secret."""
    sdist = _make_tar_gz(
        tmp_path / "beanie-3.0.0.tar.gz",
        {
            "beanie-3.0.0/pyproject.toml": b"[project]\nname = 'beanie'\n",
            "beanie-3.0.0/beanie/__init__.py": b'__version__ = "3.0.0"\n',
            clean_path: b"text\n",
        },
    )
    problems = checker.check_sdist_archive(sdist, root=ROOT)
    name = clean_path.rsplit("/", 1)[1]
    assert not [p for p in problems if name in p], problems
