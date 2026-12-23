# Sensitive fields and Frame

A [`Sensitive[T]`](../odm/sensitive.md) field hides its value when you print, log or dump an **object** of a model. By default, a Frame returns plain data (dicts, lists, numbers, text), so there is no object to hide the value in. Passing `projection_model=MyModel` to `Frame(...)` or `find().frame(projection_model=MyModel)` returns `BaseModel` objects where `Sensitive[T]` attributes stay wrapped in `to_list()`, while table exports (`to_pandas()`, `to_polars()`, `to_arrow()`) explicitly unwrap `Sensitive[T]` values via `.reveal()`. **A Frame does not hide `Sensitive` fields in queries or exports, and Beanie does not try to.**

We cannot foresee every way a value can leave a model: it can be grouped, joined, copied under another name or computed on. A mask that works in some of these cases and not in others would make you feel safe when you are not. So this page says plainly where the mask does not work, and what does.

```python
from beanie import Document, agg
from beanie.fields import Sensitive


class Customer(Document):
    name: str
    email: Sensitive[str]


await Customer(name="Ann", email="ann@example.com").insert()

customer = await Customer.find_one(Customer.name == "Ann")
print(customer.email)
# [redacted]                                  (an object: the value is hidden)

rows = await Customer.find().frame().select("name", "email").to_list()
# [{"_id": ..., "name": "Ann", "email": "ann@example.com"}]  (plain data: the value is there)
```

## What a Frame returns

| What you do | What comes back |
|---|---|
| `frame().to_list()` or `select("email")` | the value, as the database holds it |
| `frame(projection_model=MyModel).to_list()` | `MyModel` objects; fields declared `Sensitive[T]` on `MyModel` stay wrapped until `.reveal()` |
| `to_pandas()`, `to_polars()`, `to_arrow()` | plain table values; any `Sensitive[T]` values are unwrapped via `.reveal()` |
| `with_columns(contact=Customer.email)` | the value, under the new name `contact` (it is not marked there) |
| `group_by(Customer.email)` | the values, as the keys of the groups |
| `agg.First`, `agg.Last`, `agg.Max`, `agg.Min`, `agg.Push` and the like on the field | the values (one value, or a list of them) |
| `agg.Sum`, `agg.Avg` on a `Sensitive[int]` or `Sensitive[float]` field | the number computed from the values |
| a value that the database holds encrypted | the stored form, or the plain value, whatever the driver gives (see below) |

Never the text `[redacted]`. If you want a value to stay out of a result, do not put the field in it: leave it out of `select()`, and out of the keys and accumulators of `group_by()` and `agg()`.

The same holds for a [raw stage](reference.md#raw-stages), a native query and an [aggregation pipeline](../odm/aggregate.md): they run as you wrote them and give plain data.

## What works: encrypt the field

`Sensitive[T]` does not encrypt anything: the database holds the plain value. When the stored data itself must be protected, encrypt the field in the database, for example with MongoDB client-side field level encryption. Then the database holds a ciphertext (a `Binary` of subtype 6), and a Frame returns what the driver gives for it:

- the driver is set up with the key and automatic decryption: the plain value comes back, to the code that holds the key;
- the driver has no key, or decryption is off: the ciphertext comes back as it is, and it is useless to the one who reads it.

Beanie itself neither decrypts nor hides this value. The protection is the key. A ciphertext cannot be summed, compared or grouped in a useful way, so plan which fields you need in analysis (leave those out of encryption) and which you do not.

## Other limits

- A `Sensitive` object inside an `Any` field is masked in a JSON dump of the object, but a plain value in such a field is not marked, and a Frame returns it as it is. See [free-form fields](../odm/sensitive.md#a-free-form-field-any-dict-list).

- Rights of the database user: a Frame can read what its user may read. Limit this with the rights of the database.
- Admin panel and MCP do not mask `Sensitive` fields: the type protects the object, not the query. To keep a field from a role, restrict the role to non-sensitive collections or a view without it. For the full matrix across objects, aggregations, Frame, notebook, admin panel, and MCP, see [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not).
