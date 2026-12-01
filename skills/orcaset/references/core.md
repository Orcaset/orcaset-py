# Core Orcaset Modeling Docs

## Layout and code patterns

Follow these rules when building or modifying Orcaset models.

- Organize code so that models and views/outputs are separated. Imports only used by outputs, context creation, query periods and dates, formatting, and printing/saving are all output code that should be separated from model code.
    - Small models (less than ~500 lines): Single file with all outputs behind an `if __name___...` clause.
    - Larger models (greater than ~500 lines): Separate file(s) for model component(s) and output(s). Model should be organized into logical components (e.g., income, balance sheet, schedules, etc). Separate distinct outputs into separate files (e.g., pro forma, sensitivity, etc). Use `if TYPECHECKING` clauses for circular type imports.
- All value and series definitions should be at the module/file level so that they can be imported from external scripts.
- ALWAYS AVOID helper and builder functions for one-off line items, even if there are many similarly constructed line items. Helpers make it harder to modify individual line items and obfuscate definitions. The exception is a component instantiated many times from data rows or created lazily inside a chain (for example contracts, instruments, or assets with successors); build those as records with constructors as described in [components.md](components.md).
- Lift values users may want to sensitize into rules with `Val`.
- NEVER use horizon or end dates in model definitions unless there is a specific financial reason (e.g., loan maturity date, sale date). Series are meant to be infinite; model-level horizons may artificially introduce out of bounds `Na` values on query.
- Type ignore comments and type casts are STRICTLY prohibited. `Any` types are ONLY permitted in cases where an exsistential type is required by the type checker. Any other use of `Any` types is strictly prohibited. Add explicity type annotations if required by the type checker.
- Do not create README or other extraneous files unless requested.
- Use `numpy-financial` if available for IRR, NPV, and similar financial functions.

## Dates and periods

Use `datetime.date` objects to represent dates and `orcaset.Period` for spans of dates.

```py
from collections.abc import Generator
from datetime import date
from dateutil.relativedelta import relativedelta
from orcaset import Period

start = date(2025, 12, 31)
end = date(2026, 3, 31)
q1_2026 = Period(start, end)
# get period from end of current period
q2_2026 = q1_2026.from_end(relativedelta(months=3, day=31))
# get period from start of current period
q4_2026 = q1_2026.from_start(relativedelta(months=-3, day=31))
# shift start and end date by one year
q1_2025 = q1_2026.shift(relativedelta(years=-1))
# generator of sequential periods
quarters_gen: Generator[Period] = Period.seq(start, relativedelta(months=3, day=31))
# list of sequential periods
quarters_list: list[Period] = Period.list(start, relativedelta(months=3, day=31), end)
```

ALWAYS define calendar periods as rolling on the last day of the month unless instructed otherwise.

Correct examples:
- Q1 2025: (2024-12-31, 2025-03-31)
- June 2027: (2027-05-31, 2027-06-30)
- 2000: (1999-12-31, 2000-12-31)

## Maybe

`Maybe[V]` is a union type of `V` and the `NaType` singleton `Na` that represents the absence of some value.

```py
Na: NaType = NaType()
"""Singleton 'no value'. Misses are values, never exceptions."""

type Maybe[V] = V | NaType
```

Example functions and types for working with `Maybe[V]` objects.

```py
from orcaset import Maybe, Na, isna, maybe

rate: Maybe[float] = maybe.some(0.1)
print(isna(rate))  # False
print(isna(Na))  # True

print(maybe.value_or(Na, 0.15))  # 0.15
print(maybe.value_or(rate, 0.15))  # 0.1


# Na propagating map
def double(x: float) -> float:
    return x * 2


maybe.map_some(double)(Na)  # Maybe[float]: Na
maybe.map_some(double)(rate)  # Maybe[float]: 0.2


# Na propagating map2
def divisable(x: float, y: float) -> float:
    return x % y == 0


maybe.map2_some(divisable)(Na, 2)  # Maybe[float]: Na
maybe.map2_some(divisable)(rate, 2)  # Maybe[float]: 0.2
```

