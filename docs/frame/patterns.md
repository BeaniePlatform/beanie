# Longer patterns

Tasks that analysts ask for and that take several steps in Frame: sessions, streaks, cohorts, a weighted mean, an interpolation. Each one below was run on a real MongoDB (6.0 and 8.0), and the output shown is what the run printed.

The steps are long, but each one is a plain Frame step. A window value may sit inside an expression (`agg.Col("x") / agg.Sum("x").over(...)`), so most of the length comes from the task, not from the rules.

## The models and the data

```python
from datetime import datetime

from beanie import Document, agg
from beanie.queries import Frame


class Sale(Document):
    region: str
    product: str
    day: datetime
    amount: float
    qty: int


class Event(Document):
    user: str
    at: datetime


class Login(Document):
    user: str
    day: datetime


class Reading(Document):
    sensor: str
    day: datetime
    value: float | None = None


class Rate(Document):
    region: str
    valid_from: datetime
    rate: float
```

The data, all in 2026:

| Model | Rows |
|---|---|
| `Sale` | north: tea 1 March 10 (qty 1), tea 2 March 20 (2), coffee 4 March 30 (3), tea 9 March 40 (1). south: coffee 1 March 5 (2), tea 3 March 15 (1), coffee 10 March 25 (4), cocoa 11 March 35 (1) |
| `Event` | ann at 10:00, 10:20, 12:00 and 12:10 on 2 March; bob at 09:00 and 09:05 on 2 March |
| `Login` | ann on 5 Jan, 10 Feb, 1, 2, 3, 5 and 6 March; bob on 20 Jan, 2 and 4 March; cat on 2 and 20 Feb |
| `Reading` | s1: 1 March 10, 2 and 3 March no value, 4 March 40. s2: 1 March 100, 2 March no value, 3 March 120 |
| `Rate` | north: 1.0 from 1 March, 1.1 from 5 March. south: 2.0 from 1 March, 2.2 from 10 March |

## The weighted mean

The mean of the amount of each region, weighted by `qty`. There is no weighted mean accumulator: make the product, add the products and the weights in a group, divide.

```python
await (
    Frame(Sale)
    .with_columns(weighted=agg.Col("amount") * agg.Col("qty"))
    .group_by("region")
    .agg(top=agg.Sum("weighted"), weight=agg.Sum("qty"))
    .with_columns(mean=agg.Col("top") / agg.Col("weight"))
    .select("region", "mean")
    .sort("region")
    .to_list()
)
# {"region": "north", "mean": 25.714285714285715}
# {"region": "south", "mean": 20.0}
```

## A week that starts on Monday

MongoDB starts a week on Sunday, so `time_bucket("day", "week")` puts 1 March 2026 (a Sunday) with the week after it. To start on Monday, move the date one day back, cut it to the week, and move it one day forward:

```python
await (
    Frame(Sale)
    .with_columns(
        week=agg.DateAdd(
            agg.DateTrunc(agg.DateAdd("day", -1, "day"), "week"), 1, "day"
        )
    )
    .group_by("week")
    .agg(total=agg.Sum("amount"))
    .sort("week")
    .to_list()
)
# {"week": datetime(2026, 2, 23), "total": 15.0}
# {"week": datetime(2026, 3, 2), "total": 65.0}
# {"week": datetime(2026, 3, 9), "total": 100.0}
```

The 1 March sales (10 and 5) are in the week of Monday 23 February.

## Sessions: a new session after a pause

A new session starts when the gap to the previous event of the same user is longer than 30 minutes. Find the gap, flag the first event of a session, and add the flags up:

```python
gap = 30 * 60 * 1000  # 30 minutes in milliseconds
await (
    Frame(Event)
    .with_columns(
        before=agg.Shift("at", -1).over(partition_by="user", sort="at")
    )
    .with_columns(
        new=agg.When(
            agg.IsNull("before"),
            1,
            agg.When((agg.Col("at") - agg.Col("before")) > gap, 1, 0),
        )
    )
    .with_columns(
        session=agg.Sum("new").over(
            partition_by="user", sort="at", window="running"
        )
    )
    .group_by("user", "session")
    .agg(events=agg.Count())
    .sort("user", "session")
    .to_list()
)
# {"user": "ann", "session": 1, "events": 2}
# {"user": "ann", "session": 2, "events": 2}
# {"user": "bob", "session": 1, "events": 2}
```

A date minus a date is a number of milliseconds, so the limit is written in milliseconds.

## The longest streak of days in a row

The days of one run have the same value of "day number minus row number". Number the days, number the rows, subtract, count each run, and take the longest:

```python
start = datetime(2026, 1, 1)
await (
    Frame(Login)
    .unique("user", "day")
    .with_columns(number=agg.DateDiff(start, "day", "day"))
    .with_columns(row=agg.RowNumber().over(partition_by="user", sort="day"))
    .with_columns(run=agg.Col("number") - agg.Col("row"))
    .group_by("user", "run")
    .agg(days=agg.Count())
    .group_by("user")
    .agg(longest=agg.Max("days"))
    .sort("user")
    .to_list()
)
# {"user": "ann", "longest": 3}
# {"user": "bob", "longest": 1}
# {"user": "cat", "longest": 1}
```

`unique("user", "day")` first, so a user who logs in twice on one day counts the day once.

## The top n and the rest as "other"

The two products with the biggest total, and everything else in one row:

```python
await (
    Frame(Sale)
    .group_by("product")
    .agg(total=agg.Sum("amount"))
    .with_columns(place=agg.Rank().over(sort="-total"))
    .with_columns(
        label=agg.When(agg.Col("place") <= 2, agg.Col("product"), "other")
    )
    .group_by("label")
    .agg(total=agg.Sum("total"))
    .sort("-total")
    .to_list()
)
# {"label": "tea", "total": 85.0}
# {"label": "coffee", "total": 60.0}
# {"label": "other", "total": 35.0}
```

