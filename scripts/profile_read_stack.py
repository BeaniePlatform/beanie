"""Where the time of a bulk read goes, layer by layer, and what-if numbers.

Reads N documents with `find_all().to_list()` and splits the time into:

  wire     network, server, the async driver (documents fetched undecoded)
  decode   bson to Python dicts (pymongo C extension)
  pydantic pydantic-core validation of the same fields in a plain model
  types    Beanie field types on top of that (ObjectId, Decimal128, Link)
  before   the fill_back_refs model validator
  init     Document.__init__ and its collection check
  private  per-instance private attribute setup (pydantic) and the rest
  dispatch parse_obj around model_validate, and state tracking
  gc       garbage collector, measured as the same loop with it on and off

Every Python layer is measured on documents already in memory with the
collector switched off, so the pieces add up; "gc" is the extra cost of the
collector in the same loop. The what-if section patches one thing at a time
onto the real class and measures the whole Python layer again.

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017),
a database with a new name on every run (profile_read_<hex>), dropped at
the end. BEANIE_BENCH_DOCS sets N.

    python scripts/profile_read_stack.py
"""

import asyncio
import datetime
import decimal
import gc
import os
import statistics
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import bson
from bench_database import unique_database_name
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    create_model,
    model_validator,
)
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie._odm import binding
from beanie._odm.utils.parsing import parse_obj
from beanie.fields import DecimalAnnotation, Link, PydanticObjectId

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
DOCS = int(os.environ.get("BEANIE_BENCH_DOCS", "5000"))
ROUNDS = 7


class Owner(Document):
    name: str = "owner"

    class Settings:
        name = "stack_owners"


class Address(BaseModel):
    city: str
    zip: str


class Product(Document):
    name: str
    price: DecimalAnnotation
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: Link[Owner] | None = None

    class Settings:
        name = "stack_products"


class Tracked(Document):
    name: str
    price: DecimalAnnotation
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: Link[Owner] | None = None

    class Settings:
        name = "stack_tracked"
        use_state_management = True


class PlainFields(BaseModel):
    """Same fields with plain pydantic types only."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: bson.ObjectId | None = Field(default=None, alias="_id")
    revision_id: str | None = None
    name: str
    price: decimal.Decimal
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: bson.DBRef | None = None


class OwnTypes(BaseModel):
    """Same fields with Beanie's types, nothing else."""

    id: PydanticObjectId | None = Field(default=None, alias="_id")
    revision_id: str | None = None
    name: str
    price: DecimalAnnotation
    quantity: int
    ratio: float
    active: bool
    tags: list[str]
    created: datetime.datetime
    address: Address
    notes: str | None = None
    owner: Link[Owner] | None = None


class WithBefore(OwnTypes):
    @model_validator(mode="before")
    @classmethod
    def fill_back_refs(cls, values: Any) -> Any:
        return Product._fill_back_refs(values)


class WithInit(WithBefore):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        Product.get_pymongo_collection()


Timer = Callable[[], object]


def median_seconds(call: Timer) -> float:
    samples = []
    for _ in range(ROUNDS):
        start = time.perf_counter()
        call()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


async def median_seconds_async(call: Callable[[], Awaitable[object]]) -> float:
    samples = []
    for _ in range(ROUNDS):
        gc.collect()
        start = time.perf_counter()
        await call()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def gc_off(call: Timer) -> float:
    gc.collect()
    gc.disable()
    try:
        return median_seconds(call)
    finally:
        gc.enable()


def gc_on(call: Timer) -> float:
    gc.collect()
    return median_seconds(call)


@contextmanager
def patched(cls: type, name: str, value: Any) -> Iterator[None]:
    had = name in cls.__dict__
    old = cls.__dict__.get(name)
    setattr(cls, name, value)
    try:
        yield
    finally:
        if had:
            setattr(cls, name, old)
        else:
            delattr(cls, name)


def make_products(count: int) -> list[Product]:
    owner = bson.ObjectId()
    base = datetime.datetime(2026, 1, 1)
    return [
        Product(
            name=f"product {i}",
            price=decimal.Decimal(f"{i}.25"),
            quantity=i,
            ratio=i / 7,
            active=i % 2 == 0,
            tags=["a", "b", "c"],
            created=base + datetime.timedelta(minutes=i),
            address=Address(city="city", zip="12345"),
            owner=Link(bson.DBRef("stack_owners", owner), Owner),
        )
        for i in range(count)
    ]


