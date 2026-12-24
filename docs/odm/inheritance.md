# Inheritance

Documents can inherit from other documents. Beanie can store a whole class family in one collection and give you back the right class for each document.

## Plain inheritance

By default a child class is a separate document class with its own collection. It only reuses the fields and methods of its parent.

```python
from beanie import Document


class Plain(Document):
    a: int


class PlainChild(Plain):
    b: int


Plain.beanie_model.collection_name       # "Plain"
PlainChild.beanie_model.collection_name  # "PlainChild"
```

## One collection for the whole family

Set `is_root = True` in the `Settings` of the top class. The top class and all its children then share the collection of the top class.

```python
from beanie import Document, DocumentConfig


class Vehicle(Document):
    color: str

    beanie_config = DocumentConfig(is_root=True)


class Bicycle(Vehicle):
    frame: int


class Car(Vehicle):
    body: str


class Bus(Car):
    seats: int
```

Give every class of the family to `init_beanie()`:

```python
await init_beanie(
    database=client.shop,
    document_models=[Vehicle, Bicycle, Car, Bus],
)
```

All four classes now use the collection `Vehicle`. Beanie adds a field `_class_id` to each stored document, so it knows the class later:

```python
await Vehicle(color="red").insert()
await Bicycle(color="blue", frame=54).insert()
await Car(color="green", body="sedan").insert()
await Bus(color="yellow", body="long", seats=40).insert()
```

The stored `_class_id` values are `Vehicle`, `Vehicle.Bicycle`, `Vehicle.Car` and `Vehicle.Car.Bus`. The id is the class name, with the names of its parents in front, separated by dots.

## Finding documents in a family

A query on a class returns documents of exactly that class. To include its children, pass `with_children=True`. Each document comes back as its own class.

```python
await Vehicle.find().to_list()
# [Vehicle]

await Vehicle.find(with_children=True).to_list()
# [Vehicle, Bicycle, Car, Bus]

await Car.find(with_children=True).to_list()
# [Car, Bus]

await Car.find().to_list()
# [Car]
```

`find_all()`, `find_one()`, `count()`, `distinct()` and `get()` work the same way:

```python
await Vehicle.find_all(with_children=True).to_list()

await Car.count()                          # only Car
await Car.find(with_children=True).count() # Car and Bus
await Car.distinct("color", with_children=True)  # colors of Car and Bus

bus = await Bus.find_one(Bus.seats == 40)
await Vehicle.get(bus.id)                      # None
await Vehicle.get(bus.id, with_children=True)  # the Bus
```

`delete_all()` follows the same rule. `Vehicle.delete_all()` deletes only the rows of the class `Vehicle` itself and keeps the rows of its children. To empty the whole collection, pass `with_children=True`:

```python
await Vehicle.delete_all(with_children=True)
```

## Links to a family

A link to the top class can point to any class of the family. When you load it, you get the right class.

```python
from beanie.fields import Link


class Owner(Document):
    name: str
    vehicles: list[Link[Vehicle]] = []


car = await Car(color="green", body="sedan").insert()
owner = await Owner(name="Ann", vehicles=[car]).insert()

owner = await Owner.get(owner.id, fetch_links=True)
type(owner.vehicles[0])  # Car
```

## Actions

An [action](actions.md) on the top class also runs for its children. Inside it, `self` has the class of the child.

```python
from beanie.actions import Insert, after_event


class Vehicle(Document):
    color: str

    @after_event(Insert)
    def note(self):
        print(type(self).__name__)

    beanie_config = DocumentConfig(is_root=True)


await Car(color="green", body="sedan").insert()  # prints "Car"
```

## Your own class id

To choose the stored value yourself, set `class_value` in the `Settings` of a class:

```python
class Animal(Document):
    name: str

    beanie_config = DocumentConfig(is_root=True)


class Dog(Animal):
    beanie_config = DocumentConfig(class_value="dog")


await Dog(name="rex").insert()
# stored: {"_class_id": "dog", "name": "rex"}
```

Queries with `with_children=True` use the custom value as well. To find the rows of one class by the stored key, use `Dog.beanie_family.class_key`:

```python
await Animal.find(
    Dog.beanie_family.class_key == "dog", with_children=True
).to_list()
```

Some rules are applied without a word:

- A child that has no `class_value` of its own gets the class value of its parent, a dot and its class name. A child `Puppy(Dog)` of the `Dog` above is stored as `dog.Puppy`.
- `class_value = ""` is a valid value. The rows of that class are stored with an empty `_class_id`.
- `class_value` of a class that is not in a family is ignored.
- `is_root = True` on a class below a member of a family starts no new family.
- A parent that is not in the list given to `init_beanie()` is set up as well, so `document_models=[Bicycle, Car]` also sets up `Vehicle`.

A class family has one class key (`Settings.class_key`, default `_class_id`). Set it on the root only; every child uses it, also a child with its own `Settings`. A child with its own `Settings` also inherits `use_soft_delete`, `use_revision`, `use_state_management`, and `validate_on_save` from its ancestors (nearer ancestor wins per key) unless it explicitly overrides them. A child that sets another `class_key` than its root is refused by `init_beanie` with an `InitError`.

## A row whose class is gone

If a stored row has a `_class_id` that none of your classes has (a class was renamed or removed), Beanie raises `UnknownClassValueError` when it unpacks the row. The message names the class value, the model and the collection. Beanie never reads such a row as the base class, because that would hide a data problem. Restore the class, or migrate the rows to a class value that exists.

A query of a family only asks for the classes that exist, so rows with an unknown `_class_id` are not seen there, also when your filter names `_class_id` itself: Beanie always adds the rule of the class, and a `_class_id` you write only narrows the query inside the class (`Dog.find({"_class_id": "Animal"})` returns nothing; to read the dogs and their children use `Animal.find(with_children=True)`). The error comes when a path that does not narrow by class reaches such a row.

A row with no `_class_id` at all (or `_class_id: null`) is different: root-class queries (`Vehicle.find()`, `Vehicle.find(with_children=True)`, `Vehicle.get()`) include it and read it as the root class, whereas child-class queries (`Car.find()`, `Car.get()`) do not return it.

## Mixins

A class can also inherit from plain Pydantic models next to one document class. They add fields only.

```python
from pydantic import BaseModel


class Fuelled(BaseModel):
    fuel: str | None = None


class Truck(Vehicle, Fuelled):
    load: int
```

Use at most one document class as a parent. With two, `init_beanie` raises `NotSupportedError` and names the class and both parents.

## Limits

- Indexes: a child class that has its own `Settings` needs `merge_indexes = True` to keep the indexes of its parents, see [Indexes](indexes.md). `class_key`, `use_soft_delete`, `use_revision`, `use_state_management`, and `validate_on_save` are inherited automatically unless overridden, see above.
- If you want several unrelated document types in one collection, use [multi-model](multi-model.md) instead.
