# MongoDB operators in Beanie

Beanie names a class after the MongoDB operator it repeats. The module tells
which language of MongoDB the name is in:

- `beanie.operators`: operators of queries and updates, for example `In`,
  `Set` and `Push`;
- `beanie.agg`: expressions and accumulators of aggregation, for example
  `Upper`, `Sum` and `Push`;
- `beanie.search`: operators of Atlas Search, for example `SearchText` and `Phrase`;
- `beanie.actions`: events of document hooks, for example `Insert` and
  `Replace`. These are events of Beanie, not operators of MongoDB.

A name that is in two of these modules is one MongoDB operator in two
languages, not two meanings of one word:

| Name | MongoDB operator | `beanie.operators` | `beanie.agg` | `beanie.search` |
|---|---|---|---|---|
| `AddToSet` | `$addToSet` | update operator | `$group` accumulator | - |
| `Max` | `$max` | update operator | `$group` accumulator, expression | - |
| `Min` | `$min` | update operator | `$group` accumulator, expression | - |
| `Mod` | `$mod` | query operator | expression | - |
| `Push` | `$push` | update operator | `$group` accumulator | - |
| `Size` | `$size` | query operator | expression | - |
| `Type` | `$type` | query operator | expression | - |

## Find the name of an operator

For an operator of queries and updates, this is its name in `beanie.operators` (`from beanie.operators import In`). The operators and expressions of aggregation are in `beanie.agg`. Their names are not made from the operator by a rule (`$toUpper` is `agg.Upper`, `$stdDevSamp` is `agg.Std`, `$cond` is `agg.When`), so look a name up in the reference of the module; the docstring of a class says what it repeats.

<!-- operator-table:start -->
| MongoDB operator | `beanie.operators` |
|---|---|
| `$addToSet` | `AddToSet` |
| `$all` | `All` |
| `$and` | `And` |
| `$bit` | `Bit` |
| `$bitsAllClear` | `BitsAllClear` |
| `$bitsAllSet` | `BitsAllSet` |
| `$bitsAnyClear` | `BitsAnyClear` |
| `$bitsAnySet` | `BitsAnySet` |
| `$box` | `Box` |
| `$currentDate` | `CurrentDate` |
| `$elemMatch` | `ElemMatch` |
| `$exists` | `Exists` |
| `$expr` | `Expr` |
| `$geoIntersects` | `GeoIntersects` |
| `$geoWithin` | `GeoWithin` |
| `$gt` | `GT` |
| `$gte` | `GTE` |
| `$in` | `In` |
| `$inc` | `Inc` |
| `$jsonSchema` | `JsonSchema` |
| `$lt` | `LT` |
| `$lte` | `LTE` |
| `$max` | `Max` |
| `$min` | `Min` |
| `$mod` | `Mod` |
| `$mul` | `Mul` |
| `$ne` | `NE` |
| `$near` | `Near` |
| `$nearSphere` | `NearSphere` |
| `$nin` | `NotIn` |
| `$nor` | `Nor` |
| `$not` | `Not` |
| `$or` | `Or` |
| `$pop` | `Pop` |
| `$pull` | `Pull` |
| `$pullAll` | `PullAll` |
| `$push` | `Push` |
| `$regex` | `RegEx` |
| `$rename` | `Rename` |
| `$set` | `Set` |
| `$setOnInsert` | `SetOnInsert` |
| `$size` | `Size` |
| `$text` | `Text` |
| `$type` | `Type` |
| `$unset` | `Unset` |
<!-- operator-table:end -->

`Eq` has no row: it writes the plain `{field: value}` match, which has no operator, and `GeoWithinTypes` is the list of shapes for `GeoWithin`, not an operator.

## `agg.ReplaceAll`

The function of aggregation that replaces text is `agg.ReplaceAll`, because it
repeats `$replaceAll`. With `first=True` it repeats `$replaceOne`:

```python
from beanie import agg

agg.ReplaceAll("name", "a", "b")              # $replaceAll
agg.ReplaceAll("name", "a", "b", first=True)  # $replaceOne
```

It is not called `Replace`, because `beanie.actions.Replace` is the event of a
hook (see [Event-based actions](actions.md)), and not an operator of MongoDB.

## Operand validation

Query operators check the Python types and shapes of their operands and raise
`QueryError` with a hint when an argument has the wrong type or shape (in the
constructor for field operators such as `Size`, `Mod`, `Exists`, or
`BitsAllSet`, and when compiled via `.query` for `Or`, `And`, `Nor`, and
multi-key `Not`).

To stay forward-compatible with current and future MongoDB versions, Beanie
does not maintain hardcoded allow-lists of database-version-dependent values:

- `Type` checks that the argument is a non-empty string, an integer, or a
  non-empty sequence of them, and forwards BSON type names and numbers to
  MongoDB as given.
- `RegEx` checks that `pattern` is a string or compiled `re.Pattern` and
  `options` is a string or `None`, and forwards regex flag letters to MongoDB
  as given.
- `GeoIntersects` and `GeoWithin` check that `geo_type` is a non-empty string
  and `coordinates` is a sequence, and forward the GeoJSON shape name to
  MongoDB as given.
