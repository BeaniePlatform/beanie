# Encrypted fields

`Sensitive[T]` hides a value in printouts, logs and dumps. It does not encrypt: the database holds the plain value. `Encrypted(...)` does encrypt. The value is encrypted before it leaves your process and is decrypted when a document is read, so the database, its backups and its logs hold only ciphertext.

```python
import secrets
from typing import Annotated

from beanie import Document, init_beanie
from beanie.fields import AesGcm256, AesSiv, Encrypted, Keys


class Person(Document):
    name: str
    password: Annotated[
        str, Encrypted(AesGcm256())
    ]  # random, not searchable
    card: Annotated[str, Encrypted(AesSiv())]  # searchable by equality


ROOT = secrets.token_bytes(32)  # keep it in a secret store, not in the code
await init_beanie(
    database=db, document_models=[Person], keys=Keys(root=ROOT)
)

await Person(name="Ann", password="p4ss", card="4111-1").insert()

ann = await Person.find_one(Person.card == "4111-1")
print(ann.password)  # [redacted]
print(ann.password.reveal())  # p4ss
```

A read gives a `Sensitive` of the type you declared, so the value stays out of `repr()`, logs and dumps (`[redacted]`) until you call `.reveal()`.

## What you need

`pip install 'beanie[encryption]'`. It brings `cryptography` (the own backend) and `pymongocrypt` (the driver modes).

`Keys(root=...)` takes **bytes** of at least 32, for example `secrets.token_bytes(32)`. A text is refused, and so is a shorter value: both raise pydantic's `ValidationError`, and the message for a short value says to make one with `secrets.token_bytes(32)`. Every key of every field is derived from the root with HKDF-SHA256, so **the root is the only secret you keep outside the database**. Lose it and the data is gone. Change it and the old data cannot be read. There is no key rotation in 3.0.

### Passing keys on the command line

`beanie admin`, `beanie mcp`, and `beanie migrations run` accept the base64-encoded root key (standard or urlsafe base64 of at least 32 bytes) through three sources, in order of precedence:

1. `--keys-file PATH`: a file holding the base64 root key. On local writable filesystems it must be readable only by its owner (`chmod 600` or `0400`); read-only container secret mounts (`0440`/`0444` with zero group/other write bits) are also accepted.
2. `--keys-env NAME`: the name of an environment variable holding the base64 root key.
3. `BEANIE_KEYS`: the default environment variable when neither flag is given.

```shell
# Generate a 32-byte base64 root key:
python -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())" > root.key
chmod 600 root.key

beanie admin --connection-string-env BEANIE_URI --models myapp.models --keys-file root.key
beanie mcp --connection-string-env BEANIE_URI --models myapp.models --keys-file root.key
beanie migrations run --connection-string-env BEANIE_URI --database shop --out migrations --keys-file root.key
```

Encryption keys are never accepted in `beanie.toml` or `pyproject.toml` (`keys`, `keys_file`, and `keys_env` in `beanie.toml` are refused at startup).

## Four ways to encrypt

| Marker | Who encrypts | Server | Search |
|---|---|---|---|
| `Encrypted(AesGcm256())` and the other three algorithms | Beanie, with `cryptography` | any | `AesSiv` only: equality |
| `Encrypted(MongoExplicit())` | Beanie, through libmongocrypt (explicit CSFLE) | any | none |
| `Encrypted(MongoAutomatic())` | the driver, on a client you build | Enterprise or Atlas | what the driver allows |
| `Encrypted(MongoQueryable(...))` | Beanie, through libmongocrypt (Queryable Encryption, explicit) | replica set, MongoDB 7.0 or later (8.0 for ranges) | equality, or range |

### Own backend

| Algorithm | What it is | Use it for |
|---|---|---|
| `AesGcm256()` | AES-256-GCM, random. The default | most fields |
| `ChaCha20Poly1305()` | ChaCha20-Poly1305, random | machines with no hardware AES |
| `AesGcmSiv()` | AES-GCM-SIV, random, a repeated nonce does not break it | when you cannot trust the random source |
| `AesSiv()` | AES-SIV, **deterministic** | a field you search by equality |

`Encrypted()` with nothing in the brackets is `Encrypted(AesGcm256())`: the algorithm is optional, and the default is the first row. A text such as `Encrypted("AesGcm256")` or the class without brackets raises `UsageError`: the algorithm is an object.

A deterministic algorithm gives the same ciphertext for the same value. That is what makes `Person.card == "4111-1"` work, and it also shows which rows hold equal values. Use it only on a field you must search.

Each field has its own key, named `Model.field`. Pin another name with `Encrypted(AesGcm256(), key="tokens")` to share one key between fields. The stored value holds the algorithm, the name of the key and its version, so a later version can add an algorithm without breaking the data you have.

