"""Links with non-ObjectId targets, BackLink behavior, optional/dangling/null/absent
links, and polymorphic table exports in Frame (FC-28, FC-61, FC-66, FC-67)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pandas as pd
import polars as pl
import pyarrow as pa
import pytest
from bson import Binary, DBRef
from pydantic import Field

from beanie import Document, agg
from beanie.fields import BackLink, Link, WriteRules
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.scenario


class UuidTarget(Document):
    id: UUID = Field(default_factory=uuid4)
    code: str


class UuidHolder(Document):
    name: str
    target: Link[UuidTarget]


class IntTarget(Document):
    id: int
    code: str


class IntHolder(Document):
    name: str
    target: Link[IntTarget]


class StrTarget(Document):
    id: str
    code: str


class StrHolder(Document):
    name: str
    target: Link[StrTarget]


class Author(Document):
    id: UUID = Field(default_factory=uuid4)
    name: str
    books: list[BackLink[Book]] = Field(
        default_factory=list, json_schema_extra={"original_field": "author"}
    )


class Book(Document):
    title: str
    author: Link[Author]


class LinkTarget(Document):
    code: str


class OptionalLinkHolder(Document):
    name: str
    target: Link[LinkTarget] | None = None


class Vehicle(Document):
    color: str

    class Settings:
        is_root = True


class Car(Vehicle):
    doors: int


class Truck(Vehicle):
    payload_kg: float


async def test_links_to_non_objectid_targets_in_frame():
    """FC-28: Link to UUID, int, and str targets with links=True and links=False."""
    async with init(
        UuidTarget,
        UuidHolder,
        IntTarget,
        IntHolder,
        StrTarget,
        StrHolder,
    ):
        u_id = UUID("20000000-0000-4000-8000-000000000001")
        u_target = UuidTarget(id=u_id, code="U-1")
        await UuidHolder(name="u_hold", target=u_target).insert(
            link_rule=WriteRules.WRITE
        )

        i_target = IntTarget(id=42, code="I-42")
        await IntHolder(name="i_hold", target=i_target).insert(
            link_rule=WriteRules.WRITE
        )

        s_target = StrTarget(id="str-7", code="S-7")
        await StrHolder(name="s_hold", target=s_target).insert(
            link_rule=WriteRules.WRITE
        )

        cases = [
            (UuidHolder, "U-1", Binary.from_uuid(u_id)),
            (IntHolder, "I-42", 42),
            (StrHolder, "S-7", "str-7"),
        ]
        for holder_cls, expected_code, filter_id in cases:
            opened = await Frame(holder_cls).select("target.code").to_list()
            assert [r["target"]["code"] for r in opened] == [expected_code]

            raw = (
                await Frame(holder_cls, links=False)
                .filter({"target._id": filter_id})
                .to_list()
            )
            assert len(raw) == 1
            assert isinstance(raw[0]["target"], DBRef)
            assert raw[0]["target"].id == filter_id


async def test_backlink_model_in_frame_and_explicit_lookup():
    """FC-61: BackLink on UUID-keyed Author in Frame + explicit lookup(Book)."""
    async with init(Author, Book):
        author_id = UUID("30000000-0000-4000-8000-000000000001")
        author = await Author(id=author_id, name="Ada").insert()
        await Book(title="Notes", author=author).insert()
        await Book(title="Engines", author=author).insert()

        cols = Frame(Author).columns
        assert "_id" in cols
        assert "name" in cols

        rows = await Frame(Author).to_list()
        assert len(rows) == 1
        assert rows[0]["name"] == "Ada"

        looked_up = (
            await Frame(Author)
            .lookup(
                Book,
                left_on="_id",
                right_on="author.$id",
                as_="authored",
            )
            .to_list()
        )
        assert len(looked_up) == 1
        assert sorted(b["title"] for b in looked_up[0]["authored"]) == [
            "Engines",
            "Notes",
        ]


async def test_optional_dangling_null_and_absent_links_preserve_all_rows():
    """FC-66: Live, dangling DBRef, explicit None, and absent link rows."""
    async with init(LinkTarget, OptionalLinkHolder):
        live_target = await LinkTarget(code="LIVE").insert()
        doomed_target = await LinkTarget(code="GONE").insert()

        await OptionalLinkHolder(name="a_live", target=live_target).insert()
        await OptionalLinkHolder(
            name="b_dangling", target=doomed_target
        ).insert()
        await doomed_target.delete()
        await OptionalLinkHolder(name="c_none", target=None).insert()
        await OptionalLinkHolder.get_pymongo_collection().insert_one(
            {"name": "d_absent"}
        )

        selected = (
            await Frame(OptionalLinkHolder)
            .select("name", "target.code")
            .sort("name")
            .to_list()
        )
        assert [r["name"] for r in selected] == [
            "a_live",
            "b_dangling",
            "c_none",
            "d_absent",
        ]
        by_name = {r["name"]: r for r in selected}
        assert by_name["a_live"]["target"] == {"code": "LIVE"}
        for missing_name in ("b_dangling", "c_none", "d_absent"):
            assert "code" not in by_name[missing_name].get("target", {})

        grouped = (
            await Frame(OptionalLinkHolder)
            .group_by("target.code")
            .agg(n=agg.Count())
            .to_list()
        )
        counts = {r["code"]: r["n"] for r in grouped}
        assert counts == {"LIVE": 1, None: 3}

        raw = (
            await Frame(OptionalLinkHolder, links=False)
            .select("name", "target")
            .sort("name")
            .to_list()
        )
        raw_by_name = {r["name"]: r for r in raw}
        assert isinstance(raw_by_name["a_live"]["target"], DBRef)
        assert isinstance(raw_by_name["b_dangling"]["target"], DBRef)
        assert raw_by_name["c_none"]["target"] is None
        assert "target" not in raw_by_name["d_absent"]


async def test_polymorphic_hierarchy_exports_disjoint_subclass_columns():
    """FC-67: Polymorphic Vehicle -> Car, Truck exports to pandas/polars/arrow."""
    async with init(Vehicle, Car, Truck):
        await Car(color="blue", doors=4).insert()
        await Truck(color="red", payload_kg=2500.5).insert()

        frame = Frame(Vehicle).sort("color")

        pdf = await frame.to_pandas()
        assert isinstance(pdf, pd.DataFrame)
        assert {"_class_id", "color", "doors", "payload_kg"}.issubset(
            pdf.columns
        )
        assert pdf["color"].tolist() == ["blue", "red"]
        assert pdf["doors"].iloc[0] == 4
        assert pd.isna(pdf["doors"].iloc[1])
        assert pd.isna(pdf["payload_kg"].iloc[0])
        assert pdf["payload_kg"].iloc[1] == 2500.5

        pldf = await frame.to_polars()
        assert isinstance(pldf, pl.DataFrame)
        assert {"_class_id", "color", "doors", "payload_kg"}.issubset(
            pldf.columns
        )
        assert pldf["color"].to_list() == ["blue", "red"]
        assert pldf["doors"].to_list() == [4, None]
        assert pldf["payload_kg"].to_list() == [None, 2500.5]

        arrow_tbl = await frame.to_arrow()
        assert isinstance(arrow_tbl, pa.Table)
        assert {"_class_id", "color", "doors", "payload_kg"}.issubset(
            arrow_tbl.column_names
        )
        assert arrow_tbl["color"].to_pylist() == ["blue", "red"]
        assert arrow_tbl["doors"].to_pylist() == [4, None]
        assert arrow_tbl["payload_kg"].to_pylist() == [None, 2500.5]
