"""How much the native decoder saves on a read (#413).

Reads the same documents with `find().to_list()` twice: with the cursor on
raw BSON and the native decoder (the default), and with it switched off
(pymongo decodes, validation converts). The native decoder is used only for
collections with the default codec options, so the switched-off read binds
the models to a database handle with other codec options. Two shapes of
document:

  typical  an ObjectId, a Decimal, a datetime, a nested model, a list of
           strings (about 20 us per document to read)
  heavy    200 rows with a Decimal each

The numbers are milliseconds for the whole `to_list()` (network included),
the minimum of several rounds, with the garbage collector on as in real use.

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017),
a database with a new name on every run (bench_raw_<hex>), dropped at the end.
BEANIE_BENCH_DOCS sets the number of typical documents.

    python scripts/bench_raw_decode.py
"""

import asyncio
import datetime
import decimal
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bench_database import unique_database_name
from bson.codec_options import CodecOptions
from pydantic import BaseModel
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie.fields import DecimalAnnotation, PydanticObjectId

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
DOCS = int(os.environ.get("BEANIE_BENCH_DOCS", "5000"))
HEAVY_DOCS = 100
ROWS = 200
ROUNDS = 9


class Address(BaseModel):
    city: str
    fee: DecimalAnnotation


class Typical(Document):
    name: str
    price: DecimalAnnotation
    qty: int
    created: datetime.datetime
    tags: list[str]
    address: Address
    owner_id: PydanticObjectId | None = None

    class Settings:
        name = "typical"


class Row(BaseModel):
    sku: str
    price: DecimalAnnotation
    at: datetime.datetime


class Heavy(Document):
    name: str
    rows: list[Row]

    class Settings:
        name = "heavy"


# Not the default codec options, so the native decoder steps aside; the
# error handler matters only for invalid UTF-8, so the values read are equal.
PYMONGO_DECODES: CodecOptions[dict[str, Any]] = CodecOptions(
    unicode_decode_error_handler="replace"
)


async def bind(database: Any) -> None:
    await init_beanie(database=database, document_models=[Typical, Heavy])


async def best_ms(call: Callable[[], Awaitable[Any]]) -> float:
    await call()
    best = float("inf")
    for _ in range(ROUNDS):
        start = time.perf_counter()
        await call()
        best = min(best, time.perf_counter() - start)
    return best * 1000


async def compare(
    label: str,
    call: Callable[[], Awaitable[Any]],
    native: Any,
    plain: Any,
) -> None:
    await bind(plain)
    normal = await best_ms(call)
    await bind(native)
    raw = await best_ms(call)
    saved = (normal - raw) / normal * 100
    print(f"{label:<10}{normal:>12.1f}{raw:>12.1f}{saved:>11.1f} %")


async def main() -> None:
    client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(DSN)
    database_name = unique_database_name("bench_raw")
    try:
        native = client[database_name]
        plain = client.get_database(
            database_name, codec_options=PYMONGO_DECODES
        )
        await bind(native)
        await Typical.delete_all()
        await Heavy.delete_all()
        owner = PydanticObjectId()
        await Typical.insert_many(
            [
                Typical(
                    name=f"p{i}",
                    price=decimal.Decimal(f"{i}.50"),
                    qty=i,
                    created=datetime.datetime(2026, 1, 1, 12, 0, i % 60),
                    tags=["a", "b", "c"],
                    address=Address(city="x", fee=decimal.Decimal("1.25")),
                    owner_id=owner,
                )
                for i in range(DOCS)
            ]
        )
        await Heavy.insert_many(
            [
                Heavy(
                    name=f"h{i}",
                    rows=[
                        Row(
                            sku=f"s{j}",
                            price=decimal.Decimal(f"{j}.99"),
                            at=datetime.datetime(2026, 1, 1, 12, 0, j % 60),
                        )
                        for j in range(ROWS)
                    ],
                )
                for i in range(HEAVY_DOCS)
            ]
        )
        print(f"{'':<10}{'normal ms':>12}{'native ms':>12}{'saved':>13}")
        await compare(
            f"typical x{DOCS}", lambda: Typical.find().to_list(), native, plain
        )
        await compare(
            f"heavy x{HEAVY_DOCS}",
            lambda: Heavy.find().to_list(),
            native,
            plain,
        )
    finally:
        await client.drop_database(database_name)
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
