# Indexes on optional fields: upgrading

Earlier versions of Beanie made no index for a field written as `Indexed(...) | None`. The mark was not found inside the union, so the field stayed without an index and nothing told you. Now the index is created.

## Which fields are hit

A field is hit when the call form `Indexed(type, ...)` of Beanie 2 (deprecated: it warns and returns `Annotated[type, Indexed(...)]`, use that form in new code) stands inside `| None` or `Optional[...]`:

```python
class Customer(Document):
    email: Indexed(str, unique=True) | None = None  # hit
    phone: Optional[Indexed(str)] = None  # hit
    nick: Annotated[str | None, Indexed()] = None  # already had its index
    tags: list[Indexed(str)] = []  # still no index
```

At the next `init_beanie()` the application creates a new index for every hit field.

## What can go wrong

A `unique` index cannot be built when the data already breaks the rule. MongoDB reports an error when you start the application. There are two causes:

1. The field holds the same value in more than one document.
2. The field is `null` or missing in more than one document. A unique index treats a missing field and `null` as one value, and that value may appear once.

A non unique index builds always, it only costs time on a big collection.

## Check the data before you update

Find repeated values of the field:

```python
pipeline = [
    {"$match": {"email": {"$ne": None}}},
    {"$group": {"_id": "$email", "count": {"$sum": 1}}},
    {"$match": {"count": {"$gt": 1}}},
]
repeated = await Customer.aggregate(pipeline).to_list()
```

Count the documents where the field is `null` or missing:

```python
empty = await Customer.find({"email": None}).count()
```

`{"email": None}` matches both a `null` and a missing field. A result above one is a problem for a unique index. An empty `repeated` list and a count of at most one mean the index builds.

## Ways out

- Clean the data: give the repeated documents different values, or remove the duplicates, and set a value in the documents that hold `null`.
- Leave the empty values out of the index. Pass a partial filter to `Indexed`, so only documents with a real string are indexed:

  ```python
  email: Annotated[
      str,
      Indexed(
          unique=True,
          partialFilterExpression={"email": {"$type": "string"}},
      ),
  ] | None = None
  ```

- Drop `unique=True` when you only need the speed.
