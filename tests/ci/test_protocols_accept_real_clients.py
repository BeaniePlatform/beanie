"""BEANI-1907: the protocols that stand for a library in a public signature
(`RespClient`, `MemcachedClient`, `AsyncTransport`, `JoseKey`) are accepted by
a type checker for the real classes of the libraries, so a user who types his
code is not told that `Redis` is not a `RespClient`."""

import subprocess
import sys
import textwrap

import pytest

from tests.support.process import REPOSITORY

pytest.importorskip("mypy")
for _library in ("aiomcache", "redis", "valkey", "httpx2", "joserfc"):
    pytest.importorskip(_library)

ROOT = REPOSITORY

SOURCE = textwrap.dedent(
    """
    import httpx2
    from aiomcache import Client
    from joserfc.jwk import RSAKey
    from redis.asyncio import Redis
    from valkey.asyncio import Valkey

    from beanie.auth.keys import SigningKey
    from beanie.auth.oauth import GitHub
    from beanie.cache.memcached import MemcachedCache
    from beanie.cache.redis import RedisCache
    from beanie.cache.valkey import ValkeyCache

    def build(url: str) -> None:
        MemcachedCache(Client(url))
        RedisCache(Redis.from_url(url))
        ValkeyCache(Valkey.from_url(url))
        GitHub(
            client_id="a",
            client_secret="b",
            transport=httpx2.AsyncHTTPTransport(),
        )
        SigningKey(RSAKey.generate_key(2048), kid="k", alg="RS256")
    """
)


def test_the_real_classes_are_accepted_by_mypy(tmp_path):
    source = tmp_path / "real.py"
    source.write_text(SOURCE, encoding="utf-8")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--no-incremental",
            "--follow-imports=silent",
            "--ignore-missing-imports",
            str(source),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"MYPYPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