The `maybe` module holds convenience `Na` propagating functions for `sum_some`, `sub_some`, `mul_some`, `div_some`, and `neg_some` as well as `combine_some` that is a `mapn` type function. It also has a `some` function that lifts a `V` into a `Maybe[V]` type.

## Basic structure

Models are build around unkeyed and keyed effect handlers that resolve values, trace dependencies, and cache values within an evaluation context. Effects are managed with generators that request values fro the evaluation context with `yield` and return their own resolved value.

```py
from orcaset import Effect, Fn, Val, get

# lift a value into an unkeyed rule
growth_rate = Val(value=0.05, name="Growth rate")
# create a new unkeyed rule that depends on the growth rate
shocked_growth_rate = Fn(fn=lambda: (yield from get(growth_rate)) * 0.5, name="Shocked rate")


# created an Fn unkeyed rule by decorating a function that can't fit in a lambda
@Fn.define(name="Contingent rate")
def contingent_rate() -> Effect[float]:
    base_rate = yield from get(growth_rate)
    if base_rate > 0.1:
        return base_rate + 0.2
    else:
        return base_rate
```

Every rule takes an optional keyword-only `name`, used to label it in dependency traces and statement rows. Name the rules a reader will look for: statement lines, assumptions, and key results. Leave intermediate rules unnamed; they get a short derived name instead. Decorated functions use the function's name (`@Fn.define` with no arguments names the rule `contingent_rate`), `Val` uses a short `repr` of its value, `ops` combinators describe their inputs (`add(Revenue, COGS)`, `scale(COGS, 0.3)`), and anything else gets `Kind#n` (e.g. `Series#12`). Statement rows require an explicit `name`. Reading a name never evaluates a rule.

Values are resolved with a context. Each context caches all rule values, so they are NEVER recalculated within a context. For example, resolving `contingent_rate` only prints `Calculating contingent rate` the first time it is queried.

```py
from orcaset import Context

ctx = Context()
print(ctx.get(growth_rate))
# 0.05
print(ctx.get(shocked_growth_rate))
# 0.025
print(ctx.get(contingent_rate))
# Calculating contingent rate
# 0.05
print(ctx.get(contingent_rate))
# 0.05
```

`KeyedVal` and `KeyedFn` similarly lift mappings and functions that take a single argument into rules respectively. Resolve them using `get_at(rule, parameter)`.

## Time series

Create line items representing sequential values over time using `Series[Key, CellType, QueryType]`.

`Series` holds a rule with a lazy linked chain of `Key, CellType` pairs that are strictly increasing, non-overlapping by key and a `Key -> QueryType` query function that folds over the chain to return interpolated/aggregated values.

```py
from orcaset import Chain, Cons, Series

cons_tail = Cons(
    key=date(2026, 3, 31),
    value=Val(value=200.0, name="Constant"),
    tail=Val(None, name="Cons end"),
)
cons_head = Cons(
    key=date(2025, 12, 31),
    value=Val(value=100.0, name="Constant"),
    tail=Val(cons_tail, name="Cons tail"),
)
chain: Chain[date, float] = Val(value=cons_head, name="Chain")


def last(key: date, chain: Chain[date, float]) -> Effect[Maybe[float]]:
    """Get the last value <= key or Na if no such value exists"""
    head: Cons[date, float] | None = yield from get(chain)
    if head is None or key < head.key:
        return Na
    while head.key < key:
        tail = yield from get(head.tail)
        if tail is None:
            return (yield from get(head.value))
        head = tail
    return (yield from get(head.value))


series: Series[date, float, Maybe[float]] = Series(chain, last, name="Constant")

ctx = Context()
print(ctx.get_at(series, date(2024, 12, 31)))  # before the first period
# Na
print(ctx.get_at(series, date(2025, 12, 31)))  # in the first period
# 100.0
print(ctx.get_at(series, date(2026, 12, 31)))  # in the second period
# 200.0
print(ctx.get_at(series, date(2027, 12, 31)))  # after the second period
# 200.0
```

