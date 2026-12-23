# Init errors and best practices

`init_beanie` checks your models before it does anything in the database. When something is not obvious, it stops with an error that names the class and the field and says how to fix it. This page lists these errors, with the cause and the fix. A bare `KeyError` never comes out of `init_beanie`.

## An id with two types

```python
class Item(Document):
    id: (
        int | str
    )  # ModelError: Item.id is annotated with more than one type (int, str)
```

An id has one type, and it may allow `None`. Keep one type: `id: int`.

## An id typed as `Any`

```python
class Item(Document):
    id: Any                # ModelError: Item.id cannot be typed as Any
```

Bare `id: Any` (including `Any | None` and `Annotated[Any, ...]`) is refused at `init_beanie()`. Declare a concrete type such as `PydanticObjectId`, `UUID`, `int`, `str`, or `dict[str, Any]`.

## The `hidden` marker

```python
class User(Document):
    token: str = Field(json_schema_extra={"hidden": True})   # ModelError
```

Beanie does not hide a field because of this key. Use `Field(exclude=True)` to keep a field out of a dump:

```python
token: str = Field(exclude=True)
```

If the key `hidden` is yours and means something else, call `init_beanie(..., ignore_hidden_marker=True)`. The key then stays a plain schema extra and the field stays visible.

## A link in a shape that is not supported

A `Link` or a `BackLink` works in these eight shapes:

```python
Link[X]                 list[Link[X]]
Link[X] | None          list[Link[X]] | None
BackLink[X]             list[BackLink[X]]
BackLink[X] | None      list[BackLink[X]] | None
```

Anything else (`dict[str, Link[X]]`, `Link[X] | Link[Y]`, `tuple[Link[X], ...]`, `list[list[Link[X]]]`), as well as any `Link` or `BackLink` declared inside a nested `BaseModel`, raises `ModelError` that names the class and the field. Use one of the eight shapes directly on the `Document` root, or keep the ids in a plain field.

## A string link to a class that is not listed

```python
class Order(Document):
    customer: Link["Customer"]


await init_beanie(
    database=db, document_models=[Order]
)  # LinkTargetNotListedError (an InitError and ModelError)
```

The message names `Order`, its module, the field and `Customer`. Add `Customer` to `document_models`: every class that a link points to must be listed.

## Two classes with one name

```python
await init_beanie(
    database=db, document_models=[a.Item, b.Item]
)  # InitError
```

A class name must be unique among the models of one `init_beanie` call, because a string link and the default collection name use it. The message names both classes with their modules. Rename one of them. `Settings.name` changes only the collection name, not the class name.

## Old names of settings

`class_id` and `class_id_value` are the old names of `class_key` and `class_value`. They still work everywhere (setup, the check of settings, introspection) and give a `DeprecationWarning` that points to the new name, once for each class. Use the new names.

## Field references

Write the field, not a text: `Product.find(Product.price < 10)`, `sort(-Product.price)`. A typo in a name after the first one (`Product.category.nam`) is an `UnknownFieldError` at the attribute, with a hint (the first name of a path is a plain class attribute, so a typo there is an `AttributeError`), where a text goes to MongoDB as written and finds nothing. A name that starts with an underscore is never a field. The keys Beanie stores itself are reached through the name groups of the class: `Note.beanie_state.deleted_at`, `Note.beanie_state.revision_id` and `Dog.beanie_family.class_key` (each gives the stored key, so it works in a query, whatever the settings `deleted_key`, `revision_key` and `class_key` or `v2_compatibility` made of it). Take the stored name from the field when it differs from the Python name (`Field(alias=...)`); a dict filter keeps the name you wrote. For the details see [Find](find.md#fields-are-checked-when-you-write-them) and, for a type checker, `ref()` in [Static checking of expressions](find.md#static-checking-of-expressions).

## Views

`on_view_change=ViewChange.RAISE`, `RECREATE` or `WARN` decides what happens when a stored view differs from the class. `recreate_views=True` is the old name of `RECREATE`. See [Views](views.md#change-the-pipeline).

## Repeated `init_beanie`

Setting up a class again resets its cache first. If the second call has `use_cache` off, the cache and the registration that invalidates it are gone. If the call fails half way, a class that was already set up keeps its old cache and its registration, as it keeps the rest of its old setup.

## Rows whose class is gone

A stored row whose class value has no class raises `UnknownClassValueError` when it is unpacked. See [Inheritance](inheritance.md#a-row-whose-class-is-gone).

## Private setters

`Document._set_collection`, `_set_database` and `_set_collection_name` are internal. Use `init_beanie`, `Settings.name`, and `Model.beanie_model.database("name")` (see [Several databases](multiple-databases.md)); they are not a public way to move a class.
