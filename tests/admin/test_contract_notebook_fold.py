"""Contract tests for BEANI-2342 fold: `beanie.notebook.NotebookLimits`,
removal of `max_points`/`max_title`, removal of the separate `notebook/` wheel,
and the public `beanie-notebook` container image name."""

from __future__ import annotations

import tomllib

import pytest
from pydantic import ValidationError

import beanie.notebook
import beanie.platform.admin
from beanie.executors._admin_server import CONFIG_SPEC, LIMIT_NAMES
from beanie.notebook import NotebookLimits
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.contract


def test_notebook_limits_public_path_is_only_beanie_notebook() -> None:
    assert NotebookLimits.__module__ == "beanie.notebook"
    assert "NotebookLimits" in beanie.notebook.__all__
    assert "NotebookLimits" not in beanie.platform.admin.__all__
    assert not hasattr(beanie.platform.admin, "NotebookLimits")


def test_notebook_limits_removes_max_points_and_max_title() -> None:
    assert "max_points" not in NotebookLimits.model_fields
    assert "max_title" not in NotebookLimits.model_fields
    with pytest.raises(ValidationError):
        NotebookLimits.model_validate({"max_points": 10})
    with pytest.raises(ValidationError):
        NotebookLimits.model_validate({"max_title": 10})


def test_admin_config_spec_and_limit_names_omit_max_points_and_max_title() -> (
    None
):
    assert "max_points" not in LIMIT_NAMES
    assert "max_title" not in LIMIT_NAMES
    section = CONFIG_SPEC.sections["admin.notebook_limits"]
    assert "max_points" not in section
    assert "max_title" not in section


def test_separate_notebook_wheel_and_pyproject_pin_are_deleted() -> None:
    assert not (REPOSITORY / "notebook").exists()
    data = tomllib.loads((REPOSITORY / "pyproject.toml").read_text("utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert not any("beanie-notebook" in dep for dep in extras["admin"])
    assert not any("beanie-notebook" in dep for dep in extras["notebook"])
    cov_source = data["tool"]["coverage"]["run"]["source"]
    assert "notebook/beanie_notebook" not in cov_source


def test_kernel_image_files_use_beanie_notebook_name_and_folded_entrypoint() -> (
    None
):
    dockerfile = (
        REPOSITORY / "images" / "notebook-kernel" / "Dockerfile"
    ).read_text("utf-8")
    assert 'org.opencontainers.image.title="beanie-notebook"' in dockerfile
    assert "beanie-notebook-kernel" not in dockerfile
    assert (
        'ENTRYPOINT ["python", "-I", "-m", "beanie.notebook._kernel.supervisor"]'
        in dockerfile
    )
    assert "beanie_notebook" not in dockerfile
    assert "client-wheel" not in dockerfile

    build_py = (
        REPOSITORY / "images" / "notebook-kernel" / "build.py"
    ).read_text("utf-8")
    assert '"beanie-notebook:dev"' in build_py
    assert "beanie-notebook-kernel" not in build_py
    assert "beanie_notebook" not in build_py
    assert "client-wheel" not in build_py

    workflow = (
        REPOSITORY / ".github" / "workflows" / "notebook-image.yml"
    ).read_text("utf-8")
    assert "IMAGE: beanie-notebook:ci" in workflow
    assert "beanie-notebook-kernel" not in workflow
