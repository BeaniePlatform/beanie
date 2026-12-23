import sys
import types
from typing import ForwardRef
from uuid import UUID, uuid4

import bson
from pydantic import BaseModel, Field

from beanie import BackLink, Document, Link, UnionDoc, init_beanie
from beanie.odm.fields import ExpressionField
from beanie.odm.operators.find.comparison import Eq

# ---------------------------------------------------------------------------
# Issue #1381: Custom class_id inheritance for UnionDoc and Document subclasses
# ---------------------------------------------------------------------------


class CustomClassIdUnion(UnionDoc):
    class Settings:
        name = "test_v2_b1381_union"
        class_id = "custom_union_type"


class CustomUnionMemberInherited(Document):
    value: str

    class Settings:
        union_doc = CustomClassIdUnion


class CustomUnionMemberOverride(Document):
    value: str

    class Settings:
        union_doc = CustomClassIdUnion
        class_id = "member_own_type"


class CustomClassIdRoot(Document):
    label: str

    class Settings:
        name = "test_v2_b1381_inherit"
        is_root = True
        class_id = "doc_kind"


class CustomClassIdChildPlain(CustomClassIdRoot):
    extra: int = 1


class CustomClassIdChildWithSettings(CustomClassIdRoot):
    tag: str = "x"

    class Settings:
        class_id_value = "custom_child_value"


class CustomClassIdChildOverride(CustomClassIdRoot):
    flag: bool = True

    class Settings:
        class_id = "child_own_kind"


async def test_1381_union_doc_inherits_custom_class_id(db):
    await init_beanie(
        database=db,
        document_models=[
            CustomClassIdUnion,
            CustomUnionMemberInherited,
            CustomUnionMemberOverride,
        ],
    )
    collection = CustomClassIdUnion.get_pymongo_collection()
    await collection.delete_many({})
    try:
        assert (
            CustomUnionMemberInherited.get_settings().class_id
            == "custom_union_type"
        )
        assert (
            CustomUnionMemberOverride.get_settings().class_id
            == "member_own_type"
        )

        member = await CustomUnionMemberInherited(value="hello").insert()
        raw = await collection.find_one({"_id": member.id})
        assert raw is not None
        assert raw.get("custom_union_type") == "CustomUnionMemberInherited"
        assert "_class_id" not in raw

        found = await CustomClassIdUnion.find_all().to_list()
        assert len(found) == 1
        assert isinstance(found[0], CustomUnionMemberInherited)
        assert found[0].value == "hello"
    finally:
        await collection.delete_many({})


async def test_1381_inherited_document_inherits_custom_class_id(db):
    await init_beanie(
        database=db,
        document_models=[
            CustomClassIdRoot,
            CustomClassIdChildPlain,
            CustomClassIdChildWithSettings,
            CustomClassIdChildOverride,
        ],
    )
    collection = CustomClassIdRoot.get_pymongo_collection()
    await collection.delete_many({})
    try:
        assert CustomClassIdChildPlain.get_settings().class_id == "doc_kind"
        assert (
            CustomClassIdChildWithSettings.get_settings().class_id
            == "doc_kind"
        )
        assert (
            CustomClassIdChildOverride.get_settings().class_id
            == "child_own_kind"
        )

        c1 = await CustomClassIdChildPlain(label="a", extra=10).insert()
        c2 = await CustomClassIdChildWithSettings(label="b", tag="t").insert()

        raw1 = await collection.find_one({"_id": c1.id})
        raw2 = await collection.find_one({"_id": c2.id})
        assert raw1 is not None
        assert raw1.get("doc_kind") == (
            "CustomClassIdRoot.CustomClassIdChildPlain"
        )
        assert "_class_id" not in raw1
        assert raw2 is not None
        assert raw2.get("doc_kind") == "custom_child_value"
        assert "_class_id" not in raw2

        found = await CustomClassIdRoot.find_all(with_children=True).to_list()
        assert len(found) == 2
        types_found = {type(doc) for doc in found}
        assert types_found == {
            CustomClassIdChildPlain,
            CustomClassIdChildWithSettings,
        }
    finally:
        await collection.delete_many({})