The name of the field (`Model.field`) is part of what the cipher checks, also when the key name is pinned. A value copied from one field to another (or to another model) does not open: you get a `StoredDataError`. For the same reason renaming a field or a class makes the stored values unreadable (`InitError` at start): read them with the old model and write them again with the new one.

AES-GCM with a random nonce is limited by NIST to about 2^32 messages per key. A key per field helps; if one field takes more writes than that, split it over fields with their own keys (`key=`). There is no key rotation in 3.0.

### Driver explicit: `MongoExplicit()`

libmongocrypt seals the value (random, AES-256-CBC with HMAC-SHA-512). Beanie keeps the data keys in the collection `__keyVault` of the database of the model (with the unique index of `keyAltNames`), one key per key name, and wraps them with a local key that is derived from the root. The keys are read once, in `init_beanie`. It needs `pymongocrypt` and no server feature. The value cannot be searched.

The libmongocrypt that the `pymongocrypt` wheel brings is the one that runs. Beanie requires `pymongocrypt>=1.21.4,<2.0.0` (via `beanie[encryption]`). If you need a newer libmongocrypt, install a newer `pymongocrypt` release within that range.

A model with `MongoExplicit()` can also share an `AsyncMongoClient` built with `auto_encryption_opts` (for example, alongside a `MongoQueryable(...)` model): the driver decrypts the subtype-6 ciphertext on read and Beanie still verifies the field context.

### Driver automatic: `MongoAutomatic()`

Beanie only marks the field. You build the client with `auto_encryption_opts` and the driver encrypts and decrypts. Beanie touches no value: it does not seal it, translate a search or refuse an update. `init_beanie` refuses a client built without `auto_encryption_opts` (the hint says how to build it), and a server that is not Enterprise or Atlas (the hint names the other two modes). Keep `bypass_auto_encryption` at `False`: Beanie does not check it, and `True` writes plain text.

### Queryable Encryption: `MongoQueryable(...)`

The server searches the encrypted field without seeing it. A field answers **one** kind of search:

```python
from typing import Annotated

from beanie import Document, DocumentConfig
from beanie.fields import Encrypted, MongoQueryable, QueryRange, Search


class Patient(Document):
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]
    age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 150)))]
```

- `Search.EQUALITY` answers `==` on a `str`, an `int` or a `datetime`.
- `QueryRange(min, max)` answers `==`, `<`, `<=`, `>` and `>=` on an `int` or a `datetime`. The bounds are set when the collection is made and cannot change. A value outside them is refused. A float or a Decimal has no range in 3.0.

`init_beanie` makes the collection with `encryptedFields` built from the model, and checks that an existing one was made for the same fields, kinds, bounds and keys. A plain collection cannot become a queryable one: copy its documents into a new collection (a new `name` in `DocumentConfig`). The data keys are kept in `__keyVault`, like the ones of `MongoExplicit`. The values and the search payloads are made by libmongocrypt in your process, so no Enterprise feature is used.

**The client.** The driver must decrypt what it reads, so the client needs `auto_encryption_opts`. There are two ways, and a third for your own needs:

- Give `init_beanie(connection_string="mongodb://localhost/shop", document_models=[Patient], keys=Keys(root=...))` and Beanie builds the client with the right options, owns it and closes it with `InitResult.close()`.
- Use the **suggested setup** for a client of your own, if you have no special needs:

  ```python
  from pymongo import AsyncMongoClient

  from beanie.fields import client_encryption_options

  client = AsyncMongoClient(
      url, auto_encryption_opts=client_encryption_options(keys, "shop")
  )
  await init_beanie(
      database=client["shop"], document_models=[Patient], keys=keys
  )
  ```

- Build `auto_encryption_opts` yourself when you have your own requirements (TLS to the key vault, a login, a pool, an own KMS). `client_encryption_options` is a suggestion, not a rule. `init_beanie` accepts your client when three things match, and refuses it with a hint when they do not: the **local key** is the one Beanie derives from `keys=Keys(root=...)` (what `client_encryption_options` puts in), the **key vault** is the collection `<database>.__keyVault` of the database of the models, and `bypass_query_analysis` is `True`. Keep `bypass_auto_encryption` at `False` (the default): with `True` the driver adds no encryption information and the server refuses the write. The three are what Beanie needs to see; they are a sufficient rule, not a test of everything else in your client.

`init_beanie` proves a client of your own: it writes one probe row into the collection, reads it back and deletes it (so the client needs the right to write there, and each start adds entries to the `enxcol_` metadata collections of the server). A client built without `bypass_query_analysis=True` waits about 20 seconds, looking for `mongocryptd`, before the `InitError`. A client that does not read the row (no `auto_encryption_opts`, another key, another key vault, no `bypass_query_analysis`) is an `InitError` with a hint. Without this check a search would find nothing and say nothing.

The refusals, each a Beanie error with a hint before the server is called:

