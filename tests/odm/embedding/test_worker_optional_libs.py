"""Unit tests for optional-library error classification in beanie.embedding_worker."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.support.process import REPOSITORY

pytestmark = pytest.mark.unit

PRELUDE = """
import json
from beanie.embedding_worker import _is_text_refusal, _is_transient

result = {
    "os": _is_transient(OSError("down")),
    "value": _is_transient(ValueError("bad")),
    "refusal_value": _is_text_refusal(ValueError("bad")),
    "refusal_os": _is_text_refusal(OSError("down")),
}
"""
WITH_MODEL_ERRORS = """
from pydantic_ai.exceptions import ModelHTTPError

result["model_503"] = _is_transient(ModelHTTPError(503, "m"))
"""
WITH_TRANSPORT_ERRORS = """
import httpx2

result["transport"] = _is_transient(httpx2.ConnectError("no route"))
"""
WITH_ORIGINAL_HTTPX_ERRORS = """
import httpx

result["transport"] = _is_transient(httpx.ConnectError("no route"))
"""
PRINT = "print(json.dumps(result))"


def _run_without(
    tmp_path: Path, libraries: tuple[str, ...], *parts: str
) -> dict[str, Any]:
    for library in libraries:
        hidden = tmp_path / library
        hidden.mkdir()
        (hidden / "__init__.py").write_text(
            f"raise ImportError('{library} is hidden by the test')\n",
            encoding="utf-8",
        )
    code = PRELUDE + "".join(parts) + PRINT
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), env.get("PYTHONPATH", "")]
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_without_pydantic_ai_transport_errors_still_classify_as_transient(
    tmp_path: Path,
) -> None:
    result = _run_without(tmp_path, ("pydantic_ai",), WITH_TRANSPORT_ERRORS)
    assert result == {
        "os": True,
        "value": False,
        "refusal_value": True,
        "refusal_os": False,
        "transport": True,
    }


def test_original_httpx_transport_error_classifies_as_transient(
    tmp_path: Path,
) -> None:
    pytest.importorskip("httpx")
    result = _run_without(tmp_path, (), WITH_ORIGINAL_HTTPX_ERRORS)
    assert result == {
        "os": True,
        "value": False,
        "refusal_value": True,
        "refusal_os": False,
        "transport": True,
    }


def test_model_http_error_classifies_without_http_library_imported(
    tmp_path: Path,
) -> None:
    result = _run_without(tmp_path, (), WITH_MODEL_ERRORS)
    assert result == {
        "os": True,
        "value": False,
        "refusal_value": True,
        "refusal_os": False,
        "model_503": True,
    }


def test_without_pydantic_ai_only_builtin_errors_classify(
    tmp_path: Path,
) -> None:
    result = _run_without(tmp_path, ("pydantic_ai",))
    assert result == {
        "os": True,
        "value": False,
        "refusal_value": True,
        "refusal_os": False,
    }


def test_hidden_library_affects_child_process_only(tmp_path: Path) -> None:
    _run_without(tmp_path, ("pydantic_ai",))
    assert __import__("pydantic_ai") is not None