# ---------------------------------------------------------------------------
# Issue #1261: Nested / Link field names colliding with str methods
# ---------------------------------------------------------------------------


class NestedStrCollision(BaseModel):
    title: str
    count: int
    split: str
    format: str


class LinkedStrCollision(Document):
    title: str
    strip: str
    split: str
    format: str

    class Settings:
        name = "test_v2_b1261_linked"


class OwnerStrCollision(Document):
    label: str
    nested: NestedStrCollision
    linked: Link[LinkedStrCollision]

    class Settings:
        name = "test_v2_b1261_owner"


async def test_1261_str_method_name_collision_on_nested_and_link_fields(db):
    await init_beanie(
        database=db,
        document_models=[LinkedStrCollision, OwnerStrCollision],
    )
    linked_col = LinkedStrCollision.get_pymongo_collection()
    owner_col = OwnerStrCollision.get_pymongo_collection()
    await linked_col.delete_many({})
    await owner_col.delete_many({})
    try:
        # Field expressions must not be shadowed by str methods
        expr_nested_title = OwnerStrCollision.nested.title == "Alpha"
        assert isinstance(expr_nested_title, Eq)
        assert expr_nested_title == {"nested.title": "Alpha"}

        assert isinstance(OwnerStrCollision.nested.count == 3, Eq)
        assert isinstance(OwnerStrCollision.nested.split == "sep", Eq)
        assert isinstance(OwnerStrCollision.nested.format == "md", Eq)

        expr_linked_title = OwnerStrCollision.linked.title == "LinkedTitle"
        assert isinstance(expr_linked_title, Eq)
        assert expr_linked_title == {"linked.title": "LinkedTitle"}

        assert isinstance(OwnerStrCollision.linked.strip == "s", Eq)
        assert isinstance(OwnerStrCollision.linked.split == "x", Eq)
        assert isinstance(OwnerStrCollision.linked.format == "txt", Eq)

        # Normal str methods still work when attribute is NOT a model field
        assert OwnerStrCollision.nested.upper() == "NESTED"
        assert OwnerStrCollision.linked.upper() == "LINKED"
        assert OwnerStrCollision.label.title() == "Label"

        # End-to-end MongoDB queries using colliding field names
        linked_doc = await LinkedStrCollision(
            title="LinkedTitle", strip="s", split="x", format="txt"
        ).insert()
        owner_doc = await OwnerStrCollision(
            label="main",
            nested=NestedStrCollision(
                title="Alpha", count=3, split="sep", format="md"
            ),
            linked=linked_doc,
        ).insert()

        by_nested = await OwnerStrCollision.find(
            OwnerStrCollision.nested.title == "Alpha",
            OwnerStrCollision.nested.count == 3,
        ).to_list()
        assert len(by_nested) == 1
        assert by_nested[0].id == owner_doc.id

        by_linked = await OwnerStrCollision.find(
            OwnerStrCollision.linked.title == "LinkedTitle",
            fetch_links=True,
        ).to_list()
        assert len(by_linked) == 1
        assert by_linked[0].id == owner_doc.id
        assert by_linked[0].linked.title == "LinkedTitle"
    finally:
        await owner_col.delete_many({})
        await linked_col.delete_many({})


# ---------------------------------------------------------------------------
# Issue #1035: Cross-module string forward references for Link['OtherDoc']
# ---------------------------------------------------------------------------