- `update()` with the default response (the server refuses `findAndModify` with `new: true`; use `replace()`, or pass `response_type=UpdateResponse.OLD_DOCUMENT` or `UpdateResponse.UPDATE_RESULT` with `from beanie.queries import UpdateResponse`).
- `update()` of many documents, and a `BulkWriter` on the model.
- an update operator on the field, and an operator that the kind does not answer (a range field has no `!=` and no `In`).
- a sort on the field, and a raw `$expr` or a raw aggregation stage (`$match`, `$sort`, `$group`, `$bucket`, `$bucketAuto`, `$setWindowFields`) that names it.
- a client that is not built for it.

A null is not stored: the field is left out of the row.

### A plain collection that becomes a queryable one

A plain collection cannot become a queryable one: `init_beanie` refuses it with a hint, and MongoDB cannot add `encryptedFields` to a collection that exists. Renaming does not help the other way round: MongoDB accepts the rename of a collection with `encryptedFields` but leaves its metadata collections (`enxcol_...`) under the old name, and Beanie refuses the renamed collection (the data keys are named by model). So the new collection keeps its new name. Copy the documents:

```python
class OldPatient(Document):  # the plain collection, as it is
    name: str
    ssn: str
    age: int

    beanie_config = DocumentConfig(name="patients")


class Patient(Document):  # the new one: another name in DocumentConfig
    name: str
    ssn: Annotated[str, Encrypted(MongoQueryable(Search.EQUALITY))]
    age: Annotated[int, Encrypted(MongoQueryable(QueryRange(0, 150)))]

    beanie_config = DocumentConfig(name="patients_qe")


await init_beanie(
    database=db, document_models=[OldPatient, Patient], keys=keys
)
batch = []
async for old in OldPatient.find():
    batch.append(Patient(id=old.id, **old.model_dump(exclude={"id"})))
    if len(batch) == 500:
        await Patient.insert_many(batch)
        batch = []
if batch:
    await Patient.insert_many(batch)
assert await Patient.count() == await OldPatient.count()
```

Check a few searches on `Patient`, stop the writers of the old collection before the copy (a row written during it is not copied), and drop the old collection when you are sure: `await OldPatient.get_pymongo_collection().drop()`. `insert_many` works on a queryable collection, a `BulkWriter` does not.

## What `init_beanie` checks

- A model with an encrypted field and no `keys=` is refused.
- An encrypted field below the top level of a document (inside a nested model, a list or a dict) is refused: put it directly in the `Document`.
- A probe value goes through the same functions the write and the read use, and must come back, and its stored form must not hold the plain value.
- One stored value of each encrypted field is opened with these keys. A wrong root, a field that was not encrypted when the data was written, and another algorithm than the field declares are an `InitError` at start, not at the first read. An empty collection has no value to open, so with the own backend a wrong root shows at the first read there. A `MongoExplicit` field checks its data key at start, so a wrong root is an `InitError` there when the key vault already holds the key.

## What you can do with an encrypted field

| | Own backend | `MongoExplicit` | `MongoAutomatic` |
|---|---|---|---|
| insert, `replace()`, `save()` | encrypts | encrypts | the driver encrypts |
| read | decrypts | decrypts | the driver decrypts |
| `==`, `!=`, `In`, `NotIn` | `AesSiv` only | `QueryError` | the driver |
| `<`, `>`, regex and the other operators | `QueryError` | `QueryError` | the driver |
| `$set`, `$inc`... (an update operator) | `UpdateError`: assign and `save()` | `UpdateError` | the driver |
| `$unset` | allowed | allowed | the driver |

The update refusal is deliberate: an update operator would write the plain value. Assign the value to the field and call `replace()` or `save()`, which encrypts it. Both `replace()` and `save()` are supported and tested on models with queryable fields.

## What does not work

Encryption is done by the model. What does not go through the model does not know about it:

- A native query, an aggregation pipeline, `distinct()` and a raw stage run as you wrote them. A value you put in a filter there is compared as it is, so it does not match ciphertext, and a result holds the stored form.
- A projection model, `Frame`, `aggregate()` and `distinct()` do not run Beanie's own decryption layer: for the own backend they return ciphertext as `bytes`, and for `MongoExplicit` they return ciphertext as `bson.Binary` (subtype 6). Under `MongoAutomatic` and `MongoQueryable`, PyMongo decrypts on read when the client has keys configured, so those APIs return plain values. See [Sensitive fields and Frame](../frame/sensitive.md).
- Sorting by an encrypted field sorts the ciphertext: the order has no meaning. A `MongoQueryable` field refuses the sort.
- Indexes on an encrypted field index the ciphertext. A unique index on a random-algorithm field never sees a repeat.
- A field encrypted later: values written before are plain, and `init_beanie` refuses to start when the first stored row it opens holds one. Read them with the old model and write them again.
- A deterministic field shows which rows hold equal values.
- The write-only mode (a public key that encrypts and cannot decrypt) is not in 3.0. `Encrypted(..., public_key=...)` is refused with a message.
