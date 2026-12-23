"""The check of a release SBOM (#737): scripts/check_sbom.py."""

import copy
import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from typing import Any

import pytest

from tests.support.process import REPOSITORY, run_python

ROOT = REPOSITORY
SPEC = importlib.util.spec_from_file_location(
    "check_sbom", ROOT / "scripts" / "check_sbom.py"
)
assert SPEC is not None
assert SPEC.loader is not None
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

GOOD: dict[str, Any] = {
    "bomFormat": "CycloneDX",
    "specVersion": "1.6",
    "metadata": {"component": {"name": "beanie", "version": "3.0.0"}},
    "components": [
        {
            "name": "pydantic",
            "version": "2.12.5",
            "purl": "pkg:pypi/pydantic@2.12.5",
        },
        {
            "name": "pymongo",
            "version": "4.16.0",
            "purl": "pkg:pypi/pymongo@4.16.0",
        },
        {
            "name": "typing_extensions",
            "version": "4.15.0",
            "purl": "pkg:pypi/typing-extensions@4.15.0",
        },
    ],
}


def changed(edit) -> dict[str, Any]:
    document = copy.deepcopy(GOOD)
    edit(document)
    return document


def test_a_good_sbom_has_no_problem():
    assert check.problems(GOOD, "beanie", ("pydantic", "pymongo")) == []


def test_names_are_compared_the_way_pypi_does():
    assert check.problems(GOOD, None, ("Typing-Extensions",)) == []


@pytest.mark.parametrize(
    "document, text",
    [
        ([], "not a JSON object"),
        (changed(lambda d: d.update(bomFormat="SPDX")), "bomFormat"),
        (changed(lambda d: d.update(specVersion="1.3")), "specVersion"),
        (changed(lambda d: d.pop("specVersion")), "specVersion"),
        (changed(lambda d: d.update(specVersion="x.y")), "specVersion"),
        (changed(lambda d: d.update(components=[])), "no components"),
        (changed(lambda d: d.pop("components")), "no components"),
        (
            changed(lambda d: d["components"].append("pydantic")),
            "not an object",
        ),
        (
            changed(lambda d: d["components"][0].pop("version")),
            "pydantic has no version",
        ),
        (
            changed(lambda d: d["components"][0].pop("purl")),
            "no package url",
        ),
        (
            changed(lambda d: d["components"][0].pop("name")),
            "has no name",
        ),
        (
            changed(lambda d: d["components"].append(d["components"][0])),
            "listed twice",
        ),
    ],
)
def test_a_wrong_sbom_names_the_problem(document, text):
    found = check.problems(document)
    assert any(text in line for line in found), found


def test_the_root_component_is_checked_when_asked():
    other = changed(lambda d: d["metadata"].update(component={"name": "x"}))
    assert "the root component is not beanie" in check.problems(
        other, "beanie"
    )
    nameless = changed(lambda d: d["metadata"].pop("component"))
    assert check.problems(nameless, "beanie")
    versionless = changed(lambda d: d["metadata"]["component"].pop("version"))
    assert "has no version" in check.problems(versionless, "beanie")[0]
    assert check.problems(other) == []


def test_a_missing_package_is_named():
    found = check.problems(GOOD, None, ("click",))
    assert found == ["the package click is not in the SBOM"]


def test_the_command_line(tmp_path, capsys):
    path = tmp_path / "sbom.json"
    path.write_text(json.dumps(GOOD), encoding="utf-8")
    argv = [str(path), "--root", "beanie", "--require", "pymongo"]
    assert check.main(argv) == 0
    assert "ok, 3 components" in capsys.readouterr().out


def test_the_command_line_fails_on_a_bad_or_missing_file(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    for target in (bad, tmp_path / "absent.json"):
        assert check.main([str(target)]) == 1
        assert "cannot be read" in capsys.readouterr().out
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"bomFormat": "x"}), encoding="utf-8")
    assert check.main([str(wrong)]) == 1
    assert "bomFormat" in capsys.readouterr().out


def test_a_package_that_is_not_on_pypi_may_have_no_purl():
    document = changed(lambda d: d["components"][0].pop("purl"))
    assert check.problems(document, None, (), ("Pydantic",)) == []
    assert check.problems(document, None, ()) != []


def test_the_command_line_allows_a_package_without_purl(tmp_path):
    document = changed(lambda d: d["components"][0].pop("purl"))
    path = tmp_path / "sbom.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert check.main([str(path)]) == 1
    assert check.main([str(path), "--allow-no-purl", "pydantic"]) == 0


# the part of the release script that needs no tool -----------------------------

MAKE_SPEC = importlib.util.spec_from_file_location(
    "make_sbom", ROOT / "scripts" / "make_sbom.py"
)
assert MAKE_SPEC is not None
assert MAKE_SPEC.loader is not None
make = importlib.util.module_from_spec(MAKE_SPEC)
MAKE_SPEC.loader.exec_module(make)


def test_finish_sets_the_version_and_removes_the_places_of_the_machine():
    document = changed(
        lambda d: (
            d["metadata"]["component"].pop("version"),
            d["components"][0].update(
                externalReferences=[
                    {"type": "distribution", "url": "file:///C:/build/rust"},
                    {"type": "website", "url": "https://example.test"},
                ]
            ),
            d["components"][1].update(
                externalReferences=[
                    {"type": "distribution", "url": "file:///C:/build/x"}
                ]
            ),
        )
    )
    made = make.finish(document, "3.0.0")
    assert made["metadata"]["component"]["version"] == "3.0.0"
    assert made["metadata"]["component"]["purl"] == "pkg:pypi/beanie@3.0.0"
    assert made["components"][0]["externalReferences"] == [
        {"type": "website", "url": "https://example.test"}
    ]
    assert "externalReferences" not in made["components"][1]
    assert "file:" not in json.dumps(made)


