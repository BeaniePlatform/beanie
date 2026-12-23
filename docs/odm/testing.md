# Testing your app

`init_beanie()` keeps some state for the whole process: which databases each model is prepared for, which collection each class owns, the names of the models and the cache backends. A test that calls `init_beanie()` again, with other databases or other models, starts from what the test before it left. `beanie.testing.reset()` puts all of it back, so each test starts like a fresh process.

The shortest fixture uses `init_test_db()`: it makes a client and a database with an own name (`beanie_test_` and a random part), calls `init_beanie()` and gives you a handle. `close()` of the handle calls `reset()`, drops the database and closes the client, even when the test failed.

```python
import pytest

from beanie.testing import init_test_db


@pytest.fixture
async def db():
    async with init_test_db([Product], dsn=DSN) as handle:
        yield handle.database
```

`init_test_db(document_models, *, dsn="mongodb://localhost:27017", name=None, **init_options)` returns a `ThrowawayDatabase` with `client`, `database` and `name`. Other options (`skip_indexes=True`, `fast_start=True`) go to `init_beanie()` unchanged. Nothing is read from the environment: the address of the server is the `dsn` argument. Without `async with`: `handle = await init_test_db([Product])` and `await handle.close()` at the end. The handle is for one database; for several databases write `init_beanie()` and `reset()` yourself, as below.

`reset()` alone is for a fixture you write yourself:

```python
import pytest

from beanie import init_beanie
from beanie.testing import reset


@pytest.fixture
async def db(mongo_client):
    database = mongo_client["test_shop"]
    await init_beanie(database=database, document_models=[Product])
    yield database
    reset()
    await mongo_client.drop_database("test_shop")
```

`reset()` forgets:

- the databases each model was prepared for (`init_beanie()` and `add_database()`), and the active `Database` block that is open,
- the collections of other databases that Beanie kept,
- the owner of each collection and the classes that were set up,
- the names of the models that string links are resolved from,
- the cache backends and what depends on each collection,
- the server version that was read for each client,
- the settings that init gave each class and the paths of the `Sensitive` fields: every class is "not initialized" again until the next `init_beanie()`.

An open `Database` block is forgotten in the context that calls `reset()` (the test); a task that was started inside the block keeps its own.

It does not close a client, does not touch a database and does not delete a document: drop the test database yourself. Call `init_beanie()` again after it.

There is no pytest plugin and no fixture is registered for you: you write the fixture, as above. A plugin may come later without a change of these functions.