Series are typically defined by the the `Series.define` constructor that decorates an unfold step function or with combinators from the `ops` module.

```py
import math
from orcaset import YF, get_at, ops, period_union, query

quarter_offset = relativedelta(months=3, day=31)
initial_year = Period(date(2024, 12, 31), date(2025, 12, 31))
initial_value = 100.0
annual_growth_rate = 0.1


@Series.define(query.accrue(YF.cmonthly), seed=initial_year, name="Line A")
def line_a(period: Period) -> Effect[tuple[Period, float, Period]]:
    if period == initial_year:
        amount = initial_value
    else:
        prior: Maybe[float] = yield from get_at(
            line_a, period.from_start(-quarter_offset)
        )
        if isna(prior):
            raise ValueError(f"Missing prior-quarter line A for {period}")

        amount = prior * math.pow(1.0 + annual_growth_rate, YF.cmonthly(*period))
    return period, amount, period.from_end(quarter_offset)


line_b: Series[Period, Maybe[float], Maybe[float]] = ops.scale(line_a, -0.4, name="Line B")
line_c: Series[Period, Maybe[float], Maybe[float]] = ops.add(
    line_a, line_b, merge_keys=period_union, name="Line C"
)
```

`ops` has combinators for `map`, `map2`, `mapn`, `add`, `mul`, `neg`, `scale`, `sub` and `div`.

An `ops` result has no query of its own. Every query, at any key, queries the sources at that key and combines their answers; the merged domain only supplies the keys of `walk()` and of statement columns. A key coarser than the merged cells therefore gets the operation applied to the sources' answers at that key, not an aggregate of the merged cells. For `add` over accruing sources the two agree. For `mul` and `div` they differ: a quarterly query on monthly `price × volume` multiplies the quarterly price answer by the quarterly volume answer.

To fix the grain instead, reify the result with `resample(source, keys, query)`. Each cell holds `source`'s answer at one of `keys`, and `query` folds those cells:

```py
revenue = ops.mul(price, volume, merge_keys=period_union, name="Revenue")
months = Period.seq(date(2025, 12, 31), relativedelta(months=1, day=31))
monthly_revenue = resample(revenue, months, query.covered, name="Monthly revenue")
```

A quarterly query on `monthly_revenue` sums the three monthly products. `keys` are the ascending cell keys: any iterable, such as a list or a possibly infinite `Period.seq(...)`. To line up with another series, pass its `walk()`, e.g. `resample(revenue, volume.walk(), query.covered)`; only the chain's keys are used.

Other constructors: `Series.of(query, pairs)` builds a series from a list of `(key, value)` pairs (values may be `Thunk`s); `of_cells(pairs)` builds the same chain without a query, e.g. for `Series.flatten` components. `Series.empty(query)` builds a series with no cells, answered entirely by its query; give the type parameters explicitly, e.g. `Series[Period, float, Maybe[float]].empty(query.accrue_drop(YF.cmonthly))`. `clip_periods` and `clip_dates` restrict a series to a window, and `concat_cells` and `flat_map_cells` join chains of chains; see [patterns.md](patterns.md).
Use `orcaset.date_union` as the key merge function for date-keyed series.

A series' raw cells are private. Read values only through its query: `get_at(series, key)` at any key, or `series.walk()` to follow its keys. `walk()` returns a lazy `Chain[K, W]` whose node values are the series' query answers at each cell key; reading keys never forces a value. Use it to loop over a series' domain, or as the input chain to `map_cells`, `scan_cells`, `Series.extend` and `concat_cells`. Series may be infinite, so stop at a key (`keys_until(series.walk(), stop)`) or on a value. Each walked value runs a full query, so a full walk of `n` cells is quadratic for scanning queries.

