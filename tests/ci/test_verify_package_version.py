import zipfile

import beanie
from tests.support.process import REPOSITORY, run_python

RUN_SCRIPT = (
    "import runpy, sys; "
    "sys.argv = sys.argv[1:]; "
    "runpy.run_path(sys.argv[0], run_name='__main__')"
)


def wheel_of_version(folder, version):
    wheel = folder / "beanie-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "beanie-0.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: beanie\nVersion: {version}\n",
        )
    return wheel


def run_check(folder, *args):
    """The version check as a child process that starts in `folder`."""
    return run_python(
        RUN_SCRIPT,
        args=[
            str(REPOSITORY / "scripts" / "verify_package_version.py"),
            *args,
        ],
        cwd=folder,
    )


def test_the_version_check_finds_the_module_of_beanie_from_another_folder(
    tmp_path,
):
    wheel = wheel_of_version(tmp_path, beanie.__version__)
    done = run_check(tmp_path, "--wheel", str(wheel))
    assert done.returncode == 0, done.stderr


def test_the_version_check_names_a_wheel_of_another_version(tmp_path):
    wheel = wheel_of_version(tmp_path, "0.0.1")
    done = run_check(tmp_path, "--wheel", str(wheel))
    assert done.returncode == 1
    assert "wheel=0.0.1" in done.stderr
