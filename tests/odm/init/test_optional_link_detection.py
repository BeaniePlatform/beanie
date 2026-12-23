import operator
from typing import Any, Optional

import pytest
from pydantic import Field

from beanie import Document, init_beanie
from beanie.fields import BackLink, Link
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature


class Publisher(Document):
    name: str


_OPTIONAL_PUBLISHER_LINK: Any = operator.getitem(Optional, Link[Publisher])
_OPTIONAL_PUBLISHER_LINKS: Any = operator.getitem(
    Optional, list[Link[Publisher]]
)
_OPTIONAL_BACK_LINK: Any = operator.getitem(
    Optional, BackLink["TypingPartner"]
)
_OPTIONAL_BACK_LINKS: Any = operator.getitem(
    Optional, list[BackLink["TypingPartner"]]
)


class TypingOptionalCatalog(Document):
    primary_publisher: _OPTIONAL_PUBLISHER_LINK = None
    partner_publishers: _OPTIONAL_PUBLISHER_LINKS = None


class PipeOptionalCatalog(Document):
    primary_publisher: Link[Publisher] | None = None
    partner_publishers: list[Link[Publisher]] | None = None


class TypingOptionalBackTarget(Document):
    single_source: _OPTIONAL_BACK_LINK = Field(
        default=None,
        json_schema_extra={"original_field": "single_target"},
    )
    many_sources: _OPTIONAL_BACK_LINKS = Field(
        default=None,
        json_schema_extra={"original_field": "many_target"},
    )


class TypingPartner(Document):
    single_target: Link[TypingOptionalBackTarget]
    many_target: Link[TypingOptionalBackTarget]


class PipeOptionalBackTarget(Document):
    single_source: BackLink["PipeBackPartner"] | None = Field(
        default=None,
        json_schema_extra={"original_field": "single_target"},
    )
    many_sources: list[BackLink["PipeBackPartner"]] | None = Field(
        default=None,
        json_schema_extra={"original_field": "many_target"},
    )


class PipeBackPartner(Document):
    single_target: Link[PipeOptionalBackTarget]
    many_target: Link[PipeOptionalBackTarget]


async def test_optional_link_fields_detected_for_both_union_syntaxes() -> None:
    async with scratch_database("optlink") as database:
        result = await init_beanie(
            database=database,
            document_models=[
                Publisher,
                TypingOptionalCatalog,
                PipeOptionalCatalog,
            ],
        )
        try:
            expected = {"primary_publisher", "partner_publishers"}
            assert (
                set(TypingOptionalCatalog.beanie_links.fields.keys())
                == expected
            )
            assert (
                set(PipeOptionalCatalog.beanie_links.fields.keys()) == expected
            )
        finally:
            await result.close()


async def test_optional_back_link_fields_detected_for_both_syntaxes() -> None:
    async with scratch_database("optback") as database:
        result = await init_beanie(
            database=database,
            document_models=[
                TypingOptionalBackTarget,
                TypingPartner,
                PipeOptionalBackTarget,
                PipeBackPartner,
            ],
        )
        try:
            expected = {"single_source", "many_sources"}
            assert (
                set(TypingOptionalBackTarget.beanie_links.fields.keys())
                == expected
            )
            assert (
                set(PipeOptionalBackTarget.beanie_links.fields.keys())
                == expected
            )
        finally:
            await result.close()
