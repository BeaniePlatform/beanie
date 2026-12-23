"""`init_beanie` refuses `Link` and `BackLink` fields declared inside a nested
`BaseModel` at any nesting depth with `ModelError` and a hint to place link
fields at the `Document` root."""

from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from beanie import Document, View, init_beanie
from beanie.exceptions import BeanieError, ModelError
from beanie.fields import BackLink, Link
from tests.support.database import scratch_database

pytestmark = pytest.mark.contract


class TargetNote(Document):
    label: str = ""
    owner: Link["OwnerWithDirectLink"] | None = None
    article: Link["ArticleWithLinksAndPlainPart"] | None = None


class ChainLeaf(Document):
    title: str = ""


class ChainMiddle(Document):
    leaf: Link[ChainLeaf]


class ChainRoot(Document):
    middle: Link[ChainMiddle]


class OwnerWithDirectLink(Document):
    note: Link[TargetNote] | None = None


class DirectLinkPart(BaseModel):
    target: Link[TargetNote]


class OptionalLinkPart(BaseModel):
    target: Link[TargetNote] | None = None


class ListLinkPart(BaseModel):
    targets: list[Link[TargetNote]] = Field(default_factory=list)


class DictLinkPart(BaseModel):
    by_key: dict[str, Link[TargetNote]] = Field(default_factory=dict)


class DirectBackLinkPart(BaseModel):
    notes: BackLink[TargetNote] = Field(
        json_schema_extra={"original_field": "owner"}
    )


class ListBackLinkPart(BaseModel):
    notes: list[BackLink[TargetNote]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "owner"},
    )


class ForwardRefLinkPart(BaseModel):
    target: Link["LateTargetNote"]


class ForwardRefBackLinkPart(BaseModel):
    notes: list[BackLink["LateTargetNote"]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "owner"},
    )


class LateTargetNote(Document):
    label: str = ""
    owner: Link["OwnerWithDirectLink"] | None = None


class AnnotatedInnerLinkPart(BaseModel):
    target: Annotated[Link[TargetNote], Field(description="linked note")]


class AnnotatedInnerBackLinkPart(BaseModel):
    notes: Annotated[
        list[BackLink[TargetNote]],
        Field(
            default_factory=list,
            json_schema_extra={"original_field": "owner"},
        ),
    ]


class InnerLinkPart(BaseModel):
    target: Link[TargetNote]


class OuterWrapperPart(BaseModel):
    inner: InnerLinkPart


class PlainTagPart(BaseModel):
    name: str = ""


class RecursiveTreePart(BaseModel):
    label: str = ""
    children: list["RecursiveTreePart"] = Field(default_factory=list)
    parent: "RecursiveTreePart | None" = None


class RecursiveTreeWithLinkPart(BaseModel):
    label: str = ""
    children: list["RecursiveTreeWithLinkPart"] = Field(default_factory=list)
    target: Link[TargetNote] | None = None


class ArticleWithLinksAndPlainPart(Document):
    title: str = ""
    primary_note: Link[TargetNote] | None = None
    back_notes: list[BackLink[TargetNote]] = Field(
        default_factory=list,
        json_schema_extra={"original_field": "article"},
    )
    tag: PlainTagPart = Field(default_factory=PlainTagPart)


class FolderWithDirectNestedLink(Document):
    nested: DirectLinkPart


class FolderWithOptionalNestedLink(Document):
    nested: OptionalLinkPart = Field(default_factory=OptionalLinkPart)


class FolderWithListNestedLink(Document):
    nested: ListLinkPart = Field(default_factory=ListLinkPart)


class FolderWithDictNestedLink(Document):
    nested: DictLinkPart = Field(default_factory=DictLinkPart)


class FolderWithNestedBackLink(Document):
    nested: DirectBackLinkPart


class FolderWithNestedBackLinkList(Document):
    nested: ListBackLinkPart = Field(default_factory=ListBackLinkPart)


class FolderWithForwardRefNestedLink(Document):
    nested: ForwardRefLinkPart


class FolderWithForwardRefNestedBackLink(Document):
    nested: ForwardRefBackLinkPart = Field(
        default_factory=ForwardRefBackLinkPart
    )


class FolderWithAnnotatedInnerLink(Document):
    nested: AnnotatedInnerLinkPart


