"""What validation costs, and how much of it is Python callbacks.

pydantic-core validates in Rust, but every custom validator is a Python
function that pydantic calls back into. This script measures:

  A. Beanie's own field types against the plain pydantic type they stand
     in for (one callback per value).
  B. A Document against an equivalent plain model: what the Document-level
     callbacks (_id, fill_back_refs) and Link fields cost per document.
  C. The usual user-written validators, one kind at a time, against the
     same field with no validator and against built-in constraints that
     run in Rust.

Every case validates a dict into a model; cost is microseconds per
`model_validate` call (median of several rounds, perf_counter). Part A and
C use models of FIELDS fields so the per-value cost is visible as
(case - baseline) / FIELDS. Needs a MongoDB only for init_beanie in part B
(BEANIE_BENCH_DSN, default mongodb://localhost:27017, a database
with a new name on every run, bench_validation_<hex>, dropped at the end).

    python scripts/bench_validation.py
"""

import asyncio
import decimal
import gc
import os
import statistics
import time
from collections.abc import Callable
from typing import Annotated, Any, cast

import bson
import pydantic
from bench_database import unique_database_name
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainValidator,
    ValidationInfo,
    WrapValidator,
    create_model,
    field_validator,
    model_validator,
)
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie._odm.utils.parsing import parse_obj
from beanie.fields import (
    BsonBinary,
    DecimalAnnotation,
    Indexed,
    Link,
    PydanticObjectId,
)

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
FIELDS = 10
ROUND_SECONDS = 0.4
ROUNDS = 5
BATCH = 100


def per_call_us(call: Callable[[], object]) -> float:
    """Median microseconds per call. Each round runs the call in batches
    until ROUND_SECONDS have passed, so clock granularity does not matter."""
    samples = []
    for _ in range(ROUNDS):
        gc.collect()
        calls = 0
        start = time.perf_counter()
        while True:
            for _ in range(BATCH):
                call()
            calls += BATCH
            elapsed = time.perf_counter() - start
            if elapsed >= ROUND_SECONDS:
                break
        samples.append(elapsed / calls * 1e6)
    return statistics.median(samples)


def wide_model(annotation: Any, **extra: Any) -> type[BaseModel]:
    fields: dict[str, Any] = {
        f"f{i}": (annotation, ...) for i in range(FIELDS)
    }
    return create_model(
        "Wide",
        __config__=ConfigDict(arbitrary_types_allowed=True),
        **fields,
        **extra,
    )


def wide_raw(value: Any) -> dict[str, Any]:
    return {f"f{i}": value for i in range(FIELDS)}


def measure_model(model: type[BaseModel], raw: dict[str, Any]) -> float:
    validate = model.model_validate
    return per_call_us(lambda: validate(raw))


def row(label: str, total: float, base: float, per: int) -> None:
    extra = total - base
    print(
        f"  {label:<44}{total:>9.2f}{extra:>10.2f}{extra / per:>10.3f}"
        if per
        else f"  {label:<44}{total:>9.2f}"
    )


def header(title: str, unit: str) -> None:
    print(f"\n{title}")
    print(f"  {'case':<44}{'us/doc':>9}{'extra':>10}{unit:>10}")


def part_a() -> None:
    header(
        "A. Beanie field types, 10 fields of the type in one model",
        "us/value",
    )
    oid = bson.ObjectId()
    cases: list[tuple[str, Any, Any, Any, Any]] = [
        # label, plain annotation, plain value, beanie annotation, beanie value
        ("str (reference)", str, "x", str, "x"),
        (
            "PydanticObjectId from ObjectId",
            bson.ObjectId,
            oid,
            PydanticObjectId,
            oid,
        ),
        (
            "DecimalAnnotation from Decimal128",
            decimal.Decimal,
            decimal.Decimal("1.5"),
            DecimalAnnotation,
            bson.Decimal128("1.5"),
        ),
        (
            "DecimalAnnotation from Decimal (pass through)",
            decimal.Decimal,
            decimal.Decimal("1.5"),
            DecimalAnnotation,
            decimal.Decimal("1.5"),
        ),
        (
            "BsonBinary from Binary",
            bson.Binary,
            bson.Binary(b"x"),
            BsonBinary,
            bson.Binary(b"x"),
        ),
        ("Indexed(str)", str, "x", Annotated[str, Indexed()], "x"),
    ]
    for label, plain_type, plain_value, own_type, own_value in cases:
        base = measure_model(wide_model(plain_type), wide_raw(plain_value))
        own = measure_model(wide_model(own_type), wide_raw(own_value))
        row(label, own, base, FIELDS)


class Owner(Document):
    name: str = "owner"

    class Settings:
        name = "owners"


