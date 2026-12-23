"""Nothing in Beanie calls anyone that the user did not set up (#740).

Beanie has no telemetry, no usage counter, no crash report, no update check
and no license check. This file keeps that true:

- every module of the package that can open a connection or start a program,
  and every web address written in the code, is listed in
  `network_allow_list.json` with the reason. A new one fails the test until a
  person reads it and writes the reason;
- the required dependencies are the listed ones, and the native crate has no
  network library;
- a run of the main features with every outgoing connection recorded touches
  nothing but the database that was given.
"""

import ast
import json
import re
import tomllib
from pathlib import Path

import pytest

from tests.support.database import (
    DSN_VARIABLE,
    DsnNotSetError,
    dsn_nodes,
    server_dsn,
)
from tests.support.process import REPOSITORY, run_python_json

REPO = REPOSITORY
PACKAGE = REPO / "beanie"
ALLOW = json.loads(
    (Path(__file__).parent / "network_allow_list.json").read_text("utf-8")
)

# a module that can open a connection or start a program, by its start
NETWORK = (
    "httpx",
    "httpx2",
    "requests",
    "aiohttp",
    "urllib3",
    "urllib.request",
    "http.client",
    "socket",
    "smtplib",
    "ftplib",
    "imaplib",
    "poplib",
    "telnetlib",
    "websockets",
    "grpc",
    "docker",
    "webbrowser",
    "subprocess",
    "pydantic_ai",
    "xmlrpc",
)
URL = re.compile(r"https?://")


def _is_network(module: str) -> bool:
    return any(
        module == name or module.startswith(name + ".") for name in NETWORK
    )


def _scan() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    imports: dict[str, set[str]] = {}
    urls: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        name = path.relative_to(REPO).as_posix()
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_network(alias.name):
                        imports.setdefault(name, set()).add(alias.name)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.level == 0
            ):
                if _is_network(node.module):
                    imports.setdefault(name, set()).add(node.module)
                else:
                    # `from urllib import request`, `from http import client`
                    for alias in node.names:
                        full = f"{node.module}.{alias.name}"
                        if _is_network(full):
                            imports.setdefault(name, set()).add(full)
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and URL.match(node.value)
            ):
                urls.setdefault(name, set()).add(node.value)
    return imports, urls


PAGE_URL = re.compile(r"https?://[^\s\"'<>)]+")
PAGE_SUFFIXES = {".html", ".js", ".css", ".svg"}


def _scan_pages() -> dict[str, set[str]]:
    """Web addresses written in the templates, scripts, styles and images
    the panel serves. A page that loads a font, a script or a counter from
    outside would show here."""
    found: dict[str, set[str]] = {}
    for path in sorted(PACKAGE.rglob("*")):
        if path.suffix in PAGE_SUFFIXES:
            addresses = set(PAGE_URL.findall(path.read_text("utf-8")))
            if addresses:
                found[path.relative_to(REPO).as_posix()] = addresses
    return found


def _listed(kind: str) -> dict[str, set[str]]:
    return {path: set(entry["items"]) for path, entry in ALLOW[kind].items()}


def test_every_network_import_is_listed_with_a_reason():
    found, _ = _scan()
    assert found == _listed("imports"), (
        "a module of the package imports something that can open a "
        "connection or start a program, and it is not in "
        "tests/ci/network_allow_list.json (or the list holds one that is "
        "gone). Read the code, then add the file with the reason."
    )


def test_every_web_address_in_the_code_is_listed_with_a_reason():
    _, found = _scan()
    assert found == _listed("urls"), (
        "a web address is written in the package and is not in "
        "tests/ci/network_allow_list.json (or the list holds one that is "
        "gone). Read the code, then add it with the reason."
    )


def test_every_web_address_in_a_page_or_script_is_listed_with_a_reason():
    assert _scan_pages() == _listed("pages"), (
        "a template, script, style or image of the package holds a web "
        "address and it is not in tests/ci/network_allow_list.json (or the "
        "list holds one that is gone). Fonts, icons and scripts are served "
        "by the package itself, never loaded from outside."
    )


def test_no_page_loads_anything_from_outside():
    """Not even a listed address may be loaded by a page: the listed ones
    are names (an XML namespace) and the text of a license comment."""
    loading = re.compile(
        r"(src|href|action)\s*=\s*[\"']https?:|@import|url\(\s*[\"']?https?:"
        r"|fetch\(\s*[\"']https?:"
    )
    for path in sorted(PACKAGE.rglob("*")):
        if path.suffix in PAGE_SUFFIXES:
            assert not loading.search(path.read_text("utf-8")), path