async def test_1035_cross_module_forward_ref_link(db):
    mod_a_name = "_test_v2_b1035_mod_author"
    mod_b_name = "_test_v2_b1035_mod_post"

    mod_a = types.ModuleType(mod_a_name)
    mod_b = types.ModuleType(mod_b_name)
    sys.modules[mod_a_name] = mod_a
    sys.modules[mod_b_name] = mod_b

    code_a = """
from typing import Optional
from beanie import Document, Link

class CrossModAuthor(Document):
    name: str
    favorite_post: Optional[Link["CrossModPost"]] = None

    class Settings:
        name = "test_v2_b1035_authors"
"""
    code_b = """
from typing import Optional
from beanie import Document, Link

class CrossModPost(Document):
    title: str
    author: Optional[Link["CrossModAuthor"]] = None

    class Settings:
        name = "test_v2_b1035_posts"
"""
    exec(compile(code_a, mod_a_name, "exec"), mod_a.__dict__)
    exec(compile(code_b, mod_b_name, "exec"), mod_b.__dict__)

    CrossModAuthor = mod_a.CrossModAuthor
    CrossModPost = mod_b.CrossModPost

    try:
        await init_beanie(
            database=db,
            document_models=[CrossModAuthor, CrossModPost],
        )
        await CrossModAuthor.get_pymongo_collection().delete_many({})
        await CrossModPost.get_pymongo_collection().delete_many({})

        assert CrossModAuthor.__pydantic_complete__ is True
        assert CrossModPost.__pydantic_complete__ is True

        # ExpressionField._resolve_field resolves ForwardRef via DocsRegistry
        resolved = ExpressionField._resolve_field(
            Link[ForwardRef("CrossModPost")]
        )
        assert resolved.model_class is CrossModPost
        assert resolved.is_link is True

        # Accessing field on forward-referenced Link works (even colliding with str.title)
        expr = CrossModAuthor.favorite_post.title == "First Post"
        assert isinstance(expr, Eq)
        assert expr == {"favorite_post.title": "First Post"}

        post = await CrossModPost(title="First Post").insert()
        author = await CrossModAuthor(
            name="Alice", favorite_post=post
        ).insert()

        fetched = await CrossModAuthor.find_one(
            CrossModAuthor.id == author.id, fetch_links=True
        )
        assert fetched is not None
        assert isinstance(fetched.favorite_post, CrossModPost)
        assert fetched.favorite_post.title == "First Post"
    finally:
        if getattr(CrossModAuthor, "_document_settings", None) is not None:
            await CrossModAuthor.get_pymongo_collection().delete_many({})
        if getattr(CrossModPost, "_document_settings", None) is not None:
            await CrossModPost.get_pymongo_collection().delete_many({})
        sys.modules.pop(mod_a_name, None)
        sys.modules.pop(mod_b_name, None)


# ---------------------------------------------------------------------------
# Issue #825: Document with UUID as id and Link/BackLink
# ---------------------------------------------------------------------------


