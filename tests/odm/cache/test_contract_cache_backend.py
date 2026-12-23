"""An object that lacks any of the five members of `CacheBackend` is refused
at `init_beanie` with a `CacheError` that names the missing ones (docs
odm/cache.md "Another place for the cache")."""

from typing import Any

import pytest

from beanie import Document
from beanie.cache import CacheRead
from beanie.exceptions import CacheError
from tests.support.database import init

pytestmark = pytest.mark.contract


class OnlyThree:
    async def get(self, scope: str, key: str) -> CacheRead:
        return CacheRead(None, 0)

    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        return None

    async def invalidate(self, scope: str) -> None:
        return None


class NoGet:
    async def set(
        self, scope: str, key: str, value: Any, version: Any
    ) -> None:
        return None

    async def invalidate(self, scope: str) -> None:
        return None


class WithObject(Document):
    class Settings:
        use_cache = True
        cache_backend = object()


class WithNoGet(Document):
    class Settings:
        use_cache = True
        cache_backend = NoGet()


class WithOnlyThree(Document):
    class Settings:
        use_cache = True
        cache_backend = OnlyThree()


@pytest.mark.parametrize(
    "model,message",
    [
        (
            WithObject,
            "object is not a CacheBackend: it has no get, set, invalidate, "
            "bind_codec_options, close",
        ),
        (
            WithNoGet,
            "NoGet is not a CacheBackend: it has no get, bind_codec_options, close",
        ),
        (
            WithOnlyThree,
            "OnlyThree is not a CacheBackend: it has no bind_codec_options, "
            "close",
        ),
    ],
    ids=["object", "no get", "only three"],
)
async def test_a_backend_that_lacks_a_member_is_refused_naming_the_members(
    model, message
):
    with pytest.raises(CacheError) as caught:
        async with init(model):
            pass

    assert str(caught.value) == message
    assert caught.value.beanie_hint == (
        "Subclass CacheBackend and write get, set and invalidate; "
        "bind_codec_options and close then have a default."
    )
    assert caught.value.beanie_code == "cache"
    assert isinstance(caught.value, ValueError)
