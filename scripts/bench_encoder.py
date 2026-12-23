"""Speed of the native encoder (#467), one number per shape of document.

Encodes ready made documents and values many times and prints the median
and the minimum of nine rounds in microseconds per call. Nothing is written
to the database except the indexes of the models, in a database with a new
name (bench_encoder_<hex>) that is dropped at the end.

  save path   Encoder.dump(document)
  values      lists of 1000 ints, one Decimal, custom encoders that never match

Needs a MongoDB (BEANIE_BENCH_DSN, default mongodb://localhost:27017). Run it
before and after a change of the encoder, in the same environment:

    python scripts/bench_encoder.py [--quick]
"""

import asyncio
import decimal
import os
import statistics
import sys
import timeit

import bson
from bench_database import unique_database_name
from bson import ObjectId
from pydantic import BaseModel, create_model
from pymongo import AsyncMongoClient

from beanie import Document, init_beanie
from beanie._odm.utils.encoder import Encoder
from beanie.fields import Link

DSN = os.environ.get("BEANIE_BENCH_DSN", "mongodb://localhost:27017")
# `--quick`: 100 times fewer calls and 3 rounds, for a check that the script
# runs (the numbers are then noise).
QUICK = "--quick" in sys.argv[1:]
ROUNDS = 3 if QUICK else 9
CALLS_DIVISOR = 100 if QUICK else 1


def med(fn, number, repeat=ROUNDS):
    number = max(1, number // CALLS_DIVISOR)
    t = [
        timeit.timeit(fn, number=number) / number * 1e6 for _ in range(repeat)
    ]
    return statistics.median(t), min(t)


def row(label, fn, number=20000):
    m, lo = med(fn, number)
    print(f"{label:58s} median {m:8.2f} us   min {lo:8.2f} us")
    return m


class Tgt(Document):
    n: int = 0

    class Settings:
        name = "bench_encoder_tgt"


def doc_class(name, fields, settings=None, base=Document):
    cls = create_model(name, __base__=base, **fields)
    st = type(
        "Settings",
        (),
        {"name": "bench_encoder_" + name.lower(), **(settings or {})},
    )
    cls.Settings = st
    return cls


def flat(n):
    return {
        f"f{i}": (int if i % 2 else str, "x" if i % 2 == 0 else 1)
        for i in range(n)
    }


Flat20 = doc_class("Flat20", flat(20))
Flat100 = doc_class("Flat100", flat(100))
PlainFlat20 = create_model("PlainFlat20", __base__=BaseModel, **flat(20))


class Inner(BaseModel):
    a: int = 1
    b: str = "s"
    c: float = 1.5
    d: bool = True


Nested5 = doc_class("Nested5", {f"n{i}": (Inner, Inner()) for i in range(5)})
Links = doc_class(
    "Links",
    {
        "one": (Link[Tgt] | None, None),
        "many": (list[Link[Tgt]] | None, None),
        "name": (str, "x"),
    },
)
Dec10 = doc_class(
    "Dec10",
    {
        f"d{i}": (decimal.Decimal, decimal.Decimal("123.456"))
        for i in range(10)
    },
)
Int10 = doc_class("Int10", {f"d{i}": (int, 123) for i in range(10)})
DecCustom10 = doc_class(
    "DecCustom10",
    {
        f"d{i}": (decimal.Decimal, decimal.Decimal("123.456"))
        for i in range(10)
    },
    settings={"bson_encoders": {decimal.Decimal: lambda d: str(d)}},
)
IntCustom20 = doc_class(
    "IntCustom20",
    flat(20),
    settings={"bson_encoders": {decimal.Decimal: lambda d: str(d)}},
)
IntNoCustom20 = Flat20


async def main():
    client = AsyncMongoClient(DSN)
    database_name = unique_database_name("bench_encoder")
    try:
        await init_beanie(
            client[database_name],
            document_models=[
                Tgt,
                Flat20,
                Flat100,
                Nested5,
                Links,
                Dec10,
                Int10,
                DecCustom10,
                IntCustom20,
            ],
        )
        oid = ObjectId()
        link = Link(bson.DBRef("bench_encoder_tgt", oid), Tgt)

        print("== whole document, Encoder.dump(doc), the save path")
        f20 = Flat20()
        f100 = Flat100()
        n5 = Nested5()
        lk = Links(one=link, many=[link, link])
        lk0 = Links()
        d10 = Dec10()
        i10 = Int10()
        dc10 = DecCustom10()
        ic20 = IntCustom20()
        for label, d in (
            ("flat 20 fields (str/int)", f20),
            ("flat 100 fields", f100),
            ("5 nested models x 4 fields", n5),
            ("links: 1 + 2 in list", lk),
            ("links class, all None", lk0),
            ("10 Decimal fields", d10),
            ("10 int fields", i10),
            ("10 Decimal with bson_encoders (custom path)", dc10),
            ("20 fields, class has bson_encoders (never matches)", ic20),
        ):
            row(label, lambda d=d: Encoder.dump(d))

        print("== plain model against a document with the same 20 fields")
        p20 = PlainFlat20()
        row(
            "plain BaseModel, 20 fields, Encoder().encode",
            lambda: Encoder().encode(p20),
        )
        row(
            "Document, 20 fields, Encoder().encode",
            lambda: Encoder().encode(f20),
        )

        print(
            "== cost of one extra dict of N entries built in Python (upper bound of a second dict)"
        )
        keys = [f"f{i}" for i in range(20)]
        vals = [1] * 20
        row(
            "dict(zip(keys, vals, strict=True)), 20 entries",
            lambda: dict(zip(keys, vals, strict=True)),
            200000,
        )
        keys100 = [f"f{i}" for i in range(100)]
        vals100 = [1] * 100
        row(
            "dict(zip(keys, vals, strict=True)), 100 entries",
            lambda: dict(zip(keys100, vals100, strict=True)),
            100000,
        )

        print("== per value cost: list of 1000 small ints and of 1000 strings")
        e = Encoder()
        ints = list(range(1000))
        strs = [str(i) for i in range(1000)]
        row(
            "encode list of 1000 ints (per list)", lambda: e.encode(ints), 5000
        )
        row(
            "encode list of 1000 strs (per list)", lambda: e.encode(strs), 5000
        )
        row("list(ints) copy, for reference", lambda: list(ints), 50000)

        print("== Decimal alone")
        dec = decimal.Decimal("123.456")
        row("encode one Decimal", lambda: e.encode(dec), 200000)
        row(
            "bson.Decimal128(Decimal) in Python",
            lambda: bson.Decimal128(dec),
            200000,
        )
        big = decimal.Decimal("1234567890123456789.123456789")
        row("encode one 28 digit Decimal", lambda: e.encode(big), 200000)

        print("== custom encoders passed to Encoder() on plain values")
        ec = Encoder(
            custom_encoders={
                decimal.Decimal: lambda d: str(d),
                bytes: lambda b: b,
            }
        )
        row(
            "1000 ints, 2 custom encoders that never match",
            lambda: ec.encode(ints),
            2000,
        )
        row("1000 ints, no custom encoders", lambda: e.encode(ints), 5000)
        ec5 = Encoder(
            custom_encoders={
                decimal.Decimal: str,
                bytes: bytes,
                set: list,
                frozenset: list,
                tuple: list,
            }
        )
        row(
            "1000 ints, 5 custom encoders that never match",
            lambda: ec5.encode(ints),
            2000,
        )
    finally:
        await client.drop_database(database_name)
        await client.close()


asyncio.run(main())
