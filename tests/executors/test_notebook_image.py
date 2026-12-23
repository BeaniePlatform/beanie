"""Feature tests for `beanie notebook image describe` and `beanie notebook image
check`: canonical model descriptions, drift detection, import-time network audit
hooks, nonce validation, malformed answer handling, container limits, and engine
error reporting."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from pydantic import ConfigDict

from beanie import Document
from beanie.exceptions import ContainerError
from beanie.executors._notebook_image import (
    MAX_LOG,
    _is_missing_executable,
    parse_output,
    run_in_image,
)
from beanie.executors.cli import cli
from beanie.notebook._kernel.protocol import MAX_MODELS
from tests.executors.docker_engine_server import (
    EngineState,
    docker_engine_server,
)
from tests.support.process import REPOSITORY, environment_without_coverage
from tests.support.servers import LOCALHOST, closed_port

pytestmark = pytest.mark.feature

MODULE = "tests.executors.test_notebook_image"
IMAGE_REF = "reg/own:1"
DIGEST_REF = "reg/own@sha256:" + "a" * 64


class Money:
    """Custom non-plain type used to verify custom-field reporting."""

    def __init__(self, cents: int) -> None:
        self.cents = cents

    def in_cents(self) -> int:
        return self.cents


class CatalogCustomer(Document):
    email: str


class CatalogOrder(Document):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    total: Decimal
    price: Money


def run_cli(*args: str, env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(cli, list(args), env=env)


def _describe_self() -> tuple[str, dict[str, Any], str]:
    result = run_cli("notebook", "image", "describe", MODULE)
    assert result.exit_code == 0, result.output
    raw = result.stdout.strip()
    data: dict[str, Any] = json.loads(raw)
    fingerprint = ""
    for line in result.stderr.splitlines():
        if line.startswith("fingerprint "):
            fingerprint = line.split(" ", 1)[1].strip()
            break
    assert fingerprint, result.stderr
    return raw, data, fingerprint


def _nonce_from_config(config: dict[str, Any]) -> str:
    for item in config.get("Env") or ():
        if isinstance(item, str) and item.startswith("BEANIE_CHECK_NONCE="):
            return item.split("=", 1)[1]
    raise AssertionError(f"missing BEANIE_CHECK_NONCE in {config.get('Env')}")


def _env_map(config: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in config.get("Env") or ():
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            result[key] = value
    return result


def _answer_logs(
    payload: dict[str, Any],
    *,
    prefix: bytes = b"",
    suffix: bytes = b"",
    include_nonce: bool = True,
) -> Any:
    def make(config: dict[str, Any]) -> bytes:
        nonce = _nonce_from_config(config)
        line = (
            f"{nonce} {json.dumps(payload)}\n".encode()
            if include_nonce
            else f"{json.dumps(payload)}\n".encode()
        )
        return prefix + line + suffix

    return make


def _run_captured_script(tmp_path: Path, body: str) -> Any:
    """Execute the real script sent by `beanie notebook image check` in a child
    Python process with a temporary module containing `body`."""
    (tmp_path / "netmodels.py").write_text(
        "import socket\n" + body + "\n", encoding="utf-8"
    )

    def callback(config: dict[str, Any]) -> tuple[int, bytes]:
        cmd = config.get("Cmd") or []
        assert len(cmd) == 2, cmd
        assert cmd[0] == "-c", cmd
        script = cmd[1]
        env_values = _env_map(config)
        env = {
            **environment_without_coverage(),
            "PYTHONPATH": os.pathsep.join([str(tmp_path), str(REPOSITORY)]),
            **env_values,
        }
        done = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            cwd=REPOSITORY,
            env=env,
            timeout=120,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    return callback


@pytest.fixture
def expected_description(tmp_path: Path) -> tuple[str, dict[str, Any], str]:
    raw, data, fingerprint = _describe_self()
    path = tmp_path / "expected.json"
    path.write_text(raw, encoding="utf-8")
    return str(path), data, fingerprint


def _good_answer(data: dict[str, Any], fingerprint: str) -> dict[str, Any]:
    return {
        "fingerprint": fingerprint,
        "description": copy.deepcopy(data),
        "attempts": [],
    }


# -- describe ------------------------------------------------------------------


def test_describe_prints_canonical_json_and_fingerprint() -> None:
    result = run_cli("notebook", "image", "describe", MODULE)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    classes = {entry["class"] for entry in data["models"]}
    assert classes == {"CatalogCustomer", "CatalogOrder"}
    assert "fingerprint " in result.stderr
    second = run_cli("notebook", "image", "describe", MODULE)
    assert second.stdout == result.stdout
    assert second.stderr == result.stderr


def test_describe_lists_custom_fields_on_stderr() -> None:
    result = run_cli("notebook", "image", "describe", MODULE)
    assert result.exit_code == 0, result.output
    assert "CatalogOrder.price" in result.stderr
    assert "not a plain type" in result.stderr


def test_describe_accepts_multiple_modules_and_refuses_bad_names() -> None:
    repeated = run_cli("notebook", "image", "describe", MODULE, MODULE)
    assert repeated.exit_code == 0, repeated.output

    bad = run_cli("notebook", "image", "describe", "os; rm")
    assert bad.exit_code == 2
    assert "module" in bad.stderr

    missing = run_cli(
        "notebook", "image", "describe", "no_such_module_anywhere"
    )
    assert missing.exit_code == 2
    assert "no_such_module_anywhere" in missing.stderr


# -- check: matching, drift, and network attempts ------------------------------


def test_check_passes_when_image_models_match_and_reports_no_network_seen(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    state = EngineState(
        images={DIGEST_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(_good_answer(data, fingerprint)),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            DIGEST_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert (
        "the models of the image are the models of the admin" in result.output
    )
    assert "no network call was seen" in result.output
    assert "not a guarantee" in result.output
    assert len(state.created_configs) == 1
    assert state.created_configs[0]["Image"] == DIGEST_REF


def test_check_lists_differences_with_exit_code_1(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    other = copy.deepcopy(data)
    for entry in other["models"]:
        for found in entry["fields"]:
            if entry["class"] == "CatalogOrder" and found["name"] == "total":
                found["type"] = {"k": "float"}
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(
            {
                "fingerprint": fingerprint,
                "description": other,
                "attempts": [],
            }
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 1, result.output
    assert (
        "CatalogOrder.total: the admin has decimal, the image has float"
        in result.output
    )
    assert "fingerprint" in result.output


def test_check_reports_network_attempts_with_exit_code_2(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    answer = _good_answer(data, fingerprint)
    answer["attempts"] = ["lookup api.example.com"]
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(answer),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 2, result.output
    assert "was seen to reach the network" in result.output
    assert "lookup api.example.com" in result.output


# -- check: audit hook script and real subprocess execution --------------------


def test_check_script_watches_network_and_drops_nonce_before_import(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(_good_answer(data, fingerprint)),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    script = state.created_configs[0]["Cmd"][1]
    assert script.index("addaudithook") < script.index("import_documents")
    assert script.index("BEANIE_CHECK_NONCE") < script.index(
        "import_documents("
    )
    assert "del os.environ" in script or "os.environ.pop" in script
    assert "setattr" not in script
    assert "spy" not in script
    for event in (
        "socket.connect",
        "socket.sendto",
        "socket.gethostbyname",
        "socket.getaddrinfo",
        "socket.getnameinfo",
    ):
        assert event in script


@pytest.mark.parametrize(
    "kind,seen",
    [
        ("connect_ex", "connect"),
        ("sendto", "sendto"),
        ("gethostbyname", "lookup"),
        ("getnameinfo", "lookup"),
    ],
)
def test_import_time_socket_calls_are_seen_by_real_script(
    tmp_path: Path,
    kind: str,
    seen: str,
) -> None:
    port = closed_port()
    bodies = {
        "connect_ex": (
            f"s = socket.socket()\n"
            f"try:\n    s.connect_ex(({LOCALHOST!r}, {port}))\n"
            f"except OSError:\n    pass\nfinally:\n    s.close()"
        ),
        "sendto": (
            f"s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            f"try:\n    s.sendto(b'x', ('203.0.113.7', {port}))\n"
            f"except OSError:\n    pass\nfinally:\n    s.close()"
        ),
        "gethostbyname": (
            "try:\n    socket.gethostbyname('localhost')\nexcept OSError:\n    pass"
        ),
        "getnameinfo": (
            f"try:\n    socket.getnameinfo(({LOCALHOST!r}, {port}), 0)\n"
            f"except OSError:\n    pass"
        ),
    }
    expect_path = tmp_path / "empty.json"
    expect_path.write_text(
        json.dumps({"v": 2, "beanie": "3.0", "models": []}), encoding="utf-8"
    )
    state = EngineState(
        images={IMAGE_REF: ["BEANIE_NOTEBOOK_MODELS=netmodels"]},
        run_callback=_run_captured_script(tmp_path, bodies[kind]),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            str(expect_path),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 2, result.output
    assert "was seen to reach the network" in result.output
    assert seen in result.output
    if kind == "sendto":
        assert "203.0.113.7" in result.output
        assert "socket.socket" not in result.output


def test_failed_import_in_image_reports_error_and_exits_3(
    tmp_path: Path,
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: ["BEANIE_NOTEBOOK_MODELS=netmodels"]},
        run_callback=_run_captured_script(
            tmp_path, "raise RuntimeError('missing setting')"
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "netmodels" in result.output
    assert "RuntimeError" in result.output


def test_post_answer_output_flood_is_dropped(tmp_path: Path) -> None:
    expect_path = tmp_path / "empty.json"
    expect_path.write_text(
        json.dumps({"v": 2, "beanie": "3.0", "models": []}), encoding="utf-8"
    )
    body = (
        "import atexit, sys\n"
        "def flood():\n"
        "    for _ in range(2000):\n"
        "        print('x' * 500)\n"
        "        print('y' * 500, file=sys.stderr)\n"
        "atexit.register(flood)"
    )
    state = EngineState(
        images={IMAGE_REF: ["BEANIE_NOTEBOOK_MODELS=netmodels"]},
        run_callback=_run_captured_script(tmp_path, body),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            str(expect_path),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert "xxxx" not in result.output
    assert "yyyy" not in result.output


# -- check: nonce forgery and malformed answers --------------------------------


def test_nonce_line_wins_over_trailing_forged_json(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    forged = (
        json.dumps(
            {"fingerprint": "forged", "description": {}, "attempts": []}
        )
        + "\n"
    ).encode("utf-8")
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(
            _good_answer(data, fingerprint), suffix=forged
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert f"fingerprint of the image {fingerprint}" in result.output


def test_answer_without_nonce_is_rejected_with_exit_3(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(
            _good_answer(data, fingerprint), include_nonce=False
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "could not read" in result.output


BAD_ANSWERS: list[dict[str, Any]] = [
    {
        "fingerprint": "f",
        "description": {
            "v": 1,
            "beanie": "3.0",
            "models": [{"class": "A", "fields": [{"name": "x"}]}],
        },
        "attempts": [],
    },
    {
        "fingerprint": "f",
        "description": {
            "v": 1,
            "beanie": "3.0",
            "models": [{"class": "A", "fields": ["x"]}],
        },
        "attempts": [],
    },
    {
        "fingerprint": "f",
        "description": {
            "v": 1,
            "beanie": "3.0",
            "models": [{"class": "A", "fields": [], "settings": []}],
        },
        "attempts": [],
    },
    {
        "fingerprint": "f",
        "description": {
            "v": 1,
            "beanie": "3.0",
            "models": [
                {"class": "A", "fields": [{"name": "x", "type": "int"}]}
            ],
        },
        "attempts": [],
    },
    {"fingerprint": "f", "description": "text", "attempts": []},
    {"fingerprint": 5, "description": {}, "attempts": []},
    {
        "fingerprint": "f",
        "description": {"v": 1, "beanie": "3.0", "models": []},
        "attempts": "x",
    },
    {
        "fingerprint": "f",
        "description": {"v": 1, "beanie": "3.0", "models": []},
        "attempts": ["a"] * 500,
    },
]


@pytest.mark.parametrize("index", range(len(BAD_ANSWERS)))
def test_malformed_image_answer_exits_3_without_traceback(
    expected_description: tuple[str, dict[str, Any], str],
    index: int,
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(BAD_ANSWERS[index]),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "not a description" in result.output
    assert "Traceback" not in result.output


def test_deeply_nested_type_in_answer_exits_3(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    deep: dict[str, Any] = {"k": "list", "of": {"k": "int"}}
    for _ in range(500):
        deep = {"k": "list", "of": deep}
    answer = _good_answer(data, fingerprint)
    answer["description"]["models"][0]["fields"][0]["type"] = deep
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(answer),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "not a description" in result.output


def test_terminal_output_strips_control_characters(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    answer = _good_answer(data, fingerprint)
    answer["description"]["models"][0]["class"] = "Ord\x1b[31mer"
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(answer),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 1, result.output
    assert "\x1b" not in result.output


# -- check: container limits, log caps, modules, and engine errors -------------


def test_container_runs_with_isolation_limits_and_is_removed(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    state = EngineState(
        images={IMAGE_REF: []},
        logs_factory=_answer_logs(_good_answer(data, fingerprint)),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--modules",
            MODULE,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert len(state.created_configs) == 1
    host_cfg = state.created_configs[0]["HostConfig"]
    assert host_cfg["NetworkMode"] == "none"
    assert host_cfg["NanoCpus"] == 1_000_000_000
    assert host_cfg["ReadonlyRootfs"] is True
    assert host_cfg["LogConfig"]["Config"]["max-size"]
    assert not host_cfg.get("Binds")
    assert state.removed_containers == ["local-container"]


def test_logs_beyond_size_cap_are_truncated_and_exit_3(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    prefix = b"x" * (3 * 1024 * 1024) + b"\n"
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(
            _good_answer(data, fingerprint), prefix=prefix
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "could not read" in result.output


@pytest.mark.parametrize(
    "missing_message",
    ["No such image", "image not known"],
)
def test_missing_image_is_not_pulled_and_exits_3(
    expected_description: tuple[str, dict[str, Any], str],
    missing_message: str,
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(images={}, missing_message=missing_message)
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--modules",
            MODULE,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "not on this machine" in result.output
    assert state.created_configs == []


def test_engine_error_during_image_lookup_is_not_reported_as_missing_image(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        image_error_status=500, image_error_message="socket hang up"
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--modules",
            MODULE,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "socket hang up" in result.output
    assert "pull it first" not in result.output


def test_engine_error_while_waiting_kills_container_and_is_not_a_timeout(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        wait_status=500,
        wait_error_message="the engine went away",
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "the engine went away" in result.output
    assert "did not finish" not in result.output
    assert state.killed_containers == ["local-container"]
    assert state.removed_containers == ["local-container"]


def test_non_zero_container_exit_reports_log_tail_without_script_command(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        wait_exit_code=1,
        logs_factory=lambda _cfg: b"Traceback ...\nValueError: boom\n",
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "exit status 1" in result.output
    assert "ValueError: boom" in result.output
    assert "-c" not in result.output


def test_image_without_models_env_and_without_modules_option_is_refused(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(images={IMAGE_REF: ["PATH=/x"]})
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "does not name its models" in result.output
    assert "give --modules" in result.output
    assert state.created_configs == []


def test_missing_docker_sdk_prints_install_hint_once(
    tmp_path: Path,
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    blocked = tmp_path / "blocked"
    (blocked / "docker").mkdir(parents=True)
    (blocked / "docker" / "__init__.py").write_text(
        "raise ModuleNotFoundError('no Docker SDK here', name='docker')\n",
        encoding="utf-8",
    )
    env = {
        **environment_without_coverage(),
        "PYTHONPATH": os.pathsep.join([str(blocked), *sys.path]),
    }
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "from beanie.executors.cli import cli; cli()",
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert done.returncode == 3, done.stderr
    assert "the Docker SDK is not installed" in done.stderr
    assert done.stderr.count("pip install 'beanie[notebook]'") == 1


def test_unreachable_engine_socket_exits_3_with_engine_error_and_hint(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    socket_url = f"http://{LOCALHOST}:{closed_port()}"
    result = run_cli(
        "notebook",
        "image",
        "check",
        IMAGE_REF,
        "--expect",
        expect_file,
        "--modules",
        MODULE,
        "--engine-socket",
        socket_url,
    )
    assert result.exit_code == 3, result.output
    assert "the check could not run" in result.stderr
    assert "the container engine does not answer" in result.stderr
    assert "DockerException" in result.stderr
    assert (
        "Start Docker or Podman and verify --engine-socket." in result.stderr
    )
    assert "Traceback" not in result.output


def test_unreachable_default_engine_from_env_exits_3_with_hint(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    result = run_cli(
        "notebook",
        "image",
        "check",
        IMAGE_REF,
        "--expect",
        expect_file,
        "--modules",
        MODULE,
        env={"DOCKER_HOST": f"http://{LOCALHOST}:{closed_port()}"},
    )
    assert result.exit_code == 3, result.output
    assert "the check could not run" in result.stderr
    assert "the container engine does not answer" in result.stderr
    assert "DockerException" in result.stderr
    assert (
        "Start Docker or Podman and verify --engine-socket." in result.stderr
    )
    assert "Traceback" not in result.output


def test_run_in_image_wraps_unreachable_engine_in_container_error() -> None:
    socket_url = f"http://{LOCALHOST}:{closed_port()}"
    with pytest.raises(ContainerError) as exc_info:
        run_in_image(IMAGE_REF, MODULE, socket_url)
    error = exc_info.value
    assert error.beanie_code == "engine"
    assert "the container engine does not answer" in str(error)
    assert "DockerException" in str(error)
    assert (
        error.beanie_hint
        == "Start Docker or Podman and verify --engine-socket."
    )
    assert error.__cause__ is None


def test_check_timeout_stops_hanging_container_and_reports_seconds(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        wait_block=threading.Event(),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
            "--timeout",
            "1",
        )
    assert result.exit_code == 3, result.output
    assert "the image did not finish in 1 seconds" in result.stderr
    assert "Make the import of the models fast" in result.stderr
    assert state.killed_containers == ["local-container"]
    assert state.removed_containers == ["local-container"]
    assert "Traceback" not in result.output


@pytest.mark.parametrize("bad_timeout", ["0", "-5"])
def test_check_refuses_non_positive_timeout(
    expected_description: tuple[str, dict[str, Any], str],
    bad_timeout: str,
) -> None:
    expect_file, _, _ = expected_description
    result = run_cli(
        "notebook",
        "image",
        "check",
        IMAGE_REF,
        "--expect",
        expect_file,
        "--timeout",
        bad_timeout,
    )
    assert result.exit_code == 2, result.output
    assert "--timeout" in result.output
    assert "not in the range" in result.output


# -- python3 fallback, container/volume cleanup, size limits, --expect shape ---


def test_check_falls_back_to_python3_when_python_start_fails_and_removes_created_container_and_volumes(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, data, fingerprint = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(_good_answer(data, fingerprint)),
        start_error_for_entrypoint={
            "python": (
                400,
                'OCI runtime create failed: exec: "python": executable file not found in $PATH',
            )
        },
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 0, result.output
    assert [cfg["Entrypoint"] for cfg in state.created_configs] == [
        ["python"],
        ["python3"],
    ]
    assert state.removed_containers == ["local-container", "local-container-2"]
    assert all(
        "v=True" in q or "v=1" in q for q in state.removed_query_strings
    ), state.removed_query_strings


def test_check_removes_created_containers_and_volumes_when_neither_python_starts(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    missing_exec = (
        400,
        "OCI runtime create failed: executable file not found in $PATH",
    )
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        start_error_for_entrypoint={
            "python": missing_exec,
            "python3": missing_exec,
        },
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "has no python" in result.output
    assert "Use an image that has python" in result.output
    assert state.removed_containers == ["local-container", "local-container-2"]
    assert all(
        "v=True" in q or "v=1" in q for q in state.removed_query_strings
    ), state.removed_query_strings


def test_check_does_not_report_has_no_python_on_non_missing_exec_start_error(
    expected_description: tuple[str, dict[str, Any], str],
) -> None:
    expect_file, _, _ = expected_description
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        start_error_for_entrypoint={
            "python": (500, "daemon internal error: cgroup failed")
        },
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            expect_file,
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    assert "has no python" not in result.output
    assert "could not be started" in result.output
    assert state.removed_containers == ["local-container"]
    assert all(
        "v=True" in q or "v=1" in q for q in state.removed_query_strings
    ), state.removed_query_strings
    assert (
        _is_missing_executable(RuntimeError("executable file not found"))
        is False
    )


def test_parse_output_accepts_answer_at_max_log_minus_one_and_explains_truncation_at_max_log() -> (
    None
):
    nonce = "abc123def456"
    prefix = f'{nonce} {{"k": "'
    suffix = '"}'
    pad_len = MAX_LOG - 1 - len(prefix) - len(suffix)
    under_limit = (prefix + "a" * pad_len + suffix).encode("utf-8")
    assert len(under_limit) == MAX_LOG - 1
    assert parse_output(under_limit, nonce) == {"k": "a" * pad_len}

    truncated = (f'{nonce} {{"description": "' + "a" * MAX_LOG).encode(
        "utf-8"
    )[:MAX_LOG]
    with pytest.raises(ContainerError) as exc_info:
        parse_output(truncated, nonce)
    message = str(exc_info.value).lower()
    assert "limit" in message
    assert str(MAX_LOG) in message or "1 mib" in message or "bytes" in message
    assert exc_info.value.beanie_hint


def test_oversized_description_between_max_models_and_max_log_reports_max_models_limit(
    tmp_path: Path,
) -> None:
    expect_path = tmp_path / "empty.json"
    expect_path.write_text(
        json.dumps({"v": 2, "beanie": "3.0", "models": []}), encoding="utf-8"
    )
    # Build a description whose JSON is > MAX_MODELS (900_000 bytes)
    # but < MAX_LOG (1_048_576 bytes), so only IMAGE_SCRIPT's MAX_MODELS
    # check (not MAX_LOG truncation in parse_output) can catch it.
    lines = ["from beanie import Document"]
    for idx in range(195):
        fields = "\n".join(
            f"    long_field_name_{f:02d}: str = 'x'" for f in range(44)
        )
        lines.append(f"class BigModel_{idx}(Document):\n{fields}")
    body = "\n".join(lines)
    state = EngineState(
        images={IMAGE_REF: ["BEANIE_NOTEBOOK_MODELS=netmodels"]},
        run_callback=_run_captured_script(tmp_path, body),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            str(expect_path),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 3, result.output
    lowered = result.output.lower()
    assert "limit" in lowered, result.output
    assert "bytes" in lowered, result.output
    assert str(MAX_MODELS) in result.output, result.output
    assert "could not read the answer" not in lowered


@pytest.mark.parametrize(
    "bad_expect",
    [
        [],
        {},
        {"models": 5},
        {"v": 2, "beanie": "3.0", "models": 5},
        {"v": 2, "beanie": "3.0", "models": [{"class": "A", "fields": "bad"}]},
    ],
)
def test_invalid_expect_json_shape_exits_2_before_starting_container(
    tmp_path: Path,
    bad_expect: Any,
) -> None:
    expect_path = tmp_path / "bad_expect.json"
    expect_path.write_text(json.dumps(bad_expect), encoding="utf-8")
    state = EngineState(
        images={IMAGE_REF: [f"BEANIE_NOTEBOOK_MODELS={MODULE}"]},
        logs_factory=_answer_logs(
            {
                "fingerprint": "fp",
                "description": {"v": 2, "beanie": "3.0", "models": []},
                "attempts": [],
            }
        ),
    )
    with docker_engine_server(state) as socket_url:
        result = run_cli(
            "notebook",
            "image",
            "check",
            IMAGE_REF,
            "--expect",
            str(expect_path),
            "--engine-socket",
            socket_url,
        )
    assert result.exit_code == 2, result.output
    assert "not a description" in result.output
    assert state.created_configs == []
