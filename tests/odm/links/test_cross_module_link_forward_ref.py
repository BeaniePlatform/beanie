"""Cross-module string forward references in `Link["OtherDoc"]` resolve during
`init_beanie` using the registered document models, even when the target class
is not imported into the owner's module namespace."""

import types
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from beanie.exceptions import LinkTargetNotListedError
from tests.support.database import init
from tests.support.process_state import temporary_module

pytestmark = pytest.mark.feature


@contextmanager
def _dynamic_module(name: str, source: str) -> Iterator[types.ModuleType]:
    with temporary_module(name) as module:
        exec(compile(source, f"<{module.__name__}>", "exec"), module.__dict__)
        yield module


_POST_SOURCE = """
from beanie import Document


class Post(Document):
    title: str
"""

_PROFILE_SOURCE = """
from typing import Optional

from beanie import Document
from beanie.fields import Link


class Profile(Document):
    bio: str = ""
    post: Optional[Link["Post"]] = None
"""

_PROFILE_FUTURE_SOURCE = """
from __future__ import annotations

from typing import Optional

from beanie import Document
from beanie.fields import Link


class ProfileFuture(Document):
    bio: str = ""
    post: Optional[Link[Post]] = None
"""

_MUTUAL_AUTHOR_SOURCE = """
from typing import Optional

from beanie import Document
from beanie.fields import Link


class Author(Document):
    name: str
    featured: Optional[Link["Book"]] = None
"""

_MUTUAL_BOOK_SOURCE = """
from typing import Optional

from beanie import Document
from beanie.fields import Link


class Book(Document):
    title: str
    writer: Optional[Link["Author"]] = None
"""


async def test_cross_module_string_link_completes_inserts_fetches_and_queries():
    with (
        _dynamic_module("_beanie_cross_mod_post", _POST_SOURCE) as mod_post,
        _dynamic_module(
            "_beanie_cross_mod_profile", _PROFILE_SOURCE
        ) as mod_profile,
    ):
        Post = mod_post.Post
        Profile = mod_profile.Profile
        assert Profile.__pydantic_complete__ is False

        async with init(Profile, Post):
            assert Profile.__pydantic_complete__ is True

            empty = Profile()
            assert empty.post is None

            post = await Post(title="Hello cross-module").insert()
            profile = await Profile(bio="author", post=post).insert()

            fetched = await Profile.get(profile.id, fetch_links=True)
            assert fetched is not None
            assert isinstance(fetched.post, Post)
            assert fetched.post.title == "Hello cross-module"

            matched = await Profile.find(
                Profile.post.title == "Hello cross-module",
                fetch_links=True,
            ).to_list()
            assert len(matched) == 1
            assert matched[0].id == profile.id


async def test_cross_module_future_annotations_link_completes_and_fetches():
    with (
        _dynamic_module(
            "_beanie_cross_mod_post_future", _POST_SOURCE
        ) as mod_post,
        _dynamic_module(
            "_beanie_cross_mod_profile_future", _PROFILE_FUTURE_SOURCE
        ) as mod_profile,
    ):
        Post = mod_post.Post
        ProfileFuture = mod_profile.ProfileFuture
        assert ProfileFuture.__pydantic_complete__ is False

        async with init(ProfileFuture, Post):
            assert ProfileFuture.__pydantic_complete__ is True

            post = await Post(title="PEP 563").insert()
            profile = await ProfileFuture(bio="future", post=post).insert()

            fetched = await ProfileFuture.get(profile.id, fetch_links=True)
            assert fetched is not None
            assert isinstance(fetched.post, Post)
            assert fetched.post.title == "PEP 563"


async def test_mutual_cross_module_string_links_complete_and_fetch():
    with (
        _dynamic_module(
            "_beanie_cross_mod_author", _MUTUAL_AUTHOR_SOURCE
        ) as mod_author,
        _dynamic_module(
            "_beanie_cross_mod_book", _MUTUAL_BOOK_SOURCE
        ) as mod_book,
    ):
        Author = mod_author.Author
        Book = mod_book.Book
        assert Author.__pydantic_complete__ is False
        assert Book.__pydantic_complete__ is False

        async with init(Author, Book):
            assert Author.__pydantic_complete__ is True
            assert Book.__pydantic_complete__ is True

            author = await Author(name="Ada").insert()
            book = await Book(title="Notes", writer=author).insert()
            author.featured = book
            await author.save()

            fetched = await Author.get(author.id, fetch_links=True)
            assert fetched is not None
            assert isinstance(fetched.featured, Book)
            assert fetched.featured.title == "Notes"


async def test_cross_module_unlisted_target_still_raises():
    with _dynamic_module(
        "_beanie_cross_mod_profile_unlisted", _PROFILE_SOURCE
    ) as mod_profile:
        Profile = mod_profile.Profile

        with pytest.raises(LinkTargetNotListedError) as caught:
            async with init(Profile):
                pass
        assert "Post" in str(caught.value)