```py
def total_distributions() -> Effect[Maybe[float]]:
    total = 0.0
    node = yield from get(distributions.walk())  # a finite series
    while node is not None:
        amount = yield from get(node.value)
        if isna(amount):
            return Na
        total += amount
        node = yield from get(node.tail)
    return total
```

The `query` module holds functions for querying over cell chains.
- `exact[K: Key, V](q: K, cells: Chain[K, V]) -> Effect[Maybe[V]]`: Return the value for the cell with `q == K` or `Na` if no exact match exists.
- `covered(q: Period, cells: Chain[Period, Maybe[float]]) -> Effect[Maybe[float]]`: Sum one or more cells that exactly tile `q` or return `Na` on any gap or partial overlap. Useful for over-time flows where partial periods should not be interpolated (e.g., historicals).
- `accrue[V: float | NaType](yf: DayCount) -> QueryFn[Period, V, Maybe[float]]`: Accrue flow cells over a query the cells must cover. A cell wholly inside the query contributes its full value; a cell that extends past the query is prorated by `yf`. Returns `Na` when any date in the query falls outside the cells — before the first, after the last, or in a gap — or when an overlapping cell is `Na`. Use like `query.accrue(YF.cmonthly)`.
- `accrue_drop[V: float | NaType](yf: DayCount) -> QueryFn[Period, V, Maybe[float]]`: Accrue the covered part of the query and ignore the rest. Time before, after, or between cells adds nothing, so a complete miss is `0.0`. An `Na` cell still makes the result `Na`. There is no fill variant; for a non-zero fill, accrue a separate series over the gaps and combine it.
- `avg[V: float | NaType](yf: DayCount) -> QueryFn[Period, V, Maybe[float]]`: Average cell values over a query the cells must cover, weighting each overlap by `yf`. Returns `Na` when any date in the query falls outside the cells — before the first, after the last, or in a gap — or when an overlapping cell is `Na`. Use like `query.avg(YF.cmonthly)` for period-keyed stocks.
- `avg_drop[V: float | NaType](yf: DayCount) -> QueryFn[Period, V, Maybe[float]]`: Average only the covered part of the query. Uncovered time is left out of the weights. A complete miss is `Na`. An `Na` cell still makes the result `Na`.
- `avg_fill[V: float | NaType](yf: DayCount, fill: float) -> QueryFn[Period, V, Maybe[float]]`: Hold uncovered time at the level `fill`, then average, so the result spans the whole query. A complete miss is `fill`. An `Na` cell still makes the result `Na`. Use `0` for unused capacity and `1` for an index base.

The query decides what time without cells means, so choose it from what a gap represents: missing data (`accrue`, `avg`: `Na`), nothing happened (`accrue_drop`: `0.0`), or a known level (`avg_fill`). A series should fill only when the fill is a fact about its data, such as a sparse flow being zero between payments. When the right treatment depends on the consumer, query strictly and let `Na` reach the consumer, which fills it (e.g. `ops.add(..., fill=0.0)`, `maybe.value_or`). A consumer can always replace `Na`, but it cannot recover a value a series already filled.

## Key selection

Line items are generally keyed by either `date` or `Period`.

- `Period`: Over-time values. Might either represent flows like income statement accruals or stocks that are applicable to a specific period like monthly sale prices.
- `date`: Point-in-time values. Might either represent flows like cash payments on a specific date or stocks like balance sheet items.

ALWAYS model debt, balances, capital accounts, and similar point-in-time values as a single date-keyed series. NEVER create separate series for beginning and ending period balances.

## Horizontal series composition

Horizontal composition extends or overrides a values for a series' domain. This applies to situations like projections from historicals, other disjoint segments, or overriding values for (part of) a series' domain.

See the [patterns.md](patterns.md) reference file for guidance on extending series domains with concat, append, extend type of functions.

## Outputs

Use the `stmt` and `formatter` modules for building and resolving structured views of line items. See the [output.md](output.md) reference file.

## Dependency tracking

`Context` objects record value dependencies for introspection and verification. See the [verification.md](verification.md) reference file for working with dependencies.