"""Cascade writes (`link_rule=WriteRules.WRITE`) preserve the revision of
loaded linked documents when `validate_on_save=True` is enabled, while still
validating linked documents and detecting real revision conflicts."""

import pytest
from pydantic import Field, ValidationError

from beanie import Document
from beanie.actions import Insert, before_event
from beanie.exceptions import RevisionConflictError
from beanie.fields import Link, WriteRules
from tests.support.database import init

pytestmark = pytest.mark.feature


class Author(Document):
    name: str

    class Settings:
        use_revision = True
        validate_on_save = True


class Article(Document):
    title: str
    author: Link[Author]
    coauthors: list[Link[Author]] = Field(default_factory=list)

    class Settings:
        use_revision = True
        validate_on_save = True


class Review(Document):
    body: str
    author: Link[Author]

    class Settings:
        validate_on_save = True


class Publisher(Document):
    name: str

    class Settings:
        use_revision = True


class Draft(Document):
    title: str
    publisher: Link[Publisher]
    before_insert_runs: int = 0

    @before_event(Insert)
    def count_before_insert(self):
        self.before_insert_runs += 1

    class Settings:
        use_revision = True
        validate_on_save = True


class TrackedAuthor(Document):
    name: str

    class Settings:
        use_state_management = True
        use_revision = True
        validate_on_save = True


class TrackedArticle(Document):
    title: str
    author: Link[TrackedAuthor]

    class Settings:
        use_state_management = True
        use_revision = True
        validate_on_save = True


@pytest.fixture
async def database():
    async with init(
        Author,
        Article,
        Review,
        Publisher,
        Draft,
        TrackedAuthor,
        TrackedArticle,
    ) as database:
        yield database


async def test_insert_with_write_rule_and_saved_revisioned_link(database):
    author = await Author(name="Ada").insert()
    initial_revision = author.beanie_revision_id
    author.name = "Ada Lovelace"

    article = await Article(title="Notes", author=author).insert(
        link_rule=WriteRules.WRITE
    )

    assert article.id is not None
    assert article.beanie_revision_id is not None
    assert author.beanie_revision_id is not None
    assert author.beanie_revision_id != initial_revision
    assert isinstance(article.author, Author)
    assert article.author.beanie_revision_id == author.beanie_revision_id

    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada Lovelace"
    assert reloaded_author.beanie_revision_id == author.beanie_revision_id

    reloaded_article = await Article.get(article.id, fetch_links=True)
    assert reloaded_article is not None
    assert reloaded_article.title == "Notes"
    assert isinstance(reloaded_article.author, Author)
    assert reloaded_article.author.name == "Ada Lovelace"

    after_insert_article_rev = article.beanie_revision_id
    after_insert_author_rev = article.author.beanie_revision_id
    article.title = "Notes v2"
    article.author.name = "Ada King"
    await article.save(link_rule=WriteRules.WRITE)

    assert article.beanie_revision_id != after_insert_article_rev
    assert article.author.beanie_revision_id != after_insert_author_rev
    reloaded_after_save = await Article.get(article.id, fetch_links=True)
    assert reloaded_after_save is not None
    assert reloaded_after_save.title == "Notes v2"
    assert isinstance(reloaded_after_save.author, Author)
    assert reloaded_after_save.author.name == "Ada King"


async def test_insert_with_write_rule_and_saved_revisioned_link_list(database):
    lead = await Author(name="Ada").insert()
    coauthor = await Author(name="Grace").insert()
    initial_coauthor_revision = coauthor.beanie_revision_id
    coauthor.name = "Grace Hopper"

    article = await Article(
        title="Compilers", author=lead, coauthors=[coauthor]
    ).insert(link_rule=WriteRules.WRITE)

    assert article.id is not None
    assert article.coauthors[0] is coauthor
    assert coauthor.beanie_revision_id != initial_coauthor_revision
    reloaded_coauthor = await Author.get(coauthor.id)
    assert reloaded_coauthor is not None
    assert reloaded_coauthor.name == "Grace Hopper"
    assert reloaded_coauthor.beanie_revision_id == coauthor.beanie_revision_id


async def test_insert_many_with_write_rule_and_saved_revisioned_link(database):
    author = await Author(name="Ada").insert()
    initial_revision = author.beanie_revision_id
    author.name = "Ada Batch"

    first = Article(title="One", author=author)
    second = Article(title="Two", author=author)
    await Article.insert_many([first, second], link_rule=WriteRules.WRITE)

    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada Batch"
    assert reloaded_author.beanie_revision_id != initial_revision
    assert await Article.find_all().count() == 2


async def test_save_with_write_rule_and_revisioned_link(database):
    author = await Author(name="Ada").insert()
    article = await Article(title="Draft", author=author).insert(
        link_rule=WriteRules.WRITE
    )
    loaded = await Article.get(article.id, fetch_links=True)
    assert loaded is not None
    assert isinstance(loaded.author, Author)
    article_rev = loaded.beanie_revision_id
    author_rev = loaded.author.beanie_revision_id

    loaded.title = "Final"
    loaded.author.name = "Ada L."
    await loaded.save(link_rule=WriteRules.WRITE)

    assert loaded.beanie_revision_id != article_rev
    assert loaded.author.beanie_revision_id != author_rev

    reloaded = await Article.get(article.id, fetch_links=True)
    assert reloaded is not None
    assert reloaded.title == "Final"
    assert reloaded.beanie_revision_id == loaded.beanie_revision_id
    assert isinstance(reloaded.author, Author)
    assert reloaded.author.name == "Ada L."
    assert (
        reloaded.author.beanie_revision_id == loaded.author.beanie_revision_id
    )