class PlainDoc(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: bson.ObjectId | None = Field(default=None, alias="_id")
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"


class Doc(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"

    class Settings:
        name = "docs"


class DocWithLink(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"
    owner: Link[Owner]

    class Settings:
        name = "docs_with_link"


class DocWithOptionalLink(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"
    owner: Link[Owner] | None = None

    class Settings:
        name = "docs_with_optional_link"


class StatefulDoc(Document):
    a: int = 1
    b: str = "b"
    c: float = 1.5
    d: str = "d"
    e: int = 5
    f: str = "f"
    g: int = 7
    h: str = "h"

    class Settings:
        name = "stateful_docs"
        use_state_management = True


async def part_b() -> None:
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("bench_validation")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[
                Owner,
                Doc,
                DocWithLink,
                DocWithOptionalLink,
                StatefulDoc,
            ],
        )
        oid = bson.ObjectId()
        raw = {"_id": oid}
        ref = bson.DBRef("owners", bson.ObjectId())

        header("B. Document level, 8 plain fields plus _id", "per extra")
        base = per_call_us(lambda: PlainDoc.model_validate(raw))
        row("plain pydantic model (reference)", base, base, 0)
        own = per_call_us(lambda: Doc.model_validate(raw))
        row("Document", own, base, 1)
        with_link = per_call_us(
            lambda: DocWithLink.model_validate({**raw, "owner": ref})
        )
        row("Document with Link[Owner] from DBRef", with_link, own, 1)
        optional = per_call_us(
            lambda: DocWithOptionalLink.model_validate({**raw, "owner": ref})
        )
        row("Document with Link[Owner] | None from DBRef", optional, own, 1)
        no_link = per_call_us(lambda: DocWithOptionalLink.model_validate(raw))
        row("Document with Link | None, link absent", no_link, own, 1)
        print("  (the extra column is against the row named in the reference)")

        header("B2. Whole read path of one row (parse_obj)", "")
        row(
            "parse_obj Document",
            per_call_us(lambda: parse_obj(Doc, raw)),
            0,
            0,
        )
        row(
            "parse_obj Document with state management",
            per_call_us(lambda: parse_obj(StatefulDoc, raw)),
            0,
            0,
        )
        row(
            "parse_obj plain projection model",
            per_call_us(lambda: parse_obj(PlainDoc, raw)),
            0,
            0,
        )

        header("B3. Callbacks called directly (upper bound of their cost)", "")
        row(
            "PydanticObjectId._validate(ObjectId)",
            per_call_us(lambda: PydanticObjectId._validate(oid)),
            0,
            0,
        )
        row(
            "Doc._fill_back_refs(dict), no link fields",
            per_call_us(lambda: Doc._fill_back_refs(raw)),
            0,
            0,
        )
        row(
            "DocWithLink._fill_back_refs(dict), one link",
            per_call_us(lambda: DocWithLink._fill_back_refs(raw)),
            0,
            0,
        )
    finally:
        await client.drop_database(database_name)


def positive(value: int) -> int:
    if value <= 0:
        raise ValueError("must be positive")
    return value


def positive_with_info(value: int, info: ValidationInfo) -> int:
    return positive(value)


def wrap_positive(value: Any, handler: Callable[[Any], Any]) -> int:
    return positive(handler(value))


class BeforeCheck(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def check(cls, data: Any) -> Any:
        return data


class AfterCheck(BaseModel):
    @model_validator(mode="after")
    def check(self) -> "AfterCheck":
        return self


def part_c() -> None:
    header(
        "C. User validators, 10 int fields (or one model validator)",
        "us/call",
    )
    raw = wide_raw(1)
    base = measure_model(wide_model(int), raw)
    row("no validator (reference)", base, base, 0)

    names = [f"f{i}" for i in range(FIELDS)]

    def with_validators(**validators: Any) -> type[BaseModel]:
        namespace: dict[str, Any] = {
            "__annotations__": dict.fromkeys(names, int),
            **validators,
        }
        return cast("type[BaseModel]", type("Wide", (BaseModel,), namespace))

    annotated = {
        "Field(gt=0), built in, runs in Rust": Annotated[int, Field(gt=0)],
        "AfterValidator": Annotated[int, AfterValidator(positive)],
        "BeforeValidator": Annotated[int, BeforeValidator(positive)],
        "WrapValidator": Annotated[int, WrapValidator(wrap_positive)],
        "PlainValidator": Annotated[int, PlainValidator(positive)],
    }
    for label, annotation in annotated.items():
        total = measure_model(wide_model(annotation), raw)
        row(label, total, base, FIELDS)

    decorated = {
        "field_validator after": field_validator(*names, mode="after")(
            lambda cls, value: positive(value)
        ),
        "field_validator before": field_validator(*names, mode="before")(
            lambda cls, value: positive(value)
        ),
        "field_validator after with info": field_validator(
            *names, mode="after"
        )(lambda cls, value, info: positive_with_info(value, info)),
    }
    for label, decorator in decorated.items():
        total = measure_model(with_validators(check=decorator), raw)
        row(label, total, base, FIELDS)

    int_fields: dict[str, Any] = {name: (int, ...) for name in names}
    for label, parent in (
        ("model_validator before (one call per model)", BeforeCheck),
        ("model_validator after (one call per model)", AfterCheck),
    ):
        model = create_model("Wide", __base__=parent, **int_fields)
        row(label, measure_model(model, raw), base, 1)


def main() -> None:
    print(
        f"pydantic {pydantic.VERSION}, "
        f"{FIELDS} fields per wide model, us per model_validate call"
    )
    part_a()
    asyncio.run(part_b())
    part_c()


if __name__ == "__main__":
    main()
