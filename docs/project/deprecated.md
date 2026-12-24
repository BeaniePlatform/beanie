# Deprecated in Beanie 3.0

Everything that Beanie 3 keeps working only so that old code does not break gives a `DeprecationWarning` when you call or import it. This page lists all of it with the new name. The text of a warning names no version. An old name is removed no earlier than three releases and three months after the first release that warns, whichever is later.

Every warning has the same text, in the style of pydantic:

```text
<old name> is deprecated, use <new name>. It will be removed in a future release.
```

The old name still works and gives the same result as the new one. The warning points at the line of your code that used the old name.

## See the warnings

Python hides a `DeprecationWarning` outside `__main__` by default. To see every one, run your tests with warnings as errors:

=== "CLI (python -W)"

    ```bash
    python -W error::DeprecationWarning -m pytest
    ```

=== "pyproject.toml (pytest)"

    ```toml title="pyproject.toml"
    [tool.pytest.ini_options]
    filterwarnings = ["error::DeprecationWarning"]
    ```

## The list

| What | Old | New |
|---|---|---|
| State of a document | `doc.is_changed` | `doc.beanie_state.is_changed` |
| | `doc.has_changed` | `doc.beanie_state.has_changed` |
| | `doc.get_changes()` | `doc.beanie_state.changes()` |
| | `doc.get_previous_changes()` | `doc.beanie_state.previous_changes()` |
| | `doc.rollback()` | `doc.beanie_state.rollback()` |
| Reload a document | `await doc.sync()` | `await doc.refresh()` |
| | `doc.get_saved_state()` | `doc.beanie_state.saved_state` |
| | `doc.get_previous_saved_state()` | `doc.beanie_state.previous_saved_state` |
| Names of settings | `Settings.class_id` | `Settings.class_key` |
| | `Settings.class_id_value` | `Settings.class_value` |
| Index on a field | `Indexed(type, ...)` as the type of the field | `Annotated[type, Indexed(...)]` |
| Parameter of `init_beanie` | `recreate_views=True` | `on_view_change=ViewChange.RECREATE` |
| Time series settings | `TimeSeriesConfig.bucket_rounding_second` | `TimeSeriesConfig.bucket_rounding_seconds` |
| Database of a model | `Settings.pymongo_db` | `Model.beanie_model.pymongo_database()` |
| | `Settings.pymongo_collection` | `Model.beanie_model.pymongo_collection()` |
| Members of enums | `MergeStrategy.local`, `MergeStrategy.remote` | `MergeStrategy.LOCAL`, `MergeStrategy.REMOTE` |
| | `Granularity.seconds`, `.minutes`, `.hours` | `Granularity.SECONDS`, `Granularity.MINUTES`, `Granularity.HOURS` |
| | `GeoWithinTypes.Polygon`, `.MultiPolygon` | `GeoWithinTypes.POLYGON`, `GeoWithinTypes.MULTI_POLYGON` |
| Reading a model | `Model.get_settings()` | `Model.beanie_model.settings` |
| | `Model.get_collection_name()` | `Model.beanie_model.collection_name` |
| | `Model.get_bson_encoders()` | `Model.beanie_model.bson_encoders` |
| | `Model.get_model_type()` | `Model.beanie_model.model_type` |
| | `Model.use_state_management()` | `Model.beanie_model.use_state_management` |
| | `Model.inspect_collection()` | `Model.beanie_model.inspect_collection()` |
| | `Model.get_link_fields()` | `Model.beanie_links.fields` |
| Options of `beanie migrations run` (and `beanie migrations new` for `--path`, `-p`) | `--connection-uri`, `-uri` | `--connection-string` |
| | `--database_name`, `-db` | `--database` |
| | `--path`, `-p` | `--out` |
| Settings of a migration (`MigrationSettings`, `pyproject.toml`, environment) | `connection_uri` | `connection_string` |
| | `database_name` | `database` |
| | `path` | `out` |
| Names of the root command in `beanie.executors.migrate` | `migrate.migrations`, `migrate.main` | `beanie.executors.cli.cli`, `beanie.executors.cli.main` |
| Migration function | `output_document.address.city = "x"` (a write into a nested name) | `output_document.address = Address(city="x")` |
| Command line | `beanie migrate` | `beanie migrations run` |
| | `beanie new-migration` | `beanie migrations new` |

A setting name in `Settings` warns once for each class and name, when the class is set up. The two commands of the command line print the same text on `stderr`, not a Python warning.

## Old import paths

A name that moved to a module named for what it is still imports from the old place and warns. The warning names the new import; change each line by hand (see [Migrating from 2.x](migrating-from-2x.md)).

### Names on a package

| Old module | How many names | Example |
|---|---|---|
| `beanie` | 29 | `from beanie import PydanticObjectId` becomes `from beanie.fields import PydanticObjectId` |

### Old modules of Beanie 2

Importing one of these modules warns. The names in it are the objects of the new place.

| Old module | New place |
|---|---|
| `beanie.migrations.controllers.free_fall` | `beanie.migrations` |
| `beanie.migrations.controllers.iterative` | `beanie.migrations` |
| `beanie.odm.actions` | `beanie.actions` |
| `beanie.odm.bulk` | `beanie.bulk` |
| `beanie.odm.custom_types` | `beanie.fields` |
| `beanie.odm.custom_types.bson.binary` | `beanie.fields` |
| `beanie.odm.custom_types.decimal` | `beanie.fields` |
| `beanie.odm.documents` | `beanie`, `beanie.documents` |
| `beanie.odm.enums` | `beanie.queries` |
| `beanie.odm.fields` | `beanie.fields` |
| `beanie.odm.operators.find.array` | `beanie.operators` |
| `beanie.odm.operators.find.bitwise` | `beanie.operators` |
| `beanie.odm.operators.find.comparison` | `beanie.operators` |
| `beanie.odm.operators.find.element` | `beanie.operators` |
| `beanie.odm.operators.find.evaluation` | `beanie.operators` |
| `beanie.odm.operators.find.geospatial` | `beanie.operators` |
| `beanie.odm.operators.find.logical` | `beanie.operators` |
| `beanie.odm.operators.update.array` | `beanie.operators` |
| `beanie.odm.operators.update.bitwise` | `beanie.operators` |
| `beanie.odm.operators.update.general` | `beanie.operators` |
| `beanie.odm.queries.aggregation` | `beanie.queries` |
| `beanie.odm.queries.delete` | `beanie.queries` |
| `beanie.odm.queries.find` | `beanie.queries` |
| `beanie.odm.queries.update` | `beanie.queries` |
| `beanie.odm.settings.timeseries` | `beanie.settings` |
| `beanie.odm.utils.init` | `beanie` |
| `beanie.odm.utils.update_merge` | `beanie.exceptions` |
| `beanie.odm.views` | `beanie` |

## Not on this page

- Ten exception names of Beanie 2.2.0 (`DocumentNotFound`, `NotSupported` and the like) warn like the names above; the table is in [Errors](../odm/errors.md#old-names).
- Things that were removed and now raise an error with a hint (the `Collection` inner class) are in [Migrating from 2.x](migrating-from-2x.md).
