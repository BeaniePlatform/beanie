# Multi-model collections

Sometimes documents of different shapes live in one collection, for example shapes with different fields. Declare an empty root class for the collection and let each shape inherit it. Each shape is its own document class, and a query on the root returns the right class for every document.

Beanie 2 had `UnionDoc` for this. It was removed in Beanie 3: see [Moving from a UnionDoc](#moving-from-a-uniondoc) below. The root stays empty: see [Keep the root empty](#keep-the-root-empty).

## Define the collection and its members

```python
from beanie import Document, DocumentConfig


class Shapes(Document):
    beanie_config = DocumentConfig(name="shapes", is_root=True)


class Circle(Shapes):
    radius: float
    color: str = "red"


class Square(Shapes):
    side: float
    color: str = "red"
```

- The root has no fields of its own. It names the collection with `Settings.name` and sets `is_root = True`.
- Each member inherits the root. A member does not set its own `Settings.name`: it uses the collection of the root.

Give the root and all members to `init_beanie()`:

```python
await init_beanie(
    database=client.shop,
    document_models=[Shapes, Circle, Square],
)
```

## Write through the members

Insert, update and delete work on the member classes as usual. Beanie adds a field `_class_id` with the class value to every document.

```python
await Circle(radius=1.5).insert()
await Square(side=2, color="blue").insert()
await Circle(radius=3, color="blue").insert()
```

All three go into the collection `shapes`. They are stored like this:

```python
{"_class_id": "Shapes.Circle", "radius": 1.5, "color": "red"}
{"_class_id": "Shapes.Square", "side": 2.0, "color": "blue"}
{"_class_id": "Shapes.Circle", "radius": 3.0, "color": "blue"}
```

## Read through the members

A query on a member returns only documents of that class.

```python
await Circle.find().to_list()   # two Circle objects
await Circle.count()            # 2
```

## Read through the root

A query on the root with `with_children=True` covers the whole collection. Each document comes back as its member class.

```python
docs = await Shapes.find({}, with_children=True).to_list()
# [Circle, Square, Circle]

blue = await Shapes.find({"color": "blue"}, with_children=True).to_list()
# [Square, Circle]

square = await Shapes.find_one({"side": 2}, with_children=True)
# Square

await Shapes.find(with_children=True).count()  # 3
```

On the root write criteria as dictionaries. There is no single class whose fields you could use. All shapes have the field `color`, so you can filter on it. You can also filter on a field that only one class has.

The other find options work too:

```python
await Shapes.find_all(
    skip=1, limit=1, sort="color", with_children=True
).to_list()
```

### Projection

```python
from pydantic import BaseModel


class Colour(BaseModel):
    color: str


colours = await Shapes.find(
    {"color": "blue"}, projection_model=Colour, with_children=True
).to_list()
# [Colour(color="blue"), Colour(color="blue")]
```

### Aggregation

```python
await Shapes.aggregate(
    [{"$group": {"_id": "$color", "n": {"$sum": 1}}}], with_children=True
).to_list()
# [{"_id": "red", "n": 1}, {"_id": "blue", "n": 2}]
```

### Delete

```python
await Shapes.find({"color": "blue"}, with_children=True).delete()
```

## Keep the root empty

Keep the root empty and do not make instances of it. Make the members. Beanie does not forbid an instance of the root, but it is almost always a mistake, because the root is the name of the collection and not a shape.

If you make one anyway, it is stored and read like any other document:

```python
await Shapes().insert()
```

The row is stored with the class value of the root, `{"_class_id": "Shapes"}`, next to the rows of `Shapes.Circle` and `Shapes.Square`. A query on the root with `with_children=True` returns it as a `Shapes` object between the circles and the squares, and the code that reads a list of shapes then meets a shape that has no shape.

To find such rows, ask the root without `with_children`: it returns only the rows that are instances of the root itself. To delete them, delete with the same query. The members are not touched:

```python
strays = (
    await Shapes.find().to_list()
)  # only the rows with _class_id "Shapes"
await Shapes.find().delete()
```

## Moving from a UnionDoc

`UnionDoc` and `Settings.union_doc` were removed. Using them raises an error that names the replacement. The change for a class that had `Settings.name = "circle"` as its alias:

```python
# Beanie 2
class Shapes(UnionDoc):
    class Settings:
        name = "shapes"


class Circle(Document):
    class Settings:
        name = "circle"        # the alias stored in _class_id
        union_doc = Shapes

# Beanie 3
class Shapes(Document):
    beanie_config = DocumentConfig(name="shapes", is_root=True)


class Circle(Shapes):
    beanie_config = DocumentConfig(
        class_value="circle"  # the old alias: keep it to read old rows
    )
```

Set `class_value` to the old alias of every member. The alias in Beanie 2 was `Settings.name` of the member, or the class name when the member had no name. Without `class_value` the default class value is `Shapes.Circle`, the rows written by Beanie 2 do not match it, and the member reads no rows. `init_beanie()` warns when it finds rows stored under the plain class name. The check is one query for each member without `class_value`, once for each process; it is skipped with `fast_start=True`, and on a large collection without an index on `_class_id` it is a scan.

## Limits

- Give the root to `document_models` together with its members. A root that is not in the list is set up with its members, and the order in the list does not matter.
- The root has no fields of its own, so criteria on it are dictionaries.