## Cohorts and retention

Group the users by the month of their first login, and count how many were active in each month after it:

```python
await (
    Frame(Login)
    .with_columns(
        first=agg.Min("day").over(partition_by="user", window="all")
    )
    .with_columns(
        cohort=agg.DateTrunc(agg.Col("first"), "month"),
        months=agg.DateDiff(
            agg.DateTrunc(agg.Col("first"), "month"),
            agg.Col("day"),
            "month",
        ),
    )
    .group_by("cohort", "months")
    .agg(users=agg.CountDistinct("user"))
    .sort("cohort", "months")
    .to_list()
)
# {"cohort": datetime(2026, 1, 1), "months": 0, "users": 2}
# {"cohort": datetime(2026, 1, 1), "months": 1, "users": 1}
# {"cohort": datetime(2026, 1, 1), "months": 2, "users": 2}
# {"cohort": datetime(2026, 2, 1), "months": 0, "users": 1}
```

Ann and Bob started in January; one of them came back in February and both in March. Cat started in February.

## Interpolation inside a group

A missing value between two known values is on the line between them. Keep a copy of the value and of its day, carry the last known pair forward and the next known pair backward, and put the day on the line:

```python
await (
    Frame(Reading)
    .with_columns(
        before=agg.Col("value"),
        after=agg.Col("value"),
        before_day=agg.When(agg.NotNull("value"), agg.Col("day"), None),
        after_day=agg.When(agg.NotNull("value"), agg.Col("day"), None),
    )
    .forward_fill("before", "before_day", sort="day", partition_by="sensor")
    .backward_fill("after", "after_day", sort="day", partition_by="sensor")
    .with_columns(
        filled=agg.When(
            agg.NotNull("value"),
            agg.Col("value"),
            agg.Col("before")
            + (agg.Col("after") - agg.Col("before"))
            * (agg.Col("day") - agg.Col("before_day"))
            / (agg.Col("after_day") - agg.Col("before_day")),
        )
    )
    .select("sensor", "day", "filled")
    .sort("sensor", "day")
    .to_list()
)
# s1: 10.0, 20.0, 30.0, 40.0 (1 to 4 March)
# s2: 100.0, 110.0, 120.0 (1 to 3 March)
```

A missing value at the start or at the end of a series has no pair on one side and stays missing (`before` or `after` is null).

## A sample of n rows from each group

`sample(n)` takes rows from all the rows. For a sample inside each group, give every row a random number, number the rows of the group by it, and keep the first n:

```python
await (
    Frame(Sale)
    .with_columns(random=agg.Op("$rand"))
    .with_columns(
        place=agg.RowNumber().over(partition_by="region", sort="random")
    )
    .filter(agg.Col("place") <= 2)
    .group_by("region")
    .agg(rows=agg.Count())
    .sort("region")
    .to_list()
)
# {"region": "north", "rows": 2}
# {"region": "south", "rows": 2}
```

The rows are different on every run, two from each region.

## A quartile label for each row

Number the rows by the amount, and cut the numbers into four equal parts:

```python
await (
    Frame(Sale)
    .with_columns(
        place=agg.RowNumber().over(sort="amount"),
        rows=agg.Count().over(window="all"),
    )
    .with_columns(quartile=agg.Ceil(agg.Col("place") * 4 / agg.Col("rows")))
    .select("amount", "quartile")
    .sort("amount")
    .to_list()
)
# amounts 5 and 10: quartile 1, 15 and 20: 2, 25 and 30: 3, 35 and 40: 4
```

Rows with the same amount get different places, so they can fall into different quartiles. The label is the number of the part of the ranking, not a cut of the value.

## The value that was valid on a date (as-of join)

For each sale, the rate of its region that was valid on its day: the latest `valid_from` that is not after the day. Join all the rates of the region, keep those that are not after the day, put the latest first, and keep one row for each sale:

```python
await (
    Frame(Sale, links=False)
    .join(Rate, left_on="region", right_on="region", as_="r")
    .filter(agg.Col("r.valid_from") <= agg.Col("day"))
    .sort("-r.valid_from")
    .unique("_id", keep="first")
    .select("region", "day", rate=agg.Col("r.rate"))
    .sort("region", "day")
    .to_list()
)
# north: 1 March 1.0, 2 March 1.0, 4 March 1.0, 9 March 1.1
# south: 1 March 2.0, 3 March 2.0, 10 March 2.2, 11 March 2.2
```

A sale with no rate before its day is dropped (the join is an inner join). The join makes one row for every rate of the region first, so it is not for regions with thousands of rates.

## The values of a group in one text

The products of each region in the order of the day, in one text. Collect them in a list, then fold the list into a text with `$reduce`:

```python
await (
    Frame(Sale)
    .sort("day")
    .group_by("region")
    .agg(items=agg.Push("product"))
    .with_columns(
        products=agg.Op(
            "$reduce",
            {
                "input": "$items",
                "initialValue": "",
                "in": {
                    "$concat": [
                        "$$value",
                        {"$cond": [{"$eq": ["$$value", ""]}, "", ", "]},
                        "$$this",
                    ]
                },
            },
        )
    )
    .select("region", "products")
    .sort("region")
    .to_list()
)
# {"region": "north", "products": "tea, tea, coffee, tea"}
# {"region": "south", "products": "coffee, tea, coffee, cocoa"}
```

The text inside the dictionary (`"$items"`, `"$$value"`) is written as MongoDB reads it. A `null` in the list makes the whole text `None` (checked), so remove the nulls first (`filter({"product": {"$ne": None}})`).
