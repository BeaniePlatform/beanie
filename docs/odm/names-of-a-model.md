# Names of a model

A document has the methods you wrote and the fields you declared. Beanie adds a few names of its own, and it keeps them in four groups. Every group starts with `beanie_`, so a name of Beanie never clashes with a field of yours. A view has no `beanie_family`, and its `beanie_model` has no `inspect_collection()` and no `use_state_management`.

| Group | What it answers |
|---|---|
| `beanie_state` | What is the state of this document: what changed since the last load or save. |
| `beanie_model` | How is this class set up: its settings, collection and database. |
| `beanie_links` | Which fields are links, and how to make a link or a reference. |
| `beanie_family` | Where is this class in a family of classes that share a collection. |

Each group reads from the class or from a document. `Note.beanie_model.collection_name` works on the class. `note.beanie_state.changes()` needs a document (because it tracks one instance), while class-level `Note.beanie_state` exposes field references to service keys (`Note.beanie_state.deleted_at` and `Note.beanie_state.revision_id`).

## `beanie_state`

```python
owner = await Owner(name="a").insert()
owner.name = "b"

owner.beanie_state.is_changed  # True
owner.beanie_state.has_pending_write  # True
owner.beanie_state.changes()  # {"name": "b"}
owner.beanie_state.changed_paths(["name"])  # {"name"}
owner.beanie_state.saved_state["name"]  # "a"
owner.beanie_state.rollback()  # the name is "a" again

await owner.save_changes()
owner.beanie_state.previous_changes()  # {"name": "b"}, needs state_management_save_previous = True
```

On a document instance, `doc.beanie_state` exposes `is_changed`, `has_changed`, `changes()`, `changed_paths(paths)`, `previous_changes()`, `rollback()`, `saved_state`, `previous_saved_state`, `has_pending_write`, `lifecycle`, `origin`, and the service fields `doc.beanie_state.deleted_at` and `doc.beanie_state.revision_id`. Change tracking needs `use_state_management = True`; see [State management](state-management.md).

On a document class, `beanie_state` exposes `FieldRef` handles for the stored service fields so you can query them regardless of `deleted_key` / `revision_key`:

```python
await Owner.find(
    Owner.beanie_state.deleted_at != None, with_deleted=True
).to_list()
await Owner.find(Owner.beanie_state.revision_id == rev_id).to_list()
```

## `beanie_model`

```python
Owner.beanie_model.collection_name  # "owners"
Owner.beanie_model.settings  # the Settings of the class
Owner.beanie_model.use_state_management  # True
Owner.beanie_model.database("eu")  # Database handle for alias "eu"
Owner.beanie_model.databases  # Mapping[str, Database] of prepared handles
```

It also has `bson_encoders`, `model_type`, `inspect_collection()`, `pymongo_database()`, and `pymongo_collection()`. See [Several databases](multiple-databases.md) for switching databases with `Model.beanie_model.database("name")`.

## `beanie_links`

```python
Pet.beanie_links.fields  # {"owner": ...}, the link fields by name
Owner.beanie_links.link_from_id(owner.id)  # a Link to the owner
owner.beanie_links.to_ref()  # the DBRef of this document
```

`to_ref()` needs a document. On a class it raises `UsageError` with a hint.

## `beanie_family`

```python
Car.beanie_family.class_id  # "Vehicle.Car"
Car.beanie_family.root  # Vehicle
Car.beanie_family.parent  # Vehicle
Vehicle.beanie_family.children  # {"Vehicle.Car": Car}
Car.beanie_family.class_key  # the stored key of the class id, to use in a query
```

`class_key` is a reference to the stored field of the class id (`_class_id` by default), so `Animal.find(Dog.beanie_family.class_key == "dog", with_children=True)` works whatever the setting `class_key` says.

See [Inheritance](inheritance.md).

## A field cannot start with `beanie_`

A field or an alias that starts with `beanie_` (for example `beanie_extra: int = 0`) is refused when you call `init_beanie()`, raising `InitError` with a hint. The prefix belongs to Beanie.

## A field cannot have the name of a method

A field of a `Document` with the name of one of its methods (such as `count`, `save`, `insert`, `find` or `max`) would stand in the place of the method, so `init_beanie()` raises `InitError`. To keep the stored name, rename the field and give it an alias:

```python
class Counter(Document):
    total: int = Field(default=0, alias="count")
```

## The 2.x names

The names of Beanie 2.x still work. Each gives a `DeprecationWarning` that names the new place, and the result is the same as the new name. The warning has no version of removal. See [Deprecated](../project/deprecated.md) for the warning text and how to see the warnings.

`pymongo_db` and `pymongo_collection` are properties of the settings object (`Model.get_settings().pymongo_db`), not of the model.

| Old name | New name |
|---|---|
| `Model.get_settings()` | `Model.beanie_model.settings` |
| `Model.get_collection_name()` | `Model.beanie_model.collection_name` |
| `Model.get_bson_encoders()` | `Model.beanie_model.bson_encoders` |
| `Model.get_model_type()` | `Model.beanie_model.model_type` |
| `Model.get_link_fields()` | `Model.beanie_links.fields` |
| `Model.use_state_management()` | `Model.beanie_model.use_state_management` |
| `Model.inspect_collection()` | `Model.beanie_model.inspect_collection()` |
| `Document.is_changed` | `Document.beanie_state.is_changed` |
| `Document.has_changed` | `Document.beanie_state.has_changed` |
| `Document.get_changes()` | `Document.beanie_state.changes()` |
| `Document.get_previous_changes()` | `Document.beanie_state.previous_changes()` |
| `Document.rollback()` | `Document.beanie_state.rollback()` |
| `Document.sync()` | `Document.refresh()` |
| `Document.get_saved_state()` | `Document.beanie_state.saved_state` |
| `Document.get_previous_saved_state()` | `Document.beanie_state.previous_saved_state` |
| `pymongo_db` | `Model.beanie_model.pymongo_database()` |
| `pymongo_collection` | `Model.beanie_model.pymongo_collection()` |
| `MergeStrategy.local` | `MergeStrategy.LOCAL` |
| `MergeStrategy.remote` | `MergeStrategy.REMOTE` |
| `Granularity.seconds` | `Granularity.SECONDS` |
| `Granularity.minutes` | `Granularity.MINUTES` |
| `Granularity.hours` | `Granularity.HOURS` |
| `GeoWithinTypes.Polygon` | `GeoWithinTypes.POLYGON` |
| `GeoWithinTypes.MultiPolygon` | `GeoWithinTypes.MULTI_POLYGON` |
