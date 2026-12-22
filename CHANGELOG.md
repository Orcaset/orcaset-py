# Changelog

All notable changes to this project will be documented in this file.

This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

While the version is `0.x`, the public API is considered experimental and may
change between minor releases.

## [Unreleased]

### Added

- `Context.set(rule, value)` and `Context.set_at(rule, key, value)` override
  `Val` and `KeyedVal` inputs per context without mutating rule definitions.
  Subsequent `get` / `get_at` calls incrementally verify dependencies, reuse
  unchanged subgraphs via early cutoff, and re-solve dirty cyclic components
  from their `Iterate` seeds.
- `Context.sweep(*, keep_revisions=1)` evicts cached cells unused for at least
  `keep_revisions` revisions (or all non-overridden cells when `0`), pruning
  unreferenced ephemeral rules while preserving input overrides.
- `resample(source, keys, query)` reifies a series at `keys` as a series with
  its own query: each cell holds `source`'s answer at one key. `keys` is an
  iterable of keys, such as `Period.seq(...)`, or another series' `walk()`.
  Use it to fix the grain at which an `ops` result aggregates.

### Changed

- **Breaking:** `Fn` no longer takes a `structural` argument. Whether a rule is
  internal chain machinery is fixed by its class.

## [0.15.0] - 2026-11-02

### Changed

- **Breaking:** rule names are optional and keyword-only. Every constructor and
  combinator that took a leading `name` now takes `name=` last, e.g.
  `ops.add(a, b, merge_keys=period_union, name="Profit")`,
  `Series.of(query, pairs, name="Revenue")`, `Val(0.05, name="Growth")`.
- Unnamed rules get a short derived name. `Fn.define`, `KeyedFn.define`, and
  `Series.define` use the decorated function's name, `Val` a short `repr` of
  its value, `ops` combinators their operation and inputs (`add(Revenue, COGS)`),
  and anything else `Kind#n`. Deriving a name never evaluates a rule.
- `Fn.define` and `KeyedFn.define` can be used bare (`@Fn.define`).
- `Stmt` raises `ValueError` for a line item or total without an explicit name.
- **Breaking:** `Series.cells` is no longer public. Read a series' values only
  through its query: `get_at` at any key, or the new `Series.walk()` along its
  keys. Pass `series.walk()` where `series.cells` was passed to `map_cells`,
  `scan_cells`, `Series.extend` or `concat_cells`.