class UUIDTarget(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str
    owner: BackLink["UUIDOwner"] | None = Field(
        default=None, json_schema_extra={"original_field": "target"}
    )
    list_owners: list[BackLink["UUIDOwner"]] = Field(
        default_factory=list, json_schema_extra={"original_field": "targets"}
    )

    class Settings:
        name = "test_v2_b825_target"


class UUIDOwner(Document):
    id: UUID = Field(default_factory=uuid4)
    title: str
    target: Link[UUIDTarget]
    targets: list[Link[UUIDTarget]] = Field(default_factory=list)

    class Settings:
        name = "test_v2_b825_owner"


async def test_825_uuid_id_link_and_backlink_fetch(db):
    await init_beanie(
        database=db,
        document_models=[UUIDTarget, UUIDOwner],
    )
    target_col = UUIDTarget.get_pymongo_collection()
    owner_col = UUIDOwner.get_pymongo_collection()
    await target_col.delete_many({})
    await owner_col.delete_many({})
    try:
        t1 = await UUIDTarget(name="target-1").insert()
        t2 = await UUIDTarget(name="target-2").insert()
        owner = await UUIDOwner(
            title="owner-1", target=t1, targets=[t1, t2]
        ).insert()

        raw_target = await target_col.find_one({"_id": bson.Binary.from_uuid(t1.id)})
        raw_owner = await owner_col.find_one({"_id": bson.Binary.from_uuid(owner.id)})
        assert raw_target is not None
        assert raw_owner is not None
        assert isinstance(raw_owner["target"], bson.DBRef)
        assert raw_owner["target"].id == raw_target["_id"]

        fetched_owner = await UUIDOwner.find_one(
            UUIDOwner.id == owner.id, fetch_links=True
        )
        assert fetched_owner is not None
        assert isinstance(fetched_owner.target, UUIDTarget)
        assert fetched_owner.target.id == t1.id
        assert fetched_owner.target.name == "target-1"
        assert {x.id for x in fetched_owner.targets} == {t1.id, t2.id}

        fetched_target = await UUIDTarget.find_one(
            UUIDTarget.id == t1.id, fetch_links=True
        )
        assert fetched_target is not None
        assert isinstance(fetched_target.owner, UUIDOwner)
        assert fetched_target.owner.id == owner.id
        assert len(fetched_target.list_owners) == 1
        assert fetched_target.list_owners[0].id == owner.id

        # Also check unfetched Link.fetch()
        unfetched_owner = await UUIDOwner.get(owner.id)
        assert unfetched_owner is not None
        assert isinstance(unfetched_owner.target, Link)
        resolved_target = await unfetched_owner.target.fetch()
        assert isinstance(resolved_target, UUIDTarget)
        assert resolved_target.id == t1.id
    finally:
        await owner_col.delete_many({})
        await target_col.delete_many({})


# ---------------------------------------------------------------------------
# Issue #945: Link on aliased field (Field(alias=...))
# ---------------------------------------------------------------------------


class AliasedLinkTarget(Document):
    name: str

    class Settings:
        name = "test_v2_b945_target"


class AliasedLinkOwner(Document):
    target: Link[AliasedLinkTarget] = Field(alias="target_alias")
    opt_target: Link[AliasedLinkTarget] | None = Field(
        default=None, alias="opt_target_alias"
    )
    targets: list[Link[AliasedLinkTarget]] = Field(
        default_factory=list, alias="targets_alias"
    )

    class Settings:
        name = "test_v2_b945_owner"


async def test_945_aliased_link_encoding_and_fetch_links(db):
    await init_beanie(
        database=db,
        document_models=[AliasedLinkTarget, AliasedLinkOwner],
    )
    target_col = AliasedLinkTarget.get_pymongo_collection()
    owner_col = AliasedLinkOwner.get_pymongo_collection()
    await target_col.delete_many({})
    await owner_col.delete_many({})
    try:
        t1 = await AliasedLinkTarget(name="one").insert()
        t2 = await AliasedLinkTarget(name="two").insert()

        owner = await AliasedLinkOwner(
            target_alias=t1,
            opt_target_alias=t2,
            targets_alias=[t1, t2],
        ).insert()

        # Must serialize as DBRef in MongoDB, not embedded Documents
        raw = await owner_col.find_one({"_id": owner.id})
        assert raw is not None
        assert isinstance(raw["target_alias"], bson.DBRef)
        assert isinstance(raw["opt_target_alias"], bson.DBRef)
        assert isinstance(raw["targets_alias"], list)
        assert all(isinstance(r, bson.DBRef) for r in raw["targets_alias"])

        fetched = await AliasedLinkOwner.find_one(
            AliasedLinkOwner.id == owner.id, fetch_links=True
        )
        assert fetched is not None
        assert isinstance(fetched.target, AliasedLinkTarget)
        assert fetched.target.name == "one"
        assert isinstance(fetched.opt_target, AliasedLinkTarget)
        assert fetched.opt_target.name == "two"
        assert {t.name for t in fetched.targets} == {"one", "two"}

        # Optional aliased link with None value
        owner_none = await AliasedLinkOwner(
            target_alias=t1,
            opt_target_alias=None,
            targets_alias=[],
        ).insert()
        fetched_none = await AliasedLinkOwner.find_one(
            AliasedLinkOwner.id == owner_none.id, fetch_links=True
        )
        assert fetched_none is not None
        assert isinstance(fetched_none.target, AliasedLinkTarget)
        assert fetched_none.opt_target is None
        assert fetched_none.targets == []
    finally:
        await owner_col.delete_many({})
        await target_col.delete_many({})