def line(label: str, seconds: float, total: float) -> None:
    print(
        f"  {label:<34}{seconds:>9.4f} s{seconds / total * 100:>7.1f} %"
        f"{seconds / DOCS * 1e6:>9.2f} us/doc"
    )


async def main() -> None:
    client: AsyncMongoClient[dict[str, object]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("profile_read")
    try:
        await init_beanie(
            database=client[database_name],
            document_models=[Owner, Product, Tracked],
        )
        await Product.insert_many(make_products(DOCS))
        collection = Product.get_pymongo_collection()
        raw_collection = collection.with_options(
            codec_options=CodecOptions(document_class=RawBSONDocument)
        )

        # End to end, and the driver on its own.
        total = await median_seconds_async(
            lambda: Product.find_all().to_list()
        )
        driver = await median_seconds_async(
            lambda: collection.find({}).to_list()
        )
        raw_docs = await raw_collection.find({}).to_list()
        wire_plus_decode = driver
        decode = gc_off(lambda: [bson.decode(doc.raw) for doc in raw_docs])
        wire = max(wire_plus_decode - decode, 0.0)
        docs: list[dict[str, Any]] = await collection.find({}).to_list()
        plain_docs = [
            {**doc, "price": doc["price"].to_decimal(), "owner": doc["owner"]}
            for doc in docs
        ]

        # Python layer, collector off so the pieces add up.
        def run(model: type[BaseModel], data: list[dict[str, Any]]) -> Timer:
            validate = model.model_validate
            return lambda: [validate(item) for item in data]

        t_plain = gc_off(run(PlainFields, plain_docs))
        t_types = gc_off(run(OwnTypes, docs))
        t_before = gc_off(run(WithBefore, docs))
        t_init = gc_off(run(WithInit, docs))
        t_real = gc_off(run(Product, docs))
        t_parse = gc_off(lambda: [parse_obj(Product, item) for item in docs])
        t_parse_gc = gc_on(lambda: [parse_obj(Product, item) for item in docs])

        t_tracked = gc_off(lambda: [parse_obj(Tracked, i) for i in docs])

        def own_type_cost(field: str, annotation: Any, data: Any) -> float:
            model = create_model(
                "One", __base__=PlainFields, **{field: annotation}
            )
            return gc_off(run(model, data)) - t_plain

        own_id = own_type_cost(
            "id",
            (PydanticObjectId | None, Field(default=None, alias="_id")),
            plain_docs,
        )
        own_price = own_type_cost("price", (DecimalAnnotation, ...), docs)
        own_owner = own_type_cost(
            "owner", (Link[Owner] | None, None), plain_docs
        )

        whole = wire + decode + t_parse_gc
        print(
            f"{DOCS} documents, median of {ROUNDS}. "
            f"End to end find_all().to_list(): {total:.4f} s "
            f"({total / DOCS * 1e6:.1f} us/doc)"
        )
        print(
            f"Sum of the layers below: {whole:.4f} s "
            f"(the difference to end to end is rounding between runs)\n"
        )
        print("Stack of the read of one Document (percent of the sum)")
        line("wire: network, server, async driver", wire, whole)
        line("decode: bson to dicts (C)", decode, whole)
        line("pydantic-core, plain types", t_plain, whole)
        line(
            "Beanie types (ObjectId, Decimal, Link)", t_types - t_plain, whole
        )
        line("  of it: _id as PydanticObjectId", own_id, whole)
        line("  of it: price as Decimal128 to Decimal", own_price, whole)
        line("  of it: owner as Link", own_owner, whole)
        line("fill_back_refs validator", t_before - t_types, whole)
        line("Document.__init__ and its check", t_init - t_before, whole)
        line("private attrs and the rest of Document", t_real - t_init, whole)
        line("parse_obj dispatch and save_state", t_parse - t_real, whole)
        line("garbage collector", t_parse_gc - t_parse, whole)
        print(
            f"\nWith state management on, the same read costs "
            f"{t_tracked - t_parse:+.4f} s more ("
            f"{(t_tracked - t_parse) / DOCS * 1e6:+.2f} us/doc, snapshot of "
            f"the document, phase 3)."
        )

        await what_if(docs, whole, t_init - t_before)
    finally:
        await client.drop_database(database_name)


async def what_if(
    docs: list[dict[str, Any]], whole: float, init_cost: float
) -> None:
    print(
        "\nWhat-if: one change at a time on the real Product, Python layer "
        "of the read (collector off), saving against the same loop unpatched"
    )
    base = gc_off(lambda: [parse_obj(Product, item) for item in docs])
    names = list(Product.__private_attributes__)
    calls = {"n": 0}

    def lean_post_init(self: Any, context: Any) -> None:
        calls["n"] += 1
        object.__setattr__(self, "__pydantic_private__", dict.fromkeys(names))

    def init_cheap_check(self: Any, *args: Any, **kwargs: Any) -> None:
        BaseModel.__init__(self, *args, **kwargs)
        if binding.settings_of(type(self)) is None:
            raise RuntimeError("not initialised")

    simple = {
        Product: Product.get_model_type().name == "Document"
        and not binding.family_of(Product).inited
    }

    tracks = Product.use_state_management()

    def plan_parse(model: type[Product], data: dict[str, Any]) -> BaseModel:
        if simple.get(model):
            result = model.model_validate(data)
            result.beanie_state._record()
            return result
        return parse_obj(model, data)

    def plan_parse_no_state(
        model: type[Product], data: dict[str, Any]
    ) -> BaseModel:
        if simple.get(model):
            result = model.model_validate(data)
            if tracks:
                result.beanie_state._record()
            return result
        return parse_obj(model, data)

    def measure_with(name: str, value: Any) -> float:
        with patched(Product, name, value):
            return gc_off(lambda: [parse_obj(Product, i) for i in docs])

    rows: list[tuple[str, float]] = [
        (
            "lean model_post_init for private attrs",
            measure_with("model_post_init", lean_post_init),
        ),
        (
            "__init__ with a one-attribute check",
            measure_with("__init__", init_cheap_check),
        ),
        (
            "no __init__ override at all (from the stack)",
            base - init_cost,
        ),
        (
            "parse_obj replaced by a cached plan",
            gc_off(lambda: [plan_parse(Product, i) for i in docs]),
        ),
        (
            "plan, and no DocumentState when tracking is off",
            gc_off(lambda: [plan_parse_no_state(Product, i) for i in docs]),
        ),
    ]
    print(f"  {'option':<44}{'now':>9}{'after':>9}{'saved':>9}{'of read':>9}")
    for label, seconds in rows:
        saved = base - seconds
        print(
            f"  {label:<44}{base:>8.4f}s{seconds:>8.4f}s{saved:>8.4f}s"
            f"{saved / whole * 100:>8.1f}%"
        )
    print(f"  (lean model_post_init ran {calls['n']} times)")

    # Collector: a read with it paused, the only global-side-effect option.
    async def paused_read() -> list[Product]:
        gc.disable()
        try:
            return await Product.find_all().to_list()
        finally:
            gc.enable()

    with_gc = await median_seconds_async(lambda: Product.find_all().to_list())
    without_gc = await median_seconds_async(paused_read)
    saved = with_gc - without_gc
    print(
        f"  {'collector paused during the read':<44}{with_gc:>8.4f}s"
        f"{without_gc:>8.4f}s{saved:>8.4f}s{saved / whole * 100:>8.1f}%"
    )

    # Floor for the _id validator: building the object alone.
    oid = bson.ObjectId()
    floor = gc_off(lambda: [PydanticObjectId(oid) for _ in range(DOCS)])
    own = gc_off(
        lambda: [PydanticObjectId._validate(oid) for _ in range(DOCS)]
    )
    print(
        f"\n_id: PydanticObjectId(oid) alone {floor / DOCS * 1e6:.2f} us, "
        f"through _validate {own / DOCS * 1e6:.2f} us per document; a Rust "
        f"validator can save at most the difference"
    )


if __name__ == "__main__":
    asyncio.run(main())