def test_every_entry_of_the_list_has_a_reason():
    for kind in ("imports", "urls", "pages"):
        for path, entry in ALLOW[kind].items():
            assert len(entry["reason"]) > 20, (kind, path)


def test_the_required_dependencies_are_the_known_ones():
    project = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))
    names = {
        re.split(r"[<>=!~ \[]", item, maxsplit=1)[0]
        for item in project["project"]["dependencies"]
    }
    assert names == set(ALLOW["required_dependencies"]), (
        "a required dependency was added or removed: check that it sends "
        "nothing anywhere, then update network_allow_list.json"
    )


def test_the_native_crate_has_no_network_library():
    lock = (REPO / "rust" / "Cargo.lock").read_text("utf-8")
    crates = set(re.findall(r'^name = "([^"]+)"', lock, re.MULTILINE))
    forbidden = set(ALLOW["forbidden_crates"])
    assert not crates & forbidden, sorted(crates & forbidden)
    assert crates >= {"beanie-core", "pyo3"}


# a run with every outgoing connection recorded ------------------------------

# The program of the child process. It replaces the socket functions of ITS
# OWN interpreter by recorders (AUDIT #746: a real object cannot do this, the
# test must see every connection the process opens, and a network sandbox is
# not available on every system the tests run on), runs the main features and
# prints what was seen.
RUN = """
import asyncio, json, socket

connections, lookups = [], []
real_connect = socket.socket.connect
real_connect_ex = socket.socket.connect_ex
real_lookup = socket.getaddrinfo


def connect(self, address):
    connections.append(address)
    return real_connect(self, address)


def connect_ex(self, address):
    connections.append(address)
    return real_connect_ex(self, address)


def lookup(host, *args, **kwargs):
    lookups.append(host)
    return real_lookup(host, *args, **kwargs)


socket.socket.connect = connect
socket.socket.connect_ex = connect_ex
socket.getaddrinfo = lookup

from beanie import Document
from beanie.bulk import BulkWriter
from tests.support.database import dsn_nodes, init, server_dsn


class Probe(Document):
    name: str
    qty: int = 0


async def main():
    dsn = server_dsn()
    async with init(Probe):
        await Probe(name="a", qty=1).insert()
        await Probe.insert_many([Probe(name="b"), Probe(name="c", qty=3)])
        assert await Probe.find(Probe.qty > 0).count() == 2
        await Probe.find_one(Probe.name == "a").update({"$set": {"qty": 9}})
        await Probe.find().frame().filter(Probe.qty > 0).to_list()
        async with BulkWriter() as writer:
            await Probe.insert_one(Probe(name="d"), bulk_writer=writer)
        await Probe.find_all().delete()
    # The guard proves itself with its own plain connection to the database,
    # so it does not depend on how the driver opens its sockets.
    host, port = dsn_nodes(dsn)[0]
    before = len(connections)
    with socket.create_connection((host, port), timeout=10):
        pass
    return {
        "hosts": sorted({str(a[0]) if isinstance(a, tuple) else str(a) for a in connections}),
        "lookups": sorted({str(h) for h in lookups}),
        "probe_seen": len(connections) > before,
    }


print(json.dumps(asyncio.run(main())))
"""


def test_a_run_of_the_main_features_calls_only_the_database():
    dsn = server_dsn()
    seen = run_python_json(RUN, cwd=REPO, isolated=False, timeout=120)
    assert isinstance(seen, dict)
    allowed = {
        "localhost",
        "127.0.0.1",
        "::1",
        *(host for host, _ in dsn_nodes(dsn)),
    }
    assert seen["probe_seen"], "the guard saw no connection: it does not work"
    assert set(seen["hosts"]) <= allowed, f"connections to {seen['hosts']}"
    assert set(seen["lookups"]) <= allowed, f"lookups of {seen['lookups']}"


def test_phone_home_check_fails_fast_when_mongodb_dsn_is_unset(monkeypatch):
    monkeypatch.delenv(DSN_VARIABLE, raising=False)
    with pytest.raises(DsnNotSetError, match=DSN_VARIABLE):
        test_a_run_of_the_main_features_calls_only_the_database()