class FolderWithAnnotatedInnerBackLink(Document):
    nested: AnnotatedInnerBackLinkPart = Field(
        default_factory=AnnotatedInnerBackLinkPart
    )


class FolderWithDeepNestedLink(Document):
    outer: OuterWrapperPart


class FolderWithListOfNestedModels(Document):
    entries: list[DirectLinkPart] = Field(default_factory=list)


class FolderWithDictOfNestedModels(Document):
    entries: dict[str, DirectLinkPart] = Field(default_factory=dict)


class FolderWithOptionalNestedModel(Document):
    nested: DirectLinkPart | None = None


class FolderWithUnionNestedModel(Document):
    payload: PlainTagPart | DirectLinkPart


class FolderWithAnnotatedNestedModel(Document):
    nested: Annotated[
        DirectLinkPart, Field(description="embedded link holder")
    ]


class FolderWithTupleOfNestedModels(Document):
    entries: tuple[DirectLinkPart, ...] = ()


class FolderWithRecursiveTree(Document):
    root: RecursiveTreePart = Field(default_factory=RecursiveTreePart)


class FolderWithRecursiveTreeLink(Document):
    root: RecursiveTreeWithLinkPart = Field(
        default_factory=RecursiveTreeWithLinkPart
    )


class SummaryViewWithNestedLink(View):
    nested: DirectLinkPart

    class Settings:
        source = OwnerWithDirectLink
        pipeline = []


class SummaryViewWithRootLink(View):
    note: Link[TargetNote] | None = None
    tag: PlainTagPart = Field(default_factory=PlainTagPart)

    class Settings:
        source = OwnerWithDirectLink
        pipeline = []


REFUSED_NESTED_LINK_MODELS = [
    pytest.param(
        FolderWithDirectNestedLink,
        "nested.target",
        "Link",
        id="direct-link-in-nested-model",
    ),
    pytest.param(
        FolderWithOptionalNestedLink,
        "nested.target",
        "Link",
        id="optional-link-in-nested-model",
    ),
    pytest.param(
        FolderWithListNestedLink,
        "nested.targets",
        "Link",
        id="list-of-link-in-nested-model",
    ),
    pytest.param(
        FolderWithDictNestedLink,
        "nested.by_key",
        "Link",
        id="dict-of-link-in-nested-model",
    ),
    pytest.param(
        FolderWithNestedBackLink,
        "nested.notes",
        "BackLink",
        id="direct-backlink-in-nested-model",
    ),
    pytest.param(
        FolderWithNestedBackLinkList,
        "nested.notes",
        "BackLink",
        id="list-of-backlink-in-nested-model",
    ),
    pytest.param(
        FolderWithForwardRefNestedLink,
        "nested.target",
        "Link",
        id="forward-ref-link-in-nested-model",
    ),
    pytest.param(
        FolderWithForwardRefNestedBackLink,
        "nested.notes",
        "BackLink",
        id="forward-ref-backlink-in-nested-model",
    ),
    pytest.param(
        FolderWithAnnotatedInnerLink,
        "nested.target",
        "Link",
        id="annotated-link-in-nested-model",
    ),
    pytest.param(
        FolderWithAnnotatedInnerBackLink,
        "nested.notes",
        "BackLink",
        id="annotated-backlink-in-nested-model",
    ),
    pytest.param(
        FolderWithDeepNestedLink,
        "outer.inner.target",
        "Link",
        id="deeply-nested-model-link",
    ),
    pytest.param(
        FolderWithListOfNestedModels,
        "entries.target",
        "Link",
        id="list-of-nested-models-with-link",
    ),
    pytest.param(
        FolderWithDictOfNestedModels,
        "entries.target",
        "Link",
        id="dict-of-nested-models-with-link",
    ),
    pytest.param(
        FolderWithOptionalNestedModel,
        "nested.target",
        "Link",
        id="optional-nested-model-with-link",
    ),
    pytest.param(
        FolderWithUnionNestedModel,
        "payload.target",
        "Link",
        id="union-containing-nested-model-with-link",
    ),
    pytest.param(
        FolderWithAnnotatedNestedModel,
        "nested.target",
        "Link",
        id="annotated-nested-model-with-link",
    ),
    pytest.param(
        FolderWithTupleOfNestedModels,
        "entries.target",
        "Link",
        id="tuple-of-nested-models-with-link",
    ),
    pytest.param(
        FolderWithRecursiveTreeLink,
        "root.target",
        "Link",
        id="cyclic-nested-model-with-link",
    ),
]