async def test_replace_with_write_rule_and_revisioned_link(database):
    author = await Author(name="Ada").insert()
    article = await Article(title="Draft", author=author).insert(
        link_rule=WriteRules.WRITE
    )
    loaded = await Article.get(article.id, fetch_links=True)
    assert loaded is not None
    assert isinstance(loaded.author, Author)
    article_rev = loaded.beanie_revision_id
    author_rev = loaded.author.beanie_revision_id

    loaded.title = "Replaced"
    loaded.author.name = "Ada R."
    await loaded.replace(link_rule=WriteRules.WRITE)

    assert loaded.beanie_revision_id != article_rev
    assert loaded.author.beanie_revision_id != author_rev

    reloaded = await Article.get(article.id, fetch_links=True)
    assert reloaded is not None
    assert reloaded.title == "Replaced"
    assert reloaded.beanie_revision_id == loaded.beanie_revision_id
    assert isinstance(reloaded.author, Author)
    assert reloaded.author.name == "Ada R."
    assert (
        reloaded.author.beanie_revision_id == loaded.author.beanie_revision_id
    )


async def test_insert_with_write_rule_parent_without_revision_child_with_revision(
    database,
):
    author = await Author(name="Ada").insert()
    author.name = "Ada Revised"

    review = await Review(body="Solid work", author=author).insert(
        link_rule=WriteRules.WRITE
    )

    assert review.id is not None
    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada Revised"


async def test_state_management_with_revision_and_validate_on_save_write_rule(
    database,
):
    author = await TrackedAuthor(name="Ada").insert()
    initial_author_rev = author.beanie_revision_id
    author.name = "Ada Tracked"

    article = await TrackedArticle(title="Tracked", author=author).insert(
        link_rule=WriteRules.WRITE
    )
    initial_article_rev = article.beanie_revision_id
    assert author.beanie_revision_id != initial_author_rev

    article.title = "Tracked v2"
    await article.save_changes()

    reloaded = await TrackedArticle.get(article.id, fetch_links=True)
    assert reloaded is not None
    assert reloaded.title == "Tracked v2"
    assert reloaded.beanie_revision_id != initial_article_rev
    assert isinstance(reloaded.author, TrackedAuthor)
    assert reloaded.author.name == "Ada Tracked"


async def test_insert_with_write_rule_detects_real_revision_conflict(database):
    author = await Author(name="Ada").insert()
    stale_author = await Author.get(author.id)
    assert stale_author is not None

    author.name = "Ada Updated"
    await author.save()

    stale_author.name = "Ada Stale"
    with pytest.raises(RevisionConflictError) as exc_info:
        await Article(title="Conflict", author=stale_author).insert(
            link_rule=WriteRules.WRITE
        )

    assert "Author" in str(exc_info.value)
    assert str(stale_author.id) in str(exc_info.value)
    assert exc_info.value.beanie_hint is not None
    assert "ignore_revision=True" in exc_info.value.beanie_hint
    assert await Article.find_all().count() == 0
    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada Updated"


async def test_save_and_replace_with_write_rule_detect_real_revision_conflict(
    database,
):
    author = await Author(name="Ada").insert()
    article = await Article(title="Draft", author=author).insert(
        link_rule=WriteRules.WRITE
    )
    stale_for_save = await Article.get(article.id, fetch_links=True)
    stale_for_replace = await Article.get(article.id, fetch_links=True)
    assert stale_for_save is not None
    assert stale_for_replace is not None
    assert isinstance(stale_for_save.author, Author)
    assert isinstance(stale_for_replace.author, Author)

    fresh_author = await Author.get(author.id)
    assert fresh_author is not None
    fresh_author.name = "Ada Concurrent"
    await fresh_author.save()

    stale_for_save.author.name = "Stale Save"
    with pytest.raises(RevisionConflictError) as save_exc:
        await stale_for_save.save(link_rule=WriteRules.WRITE)
    assert "Author" in str(save_exc.value)
    assert str(author.id) in str(save_exc.value)
    assert save_exc.value.beanie_hint is not None
    assert "ignore_revision=True" in save_exc.value.beanie_hint

    stale_for_replace.author.name = "Stale Replace"
    with pytest.raises(RevisionConflictError) as replace_exc:
        await stale_for_replace.replace(link_rule=WriteRules.WRITE)
    assert "Author" in str(replace_exc.value)
    assert str(author.id) in str(replace_exc.value)
    assert replace_exc.value.beanie_hint is not None
    assert "ignore_revision=True" in replace_exc.value.beanie_hint

    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada Concurrent"


async def test_insert_with_write_rule_still_validates_linked_document(
    database,
):
    author = await Author(name="Ada").insert()
    author.name = 12345

    with pytest.raises(ValidationError) as exc_info:
        await Article(title="Bad Link", author=author).insert(
            link_rule=WriteRules.WRITE
        )

    assert type(exc_info.value) is ValidationError
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "string_type"
    assert errors[0]["loc"] == ("author", "name")
    assert await Article.find_all().count() == 0
    reloaded_author = await Author.get(author.id)
    assert reloaded_author is not None
    assert reloaded_author.name == "Ada"


async def test_owner_validate_on_save_validates_linked_document_without_child_setting(
    database,
):
    publisher = await Publisher(name="Press").insert()
    publisher.name = 12345
    draft = Draft(title="Bad Publisher", publisher=publisher)

    with pytest.raises(ValidationError) as exc_info:
        await draft.insert(link_rule=WriteRules.DO_NOTHING)

    assert type(exc_info.value) is ValidationError
    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "string_type"
    assert errors[0]["loc"] == ("publisher", "name")
    assert draft.before_insert_runs == 0
    assert await Draft.find_all().count() == 0
