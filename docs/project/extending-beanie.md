# Extending Beanie

Beanie 3 has a short, explicit list of places where you can plug in your own code. For each one the page says what you must write, and what has a default. Each has a protocol or a base class. Both `CacheBackend` (checked at `init_beanie()`) and `Strategy` / `Transport` (checked when building `Backend`, raising `AuthSetupError`) are validated at hand-over so a missing method fails immediately with a clear name. The remaining protocols (`Accumulator`, `AsyncTransport`) support `isinstance` checks in your tests and fail on first call if a method is missing.

Everything that is not on this list is not an extension point in 3.x. That includes the task classes of the queue and every name that starts with an underscore: they can change in a minor release.

## The list

| What | You write | Where |
|---|---|---|
| A cache for query results | a `CacheBackend` | `beanie.cache` |
| A group accumulator or an expression | an `Accumulator` (an `Expression`) | `beanie.agg` |
| How a request proves who sends it | a `Strategy` | `beanie.auth` |
| The HTTP transport of the login code | an `AsyncTransport` | `beanie.auth.transport` |

## A cache backend

`CacheBackend` has three methods you must write and two that have a default.

| Member | Async? | Must you write it | What it does |
|---|---|---|---|
| `get(scope, key)` | yes (`async def`) | yes | returns `CacheRead(value or None, version)` |
| `set(scope, key, value, version)` | yes (`async def`) | yes | stores a value under the version `get` gave |
| `invalidate(scope)` | yes (`async def`) | yes | makes the version of the scope a new one |
| `bind_codec_options(scope, options)` | no (`def`) | no, default does nothing | tells a backend that stores BSON which options to use |
| `close()` | yes (`async def`) | no, default does nothing | releases a connection pool; Beanie never calls it |

Subclass `CacheBackend` and set it in the `Settings` of a model. A full example is in [Cache](../odm/cache.md#another-place-for-the-cache). An object that has only `get`, `set` and `invalidate` and no base class is refused when `init_beanie()` runs, with an error that names the missing members: without `bind_codec_options` a hit would differ from a miss for time zones and UUIDs.

`LRUCache` (in `beanie.cache`) is the default backend. `RedisCache` (`beanie.cache.redis`), `ValkeyCache` (`beanie.cache.valkey`) and `MemcachedCache` (`beanie.cache.memcached`) are ready ones. They are `CacheBackend` objects, and the client that each takes is a protocol too (`RespClient`, `MemcachedClient` in `beanie.cache.clients`), so a compatible client works.

## An accumulator

`Accumulator` is an `Expression`, the root of everything in `beanie.agg`. You must write `compile()`. `post` and `extra` have a default.

| Member | Must you write it | What it does |
|---|---|---|
| `compile()` | yes | the `$group` accumulator, for example `{"$sum": "$n"}` |
| `post(name)` | no, default `None` | an expression run on the grouped value `"$name"` before it is returned |
| `extra(name)` | no, default `{}` | more `$group` accumulators this one needs; they are read by `post` and are not in the result |

```python
from beanie import agg


class SumOfSquares(agg.Accumulator):
    def __init__(self, field: str) -> None:
        self.field = field

    def compile(self) -> dict:
        return {"$sum": {"$multiply": [f"${self.field}", f"${self.field}"]}}


await (
    Order.find()
    .frame()
    .group_by("status")
    .agg(squares=SumOfSquares("total"))
    .to_list()
)
```

`over(...)` of your accumulator gives a window column, as for the ones that come with Beanie.

## A way to prove who sends a request

A `Strategy` has one method, `async identify(auth, credential, request)`. It always answers with an `Identified`: the `AuthResult` when it knows the credential, or a reason why not (`IdentifyReason.INVALID`, `EXPIRED`, ...). A bearer token that is refused is refused for the request, whatever the other backends say. Put it in a `Backend` beside a transport that finds the credential:

```python
from beanie.auth import (
    AuthResult,
    Backend,
    BearerTransport,
    Identified,
    IdentifyReason,
)


class FixedKeyStrategy:
    async def identify(self, auth, credential, request):
        user = None
        if credential.value == "the-key":
            user = await auth.find_user("name", "robot")
        if user is None:
            return Identified(
                principal=None,
                reason=IdentifyReason.INVALID,
                credential=credential,
                retry_after=None,
            )
        return Identified(
            principal=AuthResult(user=user, method="key"),
            reason=None,
            credential=credential,
            retry_after=None,
        )


backend = Backend(BearerTransport(), FixedKeyStrategy())
```

The strategies that come with Beanie (`SessionStrategy`, `JWTStrategy`, `BasicStrategy`, `TokenStrategy`, `ExternalJWTStrategy`, and `AWSALBStrategy` in `beanie.auth.external`) all implement `Strategy`. `ExternalJWTStrategy` takes a `JWKSCache`, the keys of one provider fetched from a fixed HTTPS address.

## An HTTP transport for the login code

The login code (an OIDC provider, the keys of `JWKSCache`) sends its requests through an `AsyncTransport`: an object with `handle_async_request(request)` and `aclose()`. A test passes a fake one, for example an `httpx2.MockTransport`; production code passes none. Beanie does not name the HTTP library in the signature, so the library can change without a change of the public API.

## Types of other libraries

A public signature of Beanie names only types of `pymongo` and `pydantic` (they are required), the types of the framework for the modules that are for that framework (`beanie.fastapi`, `beanie.auth.fastapi`, `beanie.graphql`), and its own types and protocols. A key of `joserfc`, a client of `redis` or a transport of `httpx2` is never in a signature: you pass something that satisfies the protocol. A test of the package checks this, and the list of exceptions only gets shorter.