- **Breaking:** `continue_series` passes its continuation the last node of
  `base.walk()` (the base's answer at its last key) instead of the last raw
  cell.
- `continue_series`'s continuation may return `None` to end the chain after
  the base. It now runs when the outer tail is requested rather than when the
  second component's value is read.

### Added

- `Series.walk()` returns the series' keys as a lazy chain whose values are the
  series' query answers at each key. Values are not forced by walking.
- `clip_periods` and `clip_dates` take `outside=`, the answer for a query
  entirely outside the window (default `Na`).
- Statement rows can carry their own format: a function from a float (`None`
  when missing) to display text. Wrap a line item in `stmt.Row(series,
  format=...)`, or pass `format=` to `Total`, `Group`, or `Stmt` to apply it to
  every row inside that doesn't set its own. `LineRow` and `TotalRow` carry the
  format that applies to them, and the formatters use it in place of
  `value_formatter`.
- `continue_series(base, *conts)` takes any number of continuations, each
  called with the last walk node of the components before it:
  `continue_series(actuals, renewal, reabsorption)`. Calls with one
  continuation are unchanged.
- `of_cells(pairs)` builds a standalone cell chain from `(key, value)` pairs,
  e.g. for `Series.flatten` components.
- `Rule.named` / `KeyedRule.named` report whether a name was given explicitly,
  and `default_name()` can be overridden by subclasses to derive a better one.

## [0.14.0] - 2026-10-14

### Added

- `clip_periods(name, series, start, end)` restricts a period-keyed series to
  `(start, end]`, with either bound optional. Queries are trimmed to the bounds
  and forwarded to the series; a query entirely outside is `Na`. Cells crossing
  a bound are trimmed and valued by the series, so a clip of stepped rent keeps
  each step.
- `clip_dates(name, series, start, end)` restricts a date-keyed series to
  `(start, end]`. Cells within the bounds pass through; queries inside are
  answered over those cells only, and queries outside are `Na`.
- `concat_cells(name, outer)` concatenates a chain of chains into one chain,
  for one query over the combined cells (for example, the rent of successive
  leases). Outer keys may be any key type and are discarded. Keys must stay
  strictly ascending; an overlap raises `ValueError` when reached, and gaps
  follow the series query.
- `Series.empty(name, query)` builds a series with no cells; its query answers
  every key. Give the types explicitly, e.g.
  `Series[Period, float, Maybe[float]].empty(name, query.accrue_drop(yf))`.
- `flat_map_cells(name, outer, fn)` maps each outer value to a chain and
  concatenates the results (`concat_cells` after a map).

## [0.13.0] - 2026-10-02

### Added

- `query.accrue_drop(yf)` accrues the part of the query the cells cover and
  ignores the rest. A complete miss is `0.0`. An `Na` cell still propagates.
- `query.avg_drop(yf)` averages over the part of the query the cells cover
  and ignores the rest. A complete miss is `Na`. An `Na` cell still
  propagates.
- `query.avg_fill(yf, fill)` treats time the cells don't cover as the level
  `fill`, so a day-count-weighted average still spans the full query period.
  A complete miss is `fill`. An `Na` cell still propagates.
- `Stmt.values(ctx, keys)` accepts any mix of `Period` and `date` keys and
  returns one value per key, in input order. At a date key, date-keyed series
  answer at the date and period-keyed series are not queried (`query` is
  `None` and `value` is `Na`).
- `StatementResult.keys` holds the requested keys in input order.
- `stmt.StmtValue` is now one cell class carrying `key` (the column), `series`,
  `query` (the key the series was queried at, or `None` when it was not
  queried), and `value` (the model value unchanged, `Na` on a miss).
  `ctx.dependencies(value.series, value.query)` traces a cell back through the
  model. Values are no longer converted to `float`, so unit wrappers and
  citation-bearing values survive into the statement result.
- `formatter.format_value(value, *, value_formatter, type_formatters)` prints a
  statement value: `None`/`Na` via `value_formatter(None)`, then a
  `type_formatters` entry for the value's type or nearest base class, then
  `value_formatter(float(value))` when the type defines `__float__`, then
  `str(value)`. The table formatters accept `type_formatters` and print cells
  this way. `formatter.TypeFormatters` is the mapping type.
- `stmt.StmtKey`, the `Period | date` key type.
- `Stmt.values` raises `TypeError` for an item that is not a `Series`,
  `Total`, or `Group`.

### Changed

- `Context.rule_dependencies` is removed. `Context.dependencies` takes either
  a keyed rule and its key, or an unkeyed rule alone.
- At period keys, `Stmt.values` returns one value per period, in the order
  given. Periods are not sorted, deduplicated, or checked for contiguity, so
  out-of-order, gapped, overlapping, and nested periods are all valid.
  Date-keyed series are queried at each period's end and stored in that
  period's column, instead of at the unique boundary dates, so periods that
  share an end both show the closing value. No value is taken at the first
  period's start.
- `StatementResult` is built from `rows` and `keys`. `periods` and `dates` are
  now read-only properties derived from `keys`, and `dates` is empty for
  period-only results.
- `fixed_width_table`, `csv_table`, and `markdown_table` print one value column
  per key in `result.keys`. A period column's headers are its start and end; a
  date column has a blank start and the date as its end. Each value is placed
  in the column matching its `key`. Period tables no longer get an automatic opening-date column.
  Pass the opening date as a leading key instead:
  `values(ctx, [start, *periods])`. Date-only results now render, with a blank
  start row.
- `query.accrue` and `query.avg` return `Na` when any date in the query falls
  outside the cells, including a gap between cells. A cell may still extend
  past the query.
- The `avg` variants weight segments by actual days when `yf` measures the
  whole query as zero (e.g. `YF.thirty360` over Jan 30 - Jan 31), and the
  `accrue` variants prorate zero-`yf` cells by actual days instead of raising
  `ZeroDivisionError`.

### Removed

- `stmt.PeriodValue` and `stmt.DateValue`. Rows hold `stmt.StmtValue` cells,
  each naming its key.
- `Stmt.values_for_periods` and `Stmt.values_for_dates`. Use `Stmt.values`,
  which takes periods, dates, or both. It does not deduplicate dates.
- `query.accrue_or`. Use `accrue_drop` to ignore uncovered time. For a
  non-zero fill, accrue a separate series over the gaps and combine it.

## [0.12.0] - 2026-09-14

### Added

- Optional `label` on `stmt.Group` / `stmt.GroupRow`. Formatters print the
  group label when it is set.
- `query.avg(yf)` for day-count-weighted averaging across overlapping
  period values.
- `Series.unfold`, `Series.define`, `unfold_cells`, and `scan_cells` accept a
  `Thunk` seed, resolved once by the chain's head rule. This allows a series'
  initial state and domain to depend lazily on other rules.
- `maybe.sub_some` and `maybe.div_some` for Na-propagating binary float
  subtraction and division.
- `maybe.neg_some` for Na-propagating unary float negation.
- `NaType`, the public type of the `Na` singleton, exported from `orcaset`
  alongside `Maybe`, `Na`, and `isna`.
- `Val(name, value)` and `KeyedVal(name, values)` rules holding plain values,
  with public inspectable `value` / `values` attributes.
- `Context.depends_on(source, target)` and
  `Context.path_to(source, target, *, structural=False)` for asking whether
  one cell transitively demanded another, and for the shortest demand path
  between them. Each endpoint is a `Rule` or a `(KeyedRule, key)` pair
  (`KeyedRuleRef`). A `(series, key)` target names the series' value at `key`
  however it was realized: the query cell, or the stored cell when `key` is
  one of the series' own keys. `path_to` returns `DepNode`s from source to
  target with the final node at the address `target` names, folds interior
  structural rules unless `structural=True`, and returns `None` when no path
  exists.

### Changed

- Rename `Cells` to `Chain` and `Cons.cell` to `Cons.value`.

- `accrue` now accepts series whose cell values are typed as either `float` or
  `Maybe[float]`.
- Renamed `ops.map_values` to `ops.map` and `ops.combine` to `ops.mapn`.
- Moved `ops.filled` to `query.filled`.
- `ops.mapn`, `ops.map2`, and `ops.map` now accept effectful callbacks
  that demand other rules with `get` / `get_at`. Returned generators are
  interpreted as computations.
- `ops.scale` now accepts a `Rule[float]` (including `Val[float]`) as its
  factor, resolved lazily in the run's context. Changes to the factor are
  visible in a new `Context` without rebuilding the derived series.
- Renamed `Cell` to `Fn` and `KeyedCell` to `KeyedFn`. The wrapped function
  is now private (`_fn`); use `Val` / `KeyedVal` for replaceable inputs.
- Renamed `add_some` to `sum_some` and `multiply_some` to `mul_some`. Both
  now take variadic arguments instead of a tuple.
- Renamed `_NaType` to `NaType` so type-checker output names the miss type
  publicly.
- Maybe helpers other than `Maybe`, `Na`, `NaType`, and `isna` are no longer
  re-exported from `orcaset`. Import the `maybe` module instead
  (`from orcaset import maybe`).
- `Group` now takes child items as variadic arguments (`Group(*items)`),
  matching `Stmt`.
- `ops.mapn` now accepts arbitrary source query-answer and mapped result
  types, independently of the source cell types.
- `ops.map2` now accepts arbitrary source query-answer and mapped result types,
  independently of the source cell types.
- `Series.of` now requires a `Sequence` of pairs and uses it directly without
  copying. It also accepts a `Rule` that resolves to a sequence, allowing the
  pairs to change between contexts without rebuilding the series. Callers must
  explicitly convert generators and other iterables to lists or tuples.
- Query helpers are now exported from `orcaset.query` rather than re-exported
  individually from the package root. The package root exports the `query`
  module alongside `maybe` and `ops`.
- Statement types (`Stmt`, `Group`, `Total`, `StatementResult`, and the
  row/value types) are no longer re-exported from `orcaset`. Import the `stmt`
  module instead (`from orcaset import stmt`). The package root exports the
  `stmt` module alongside `maybe`, `ops`, `query`, and `formatter`.
- Table helpers (`fixed_width_table`, `markdown_table`, `csv_table`,
  `ValueFormatter`, `DateFormatter`) are no longer re-exported from `orcaset`.
  The `formatters` module is renamed `formatter`; import it from the package
  root (`from orcaset import formatter`).
- `exact` and `last` now stop without demanding the next series tail after an
  incomparable key. `accrue` does the same once the current cell reaches or
  extends past the query end.

## [0.11.1] - 2026-09-09

### Fixed

- `covered` now returns as soon as a tiling cell ends on the query, so a finite
  query over a longer or infinite chain no longer walks remaining cells.

## [0.11.0] - 2026-09-08

### Added

- `Series.flatten(name, components, *, query, split_keys)`: lazily compose an
  integer-keyed chain of component series, each retaining its own query rules.
  The current component is walked before the next is requested, so infinite
  components need no eagerly discovered bounds. Crossing queries are split
  into lazy component answers and folded by the explicit outer query. Raw
  component cell types may differ; flattened cells hold query answers.
  Continuation keys are clipped at each seam, including straddling periods,
  and clipped values delegate to the original source. Derived and nested
  components are supported. Empty or wholly clipped components are skipped;
  the first and last nonempty components answer outside the flattened spine.
- `continue_series(name, base, cont)`: build a lazy two-component chain for
  `flatten`. The continuation receives the last raw base node (or `None`),
  and is constructed once per context only when demanded after exhaustion.
- `KeySplit[K]`, `period_split`, and `date_split` for partitioning queries
  and clipping continuation keys at component seams.

### Removed

- `Series.append`. Use `Series.extend` with a continuation that ignores the
  last node and returns the next chain: `cont=lambda _: then.cells`.

## [0.10.0] - 2026-09-03

The series core has been rebuilt on a lazy cons-chain representation. The
specialized period/date series classes have been removed; statement views
and formatters have been rebuilt on generic `Series`.

### Changed

- Renamed the `accrual(yf)` and `accrual_or(yf, fill)` query builders to
  `accrue(yf)` and `accrue_or(yf, fill)`.
- Renamed the effectful generator type from `Step[V]` to `Effect[V]`, and the
  unfold callback type from `UnfoldFn` to `UnfoldStep`.

### Added

- `Cons(key, cell, tail)` and `Cells[K, V]` (a `Rule` resolving the first
  `Cons` or `None`). Each `tail` is an ordinary memoized rule that may demand
  other rules, so value-dependent domains are legal anywhere in a walk and
  exhaustion is an explicit `None`.
- `unfold_cells(name, seed=, step=)` builds a chain from a state-stepping
  function (`UnfoldStep`), replacing loop-variable capture with parameter
  passing. Keys must be strictly ascending; violations raise `ValueError`.
- `map_cells(name, source, fn)` transforms cells one-for-one without forcing
  their values; `scan_cells(name, source, seed=, fn=)` additionally carries
  structural accumulator state.
- `Thunk(fn)` nominally marks a deferred cell value in an unfold result. Any
  other value, including callables, is stored as-is; a live generator raises
  `TypeError`.
- `Series.unfold`, `Series.extend`, `Series.append`, `Series.of` (literal
  pairs), and the `@Series.define(name, query, seed=)` decorator for
  self-referential bodies.
- `extend_cells(name, base, cont)` continues a chain lazily at its frontier.
  `cont` (a `Continuation[K, V]`) receives the last base `Cons` (`None` when
  empty), so a continuation can seed from the last key or read the last cell
  directly. It is invoked only when a walk exhausts the base; no base tail is
  forced ahead of the walk, so a base tail may depend on the extended series
  at the key it just emitted. Keys must stay strictly ascending across the
  seam; an overlapping continuation raises `ValueError` without forcing any
  cell.
- `merge_cells(name, chains, merge, cell)` and `KeyMerge[K]`: merge ascending
  chains into one chain whose keys re-tile their union, with one pending head
  of lookahead per operand and source cells never forced. `merge` must satisfy
  the refold law (`merge(piece, head) == (piece, None, rest)`); violations
  raise `ValueError`.
- `ops` module with `combine(name, sources, fn=, merge_keys=)` and the
  arithmetic ops `add`/`mul` (n-ary) and `sub`/`div` (binary). Every query,
  on or off the merged spine, delegates to each source at the same key and
  passes the `Maybe[float]` answers to `fn`; the result's chain is the merged
  union so it is a valid `extend` continuation. `filled(fn, fill)` lifts a
  float fold to `Maybe` answers; `fill=` on each op substitutes that value for
  `Na` before the arithmetic (default propagates `Na`). `div` by zero raises.
- `ops.map_values(name, source, fn=)` maps `fn` over a series' answers,
  keeping the source's spine; every query delegates to the source at the same
  key so cells and off-spine queries honor the source's own query semantics.
  `ops.neg(name, source)` is the `Na`-propagating negation built on it.
- `ops.map2(name, left, right, fn=, merge_keys=)` maps a typed binary
  function over two generic series without restricting values to floats.
- `ops.scale(name, source, factor)` provides `Na`-propagating scalar
  multiplication over a source's own domain.
- `keys_until(cells, stop)` collects keys through `stop` without forcing
  cells or a past frontier.
- `exact_or(default)`, `last_or(default)`, and `accrue_or(yf, fill)`, build
  query policies with an explicit value for misses.
- `Context.dependencies(..., structural=False)` and `rule_dependencies` fold
  internal cell-chain traversal by default; `structural=True` retains the full
  scheduler-level tree.
- `Stmt`, `Group`, `Total`, `StatementResult`, and the statement row/value
  types, rebuilt on generic `Series`. Period-keyed series answer at each
  requested period; date-keyed series answer at period boundaries or the
  requested dates.
- `fixed_width_table`, `markdown_table`, `csv_table`, `ValueFormatter`, and
  `DateFormatter` for rendering statement results.

### Changed

- `Series[K, V, W]` replaces `Series[Q, K, V, W]`: the query type is the key
  type. Every shipped query, combinator, and example already bound `Q = K`,
  and `combine`/`extend` require it (they query sources at domain keys), so
  the separate parameter only restated the invariant. `QueryFn[K, V, W]`
  likewise drops `Q`.
- `QueryFn` now receives `Cells[K, V]` (the chain rule) rather than an
  iterable of `(key, rule)` pairs, and walks it with `get(...)`.
- `exact` and `last` are effectful folds over the chain; behavior is
  unchanged (`Na` on a miss; `last` never forces a cell strictly before a
  later candidate).
- `accrue(yf)` and `covered` are effectful folds over `Cells[Period,
  Maybe[float]]` and now propagate `Na` from any contributing cell (an exact
  hit still passes the cell through unchanged). Series with plain `float`
  cells continue to type-check.
- `period_union` and `date_union` are now binary `KeyMerge` functions
  `(left, right) -> (piece, rest_left, rest_right)` for use with
  `merge_cells`/`ops`, rather than eager iterators over whole domains.

### Removed

- `BaseSeries`, `MapSeries`, `Map2Series`, `MapNSeries`, `MapItemsSeries`,
  `CellStream`, `CellFactory`, `CellsFn`, and `Replayable`. Derived series are
  built with `ops.combine` or by wrapping an exposed chain
  (`Series(name, other.cells, query)`).
- `PeriodSeries`, `PeriodSeriesBase`, `PeriodMapSeries`, `PeriodMap2Series`,
  `PeriodExtendSeries`, `DateSeries`, `DateSeriesBase`, `DateMapSeries`,
  `DateMap2Series`, `DateExtendSeries`, and the `scan`/`paired` transforms.

## [0.9.0] - 2026-08-31

### Added

- `scan` and `paired`, inverse period <-> date transforms. `scan(name, flows,
  opening, combine, query)` accumulates a period-keyed series into a
  date-keyed series: `opening` at the first period's start, then
  `combine(prior, flow)` at each period end, where `prior` is the series' own
  answer at the period start (lazy, memoized, cycle-friendly — a flow may read
  the scanned series at its own period start). `paired(name, balances, fn,
  query)` pairs consecutive dates of a date-keyed series into
  `Period(prev, curr)` cells valued `fn(begin, end)` (e.g.
  `map2_some(operator.sub)` for balance deltas). `combine`/`fn` receive
  resolved answers including miss sentinels, matching `map`/`map2`.
- `Cell(name, fn)` and `KeyedCell(name, fn)` wrap a public `fn` for one-off
  unkeyed and keyed bodies. `@Cell.define` / `@KeyedCell.define` bind the
  function as the cell so the body can close over that name. Subclass `Rule` /
  `KeyedRule` to override `compute` with extra state. Series cells are stored
  as `Cell` instances. The paper LBO example uses `Cell` for growth and exit
  multiple (replace `fn` between scenarios).
- `multiply_some(...)` for Na-propagating float products over a tuple of
  `Maybe[float]` values.
- `some(value)` widens `V` to `Maybe[V]` for type inference (runtime identity).
- `value_or(value, default)` unwraps a `Maybe`: the value if present, otherwise
  `default`.

### Changed

- Renamed `combine_values` to `combine_some` and `add_values` to `add_some` to
  match `map_some` / `map2_some`.

## [0.8.1] - 2026-08-18

### Changed

- Demand-cycle iteration no longer requires a seed on the runtime back-edge.
  A `seed`/`distance` spec on any executed demand in the cycle is enough from
  any query entrypoint, including through composed series (`+`, `map2`).
  Extra specs in the same cycle are additional residuals, not nested solvers:
  iteration continues until every seeded cell *observed this iteration* is
  within its own tolerance. Seeded demands that stop executing (a dropped
  sweep/trigger branch) are skipped, not treated as failure. Dependents are
  recomputed from the committed cut so cached values stay consistent. See
  `examples/iterative-solver/main.py`.

## [0.8.0] - 2026-08-13

### Added

- Added `last`, an as-of query that returns the latest cell at or before the
  query key (or `Na` if none), for balance-sheet-style point-in-time lookups.
- Added `covered`, a period query that sums cells that exactly tile the query
  period and returns `Na` on any gap or partial overlap.
- Added `PeriodExtendSeries` and `DateExtendSeries` for sequential
  composition: answer from a finite base until its domain is exhausted, then
  from a continuation built from the last base key. Period queries that cross
  the seam are split and folded with a required `combine`; date queries are
  dispatched to one side — the continuation owns dates at or after its first
  key, so an as-of (`last`) base query carries forward across any gap before
  the continuation's first cell. See `examples/extend-series/main.py`.
- Added `PeriodSeriesBase` and `DateSeriesBase` as the shared period/date
  series surface (`map`, `map2`, Na-aware arithmetic). Cell-backed
  `PeriodSeries` / `DateSeries` and derived combinators both inherit from
  these bases so operator chaining stays closed over the surface type.
- Added an iterative solver for demand cycles: `get` / `get_at` accept typed
  `seed` and `distance` used only when the demanded cell is already being
  computed. A cycle may mark every cyclic getter; only the back-edge is used
  as the cut, so the same cycle is solvable from either entry. `Context`
  iterates until successive guesses are close (`tol=1e-9`, `max_iter=1000`
  unless overridden), or raises `ConvergenceError`
  with the cut cell's seed and every iterate (and residuals) so oscillation
  or blow-up is visible. `abs_distance` and `maybe_abs_distance` cover `float` and `Maybe[float]`;
  other value types supply their own metric. See `examples/iterative-solver/main.py`.

### Changed

- Period/date map and operator combinators no longer subclass the cell-backed
  grid types; `isinstance` checks in arithmetic use the new base classes.
- Made every specialized period/date series class public. The concrete
  `PeriodMapSeries`, `PeriodMap2Series`, `DateMapSeries`, and `DateMap2Series`
  classes are now exported alongside their base, cell-backed, and extension
  counterparts.
- Moved `PeriodSeries` / `PeriodSeriesBase` into `orcaset.period_series` and
  `DateSeries` / `DateSeriesBase` into `orcaset.date_series`. Public imports
  for the existing classes from `orcaset` are unchanged.

## [0.7.1] - 2026-08-03

### Fixed

- Pin `astral-sh/setup-uv` to `v9.0.0` in the publish workflow so the
  tag-triggered PyPI job can resolve the action.

## [0.7.0] - 2026-08-03

### Added

- Publish tagged releases (`v*`) to PyPI via GitHub Actions using Trusted
  Publishing (OIDC).

### Changed

- Ship the `LICENSE` file in sdists and wheels via `license-files`.
- Install docs now point at the PyPI package (`uv add orcaset` /
  `pip install orcaset`) instead of a git URL.

## [0.6.0] - 2026-08-03

### Added

- Added `PeriodSeries` and `DateSeries` for the common `Q = K = Period` /
  `date` cases, with Na-propagating arithmetic (`+`, `-`, `*`, `/`, unary
  `+/-`), derived operator names, and `.named(...)` for display labels.
  Domain merges use `period_union` / `date_union` respectively.
- Added `date_union(...)` for lazily merging ascending date domains into a
  unique sorted spine, for composing date-keyed series.
- Added `exact_or(default)` and `accrual_or(yf, default)` as non-`Maybe`
  sisters of `exact` / `accrual` that substitute a default on miss.

## [0.5.0] - 2026-08-01

### Added

- Added the `Series.define(...)` decorator constructor for defining a `Series`
  directly from its value function.
- Added `MapNSeries` for answer-level composition of a nonempty tuple of
  homogeneous series, with a caller-supplied lazy domain merger.
- Added `period_union(...)` for lazily merging period domains and
  `combine_values(...)` and `add_values(...)` for Na-propagating value
  combination.
- Restored statement views for composing period- and date-keyed series and
  fixed-width, CSV, and Markdown table formatters for statement results.

### Changed

- Renamed `Series` to `BaseSeries` and `GridSeries` to `Series`.
- Changed demand resolution to use an explicit stack so deeply dependent rule
  chains do not exhaust Python's call stack.
- Renamed the recursive income example to `income.py`, added its quarterly
  statement output, and added a projection example with quarterly output.

## [0.4.0] - 2026-06-18

### Added

- Added `span.clip(...)` for defining span series clipped to an optional fixed
  start and end date.
- Added `span.map(...)` for defining span series by mapping each base span's
  period and value formula into a new formula.
- Added timeline-backed point helpers, including `point.from_list(...)`,
  `point.constant(...)`, `point.derived(...)`, `point.extend(...)`, point
  interpolation helpers, and `align_points(...)`.
- Added fluent `SpanSeriesDef` helpers for span transformations, including
  `.then(...)` for appending a continuation series clipped to the base series
  end date.
- Added lazy series refs for point and span convenience constructors, allowing
  constructors to accept zero-argument functions that return dependent series
  definitions.

### Changed

- Changed `span.extend(...)` continuation callables to receive the concrete
  base series end date instead of an optional date.
- Changed `PointSeriesDef` to use source point timelines plus an
  `interpolate(ctx, dt)` function for non-source query dates.
- Improved `Period` typing so `start` and `end` are typed attributes while
  preserving tuple unpacking.
- Improved `YF` singleton deepcopy typing to return `Self`.
- Changed Gauss-Seidel cell solving to prime newly resolving cells with `1.0`
  instead of `0.0` to avoid initial division by zero errors.

## [0.3.0] - 2026-06-01

### Added

- Added `Formula.sequence(...)` for collecting dynamic formula iterables into
  one formula.
- Added keyed span and point series collections for query-dependent dynamic rows,
  including statement expansion for period and date queries.

### Changed

- Replaced class-based `SpanSeries` and `PointSeries` APIs with immutable
  `SpanSeriesDef` and `PointSeriesDef` named tuple definitions. Series are now
  queried directly with explicit contexts, e.g. `revenue.value(ctx, period)` and
  `cash.query(ctx, dt)`.
- Renamed public series helper metadata from `name=` to `label=`.
- Updated examples and documentation to use def-object series.

### Removed

- Removed context-managed series instantiation via `Context.get(...)`.
- Removed `SpanSeriesFamily` and `PointSeriesFamily`; dynamic lines are now
  represented by creating ordinary series definition objects.

## [0.2.0] - 2026-05-21

### Added

- **Statement views** (`Stmt`, `Group`, `Total`, `LineRow`, `TotalRow`,
  `GroupRow`, `FamilyRow`, `FamilyLineRow`, `StatementResult`, `PeriodValue`,
  `DateValue`) for composing line items into structured, queryable financial
  statements. Statements support both period and date queries and resolve all
  referenced cells in a single call.
- **Series families** (`SpanSeriesFamily`, `PointSeriesFamily`,
  `SpanFamilyResult`, `PointFamilyResult`) for date-based dynamic series
  generation. Families create one ordinary series per key with caching owned
  by the `Context`, so families compose cleanly without leaking global state.
  Statements expand families by aligning keys across periods and reducing
  with the same aggregator used for regular span rows.
- **Output formatters** (`fixed_width_table`, `csv_table`, `markdown_table`,
  `DateFormatter`, `ValueFormatter`) for rendering `StatementResult` values.
  Formatters are period-aware and handle point boundary columns, totals,
  groups, and family rows.
- **Required `agg` on span series.** `SpanSeries` and span helpers now require
  an explicit aggregator (`sum_spans`, `avg_spans`, or a custom `SpanAgg`),
  threaded through scalar operators and span family value reduction. The
  `SpanAggregator` type alias and `SpanAgg` protocol are now public.
- **Series provenance and labels.** `Series` now supports an optional `label`
  attribute with `display_name` / `key_label` helpers so statements can render
  human-readable row names (with class-name fallback). Cells carry direct
  provenance back to the generating series; span/point queries, family
  binding, splitting, clipping, and cache materialization all preserve the
  most specific source. Dependency graph DOT output includes source labels
  when available.

### Changed

- **Module reorganization.** Span- and point-related series definitions moved
  from `series.py` into `span.py` and `point.py` respectively. `series.py`
  now contains only the shared `Series` base class. This removes a circular
  import between `series`, `span`, and `point` and eliminates the local
  imports previously needed to break the cycle.
- **Span aggregator functions are now descriptors,** which silences a type
  checker false positive when assigning `agg = sum_spans(0.0)` at class
  scope. No runtime behavior change.
- **README and quickstart example** rewritten to reflect the new statement
  view, formatter, and aggregator APIs, with a runnable end-to-end snippet.

### Fixed

- **Span cache convergence.** Clipped and gap-fill query spans are now stored
  in a separate `derived_spans` cache, while materialized source spans
  remain in `source_spans`. Derived spans are reused for exact lookups and
  excluded from source scans, fixing non-convergence caused by recreating
  clipped span cells during cell solving. Includes regression coverage.

[Unreleased]: https://github.com/orcaset/orcaset-py/compare/v0.15.0...HEAD
[0.15.0]: https://github.com/orcaset/orcaset-py/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/orcaset/orcaset-py/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/orcaset/orcaset-py/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/orcaset/orcaset-py/compare/v0.11.1...v0.12.0
[0.11.1]: https://github.com/orcaset/orcaset-py/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/orcaset/orcaset-py/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/orcaset/orcaset-py/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/orcaset/orcaset-py/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/orcaset/orcaset-py/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/orcaset/orcaset-py/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/orcaset/orcaset-py/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/orcaset/orcaset-py/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/orcaset/orcaset-py/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/orcaset/orcaset-py/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/orcaset/orcaset-py/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/orcaset/orcaset-py/compare/v0.2.0...v0.3.0
