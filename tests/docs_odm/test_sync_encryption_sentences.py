"""Core docs gaps from the migrations, sync and encryption skeletons: the
sync page names the classes `run()` and `run_all()` raise and the default of
`timeout`; the encryption page says what `Encrypted()` without an algorithm
is and what a wrong root raises. Every sentence is checked against the code."""

import asyncio
import threading

import pytest
from pydantic import ValidationError

from beanie.exceptions import SyncBridgeError, SyncTimeoutError, UsageError
from beanie.fields import AesGcm256, Encrypted, Keys
from beanie.sync import run, run_all
from tests.support.process import REPOSITORY

ROOT = REPOSITORY
SYNC = (ROOT / "docs" / "odm" / "sync.md").read_text(encoding="utf8")
ENCRYPTION = (ROOT / "docs" / "odm" / "encryption.md").read_text(
    encoding="utf8"
)


async def _slow():
    await asyncio.sleep(5)


async def _one():
    await asyncio.sleep(0)
    return 1


def _in_a_thread(work):
    """The bridge refuses to run inside an event loop; a plain thread is
    ordinary sync code."""
    box: list = []

    def target():
        try:
            box.append(work())
        except BaseException as error:
            box.append(error)

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(30)
    return box[0]


def test_run_from_async_code_raises_the_class_the_page_names():
    async def inside():
        await asyncio.sleep(0)
        coroutine = _one()
        try:
            return run(coroutine)
        except SyncBridgeError as error:
            return error

    error = asyncio.run(inside())
    assert isinstance(error, SyncBridgeError)
    assert "`SyncBridgeError` (from `beanie.exceptions`)" in SYNC


def test_run_of_a_value_that_is_not_awaitable_raises_the_same_class():
    error = _in_a_thread(lambda: _raises(lambda: run(42)))
    assert isinstance(error, SyncBridgeError)
    assert "run(42)" in SYNC
    assert ".to_list()" in SYNC


def _raises(call):
    try:
        call()
    except BaseException as error:
        return error
    return None


def test_the_timeout_has_no_default_and_raises_sync_timeout_error():
    error = _in_a_thread(lambda: _raises(lambda: run(_slow(), timeout=0.2)))
    assert isinstance(error, SyncTimeoutError)
    assert isinstance(error, TimeoutError)
    assert "Its default is `None`" in SYNC
    assert "`SyncTimeoutError` is raised" in SYNC


def test_run_all_takes_the_same_timeout_and_names_the_bad_argument():
    slow = _in_a_thread(
        lambda: _raises(lambda: run_all(_slow(), _slow(), timeout=0.2))
    )
    assert isinstance(slow, SyncTimeoutError)
    bad = _in_a_thread(lambda: _raises(lambda: run_all(_one(), 42)))
    assert isinstance(bad, SyncBridgeError)
    assert "argument 2" in str(bad)
    assert "the same keyword `timeout` as `run()`" in SYNC
    assert "(`argument 2`)" in SYNC


def test_encrypted_without_an_algorithm_is_aes_gcm_256():
    assert Encrypted().algorithm == AesGcm256()
    assert (
        "`Encrypted()` with nothing in the brackets is "
        "`Encrypted(AesGcm256())`" in ENCRYPTION
    )


@pytest.mark.parametrize("wrong", ["AesGcm256", AesGcm256])
def test_an_algorithm_that_is_not_an_object_raises_usage_error(wrong):
    with pytest.raises(UsageError):
        Encrypted(wrong)
    assert "raises `UsageError`: the algorithm is an object" in ENCRYPTION


@pytest.mark.parametrize("root", ["a text of enough length" * 3, b"short"])
def test_a_text_or_a_short_root_raises_validation_error(root):
    with pytest.raises(ValidationError):
        Keys(root=root)
    assert "both raise pydantic's `ValidationError`" in ENCRYPTION