@pytest.fixture
async def database():
    async with scratch_database("nested_links_refused") as database:
        yield database


@pytest.mark.parametrize(
    "model,dotted_path,expected_kind", REFUSED_NESTED_LINK_MODELS
)
async def test_link_or_backlink_in_nested_basemodel_is_refused(
    database, model, dotted_path, expected_kind
):
    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database,
            document_models=[
                TargetNote,
                LateTargetNote,
                OwnerWithDirectLink,
                ArticleWithLinksAndPlainPart,
                model,
            ],
        )

    assert isinstance(caught.value, BeanieError)
    text = str(caught.value)
    assert model.__name__ in text
    assert dotted_path in text
    assert f" {expected_kind} " in text
    assert "BaseModel" in text
    assert "nested" in text.lower() or "embedded" in text.lower()
    hint = caught.value.beanie_hint or ""
    assert hint
    assert "Document" in hint
    assert "root" in hint.lower()


async def test_self_referential_nested_basemodel_without_links_succeeds(
    database,
):
    await init_beanie(
        database=database, document_models=[FolderWithRecursiveTree]
    )
    saved = await FolderWithRecursiveTree(
        root=RecursiveTreePart(
            label="top",
            children=[RecursiveTreePart(label="child")],
        )
    ).insert()
    loaded = await FolderWithRecursiveTree.get(saved.id)
    assert loaded is not None
    assert loaded.root.label == "top"
    assert [child.label for child in loaded.root.children] == ["child"]


async def test_top_level_and_chained_document_links_still_succeed(database):
    await init_beanie(
        database=database,
        document_models=[
            TargetNote,
            OwnerWithDirectLink,
            ArticleWithLinksAndPlainPart,
            ChainLeaf,
            ChainMiddle,
            ChainRoot,
        ],
    )
    leaf = await ChainLeaf(title="end").insert()
    middle = await ChainMiddle(leaf=leaf).insert()
    root = await ChainRoot(middle=middle).insert()
    loaded = await ChainRoot.get(root.id, fetch_links=True)
    assert loaded is not None
    assert isinstance(loaded.middle, ChainMiddle)
    assert isinstance(loaded.middle.leaf, ChainLeaf)
    assert loaded.middle.leaf.title == "end"


async def test_document_with_top_level_links_backlinks_and_plain_nested_basemodel_succeeds(
    database,
):
    await init_beanie(
        database=database,
        document_models=[
            TargetNote,
            OwnerWithDirectLink,
            ArticleWithLinksAndPlainPart,
        ],
    )
    primary = await TargetNote(label="primary").insert()
    article = await ArticleWithLinksAndPlainPart(
        title="guide",
        primary_note=primary,
        tag=PlainTagPart(name="odm"),
    ).insert()
    referencing = await TargetNote(label="back", article=article).insert()

    loaded = await ArticleWithLinksAndPlainPart.get(
        article.id, fetch_links=True
    )
    assert loaded is not None
    assert isinstance(loaded.primary_note, TargetNote)
    assert loaded.primary_note.id == primary.id
    assert [note.id for note in loaded.back_notes] == [referencing.id]
    assert loaded.tag.name == "odm"


async def test_view_with_link_in_nested_basemodel_is_refused(database):
    with pytest.raises(ModelError) as caught:
        await init_beanie(
            database=database,
            document_models=[
                TargetNote,
                OwnerWithDirectLink,
                ArticleWithLinksAndPlainPart,
                SummaryViewWithNestedLink,
            ],
        )

    assert isinstance(caught.value, BeanieError)
    text = str(caught.value)
    assert "SummaryViewWithNestedLink" in text
    assert "nested.target" in text
    assert " Link " in text
    assert "BaseModel" in text
    assert "nested" in text.lower() or "embedded" in text.lower()
    hint = caught.value.beanie_hint or ""
    assert hint
    assert "Document" in hint
    assert "root" in hint.lower()


async def test_view_with_top_level_link_and_plain_nested_basemodel_succeeds(
    database,
):
    await init_beanie(
        database=database,
        document_models=[
            TargetNote,
            OwnerWithDirectLink,
            ArticleWithLinksAndPlainPart,
            SummaryViewWithRootLink,
        ],
    )