def test_finish_makes_a_root_when_the_tool_gave_none():
    made = make.finish({"components": []}, "1.2.3")
    assert made["metadata"]["component"]["version"] == "1.2.3"


def test_the_release_script_makes_a_good_sbom_of_a_real_environment(tmp_path):
    # the real tool (cyclonedx-bom, in the test extra) reads the environment
    # that runs the tests
    output = tmp_path / "sbom.json"
    assert make.main(["--python", sys.executable, "-o", str(output)]) == 0
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["metadata"]["component"]["name"] == "beanie"
    assert document["metadata"]["component"]["version"]
    assert "file:" not in output.read_text(encoding="utf-8")
    assert (
        check.main(
            [str(output), "--root", "beanie", "--allow-no-purl", "beanie-core"]
        )
        == 0
    )


def test_the_release_script_takes_the_version_it_is_given(tmp_path):
    output = tmp_path / "sbom.json"
    assert (
        make.main(
            [
                "--python",
                sys.executable,
                "-o",
                str(output),
                "--version",
                "9.8.7",
            ]
        )
        == 0
    )
    root = json.loads(output.read_text(encoding="utf-8"))["metadata"]
    assert root["component"]["version"] == "9.8.7"


RUN_SCRIPT = (
    "import runpy, sys; "
    "sys.argv = sys.argv[1:]; "
    "runpy.run_path(sys.argv[0], run_name='__main__')"
)


def run_release_script(folder, *args):
    """The release script as a child process that starts in `folder`."""
    return run_python(
        RUN_SCRIPT,
        args=[str(ROOT / "scripts" / "make_sbom.py"), *args],
        cwd=folder,
        timeout=300.0,
    )


def test_the_release_script_finds_the_version_of_beanie_from_another_folder(
    tmp_path,
):
    output = tmp_path / "sbom.json"
    done = run_release_script(
        tmp_path, "--python", sys.executable, "-o", str(output)
    )
    assert done.returncode == 0, done.stderr
    version = json.loads(output.read_text(encoding="utf-8"))["metadata"][
        "component"
    ]["version"]
    assert f"written for beanie {version}" in done.stdout


def test_the_release_script_finds_pyproject_from_another_folder(tmp_path):
    output = tmp_path / "sbom.json"
    done = run_release_script(
        tmp_path,
        "--python",
        sys.executable,
        "-o",
        str(output),
        "--version",
        "9.8.7",
    )
    assert done.returncode == 0, done.stderr
    assert "written for beanie 9.8.7" in done.stdout


def test_the_release_script_names_a_missing_package(tmp_path, capsys):
    # an environment without the packages of Beanie: the base of Python
    # itself has no pydantic, so the check fails and the script says so
    output = tmp_path / "sbom.json"
    environment = tmp_path / "bare"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(environment)],
        check=True,
    )
    python = environment / ("Scripts" if os.name == "nt" else "bin") / "python"
    if os.name == "nt":
        python = python.with_suffix(".exe")
    assert make.main(["--python", str(python), "-o", str(output)]) == 1
    printed = capsys.readouterr().out
    assert "the package pydantic is not in the SBOM" in printed


# the SBOM of the Rust crates inside a wheel of beanie-core ----------------------

ENTRY = "beanie_core-0.6.0.dist-info/sboms/beanie-core.cyclonedx.json"


def crates(root: str = "beanie-core") -> dict[str, Any]:
    reference = "path+file:///home/runner/work/beanie/rust#beanie-core@0.6.0"
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "metadata": {
            "component": {
                "name": root,
                "version": "0.6.0",
                "bom-ref": reference,
            }
        },
        "components": [
            {
                "name": "pyo3",
                "version": "0.25.1",
                "purl": "pkg:cargo/pyo3@0.25.1",
            }
        ],
        "dependencies": [{"ref": reference, "dependsOn": []}],
    }


def wheel_with(tmp_path, document=None, entry=ENTRY):
    path = tmp_path / "beanie_core-0.6.0-cp310-abi3-linux_x86_64.whl"
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr("beanie_core/__init__.py", "")
        if document is not None:
            wheel.writestr(entry, json.dumps(document))
    return path


def test_the_crates_sbom_is_taken_from_the_wheel_without_local_paths(tmp_path):
    wheel = wheel_with(tmp_path, crates())
    output = tmp_path / "rust.json"
    assert make.main(["--rust-wheel", str(wheel), "-o", str(output)]) == 0
    text = output.read_text(encoding="utf-8")
    assert "/home/runner" not in text
    document = json.loads(text)
    reference = document["metadata"]["component"]["bom-ref"]
    assert reference == "path+file://.#beanie-core@0.6.0"
    assert document["dependencies"][0]["ref"] == reference


def test_a_wheel_without_an_sbom_is_refused(tmp_path):
    wheel = wheel_with(tmp_path)
    with pytest.raises(SystemExit, match="holds no SBOM"):
        make.main(["--rust-wheel", str(wheel), "-o", str(tmp_path / "x.json")])


def test_the_crates_sbom_of_another_root_is_a_problem(tmp_path, capsys):
    wheel = wheel_with(tmp_path, crates(root="something"))
    output = tmp_path / "rust.json"
    assert make.main(["--rust-wheel", str(wheel), "-o", str(output)]) == 1
    assert "the root component is not beanie-core" in capsys.readouterr().out
