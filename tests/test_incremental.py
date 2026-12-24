from __future__ import annotations

import gc
import math
import weakref
from datetime import date
from typing import Any

import pytest
from dateutil.relativedelta import relativedelta

from orcaset import (
    YF,
    Cons,
    Context,
    ConvergenceError,
    CycleError,
    Effect,
    Fn,
    KeyedFn,
    KeyedVal,
    Maybe,
    Na,
    Period,
    Series,
    Thunk,
    Val,
    abs_distance,
    continue_series,
    get,
    get_at,
    isna,
    maybe,
    maybe_abs_distance,
    ops,
    period_split,
)
from orcaset.query import accrue, accrue_drop, covered, exact, last

MONTH = relativedelta(months=1)
JAN = Period(date(2026, 1, 1), date(2026, 2, 1))
FEB = JAN.shift(MONTH)
MAR = FEB.shift(MONTH)
Q1 = Period(date(2026, 1, 1), date(2026, 4, 1))


def test_set_recomputes_dependents_and_skips_unrelated() -> None:
    x = Val(10.0, name="x")
    y = Val(5.0, name="y")
    x_calls = 0
    y_calls = 0

    @Fn.define(name="double_x")
    def double_x() -> Effect[float]:
        nonlocal x_calls
        x_calls += 1
        return 2.0 * (yield from get(x))

    @Fn.define(name="double_y")
    def double_y() -> Effect[float]:
        nonlocal y_calls
        y_calls += 1
        return 2.0 * (yield from get(y))

    ctx = Context()
    assert ctx.get(double_x) == 20.0
    assert ctx.get(double_y) == 10.0
    assert (x_calls, y_calls) == (1, 1)

    ctx.set(x, 15.0)
    assert ctx.get(double_x) == 30.0
    assert ctx.get(double_y) == 10.0
    assert (x_calls, y_calls) == (2, 1)

    assert ctx.get(double_x) == 30.0
    assert ctx.get(double_y) == 10.0
    assert (x_calls, y_calls) == (2, 1)


def test_set_at_recomputes_only_affected_keys_and_supports_new_keys() -> None:
    rates = KeyedVal({"a": 0.1, "b": 0.2}, name="rates")
    calls: dict[str, int] = {"a": 0, "b": 0, "c": 0}

    @KeyedFn.define(name="scaled")
    def scaled(k: str) -> Effect[float]:
        calls[k] += 1
        return 100.0 * (yield from get_at(rates, k))

    ctx = Context()
    assert ctx.get_at(scaled, "a") == pytest.approx(10.0)
    assert ctx.get_at(scaled, "b") == pytest.approx(20.0)
    assert calls == {"a": 1, "b": 1, "c": 0}

    with pytest.raises(KeyError):
        ctx.get_at(scaled, "c")
    assert calls["c"] == 1

    ctx.set_at(rates, "c", 0.3)
    assert ctx.get_at(scaled, "c") == pytest.approx(30.0)
    assert ctx.get_at(scaled, "a") == pytest.approx(10.0)
    assert ctx.get_at(scaled, "b") == pytest.approx(20.0)
    assert calls == {"a": 1, "b": 1, "c": 2}

    ctx.set_at(rates, "a", 0.5)
    assert ctx.get_at(scaled, "a") == pytest.approx(50.0)
    assert ctx.get_at(scaled, "b") == pytest.approx(20.0)
    assert ctx.get_at(scaled, "c") == pytest.approx(30.0)
    assert calls == {"a": 2, "b": 1, "c": 2}


def test_noop_set_and_set_at_do_not_invalidate() -> None:
    x = Val(10.0, name="x")
    kv = KeyedVal({"a": 1.0, "none": None}, name="kv")
    calls = 0

    @Fn.define(name="out")
    def out() -> Effect[tuple[float, float | None, float | None]]:
        nonlocal calls
        calls += 1
        return (
            (yield from get(x)),
            (yield from get_at(kv, "a")),
            (yield from get_at(kv, "none")),
        )

    ctx = Context()
    ctx.set(x, 10.0)
    ctx.set_at(kv, "a", 1.0)
    ctx.set_at(kv, "none", None)

    assert ctx.get(out) == (10.0, 1.0, None)
    assert calls == 1

    ctx.set(x, 10.0)
    ctx.set_at(kv, "a", 1.0)
    ctx.set_at(kv, "none", None)
    assert ctx.get(out) == (10.0, 1.0, None)
    assert calls == 1

    ctx.set_at(kv, "extra", 4.0)
    assert ctx.get_at(kv, "extra") == 4.0
    ctx.set_at(kv, "extra", 4.0)
    assert ctx.get(out) == (10.0, 1.0, None)
    assert calls == 1


def test_context_isolation_for_set_and_set_at() -> None:
    x = Val(1.0, name="x")
    kv = KeyedVal({"k": 10.0}, name="kv")

    @Fn.define(name="total")
    def total() -> Effect[float]:
        return (yield from get(x)) + (yield from get_at(kv, "k"))

    ctx1 = Context()
    ctx2 = Context()

    assert ctx1.get(total) == 11.0
    assert ctx2.get(total) == 11.0

    ctx1.set(x, 5.0)
    ctx1.set_at(kv, "k", 20.0)
    ctx1.set_at(kv, "new", 7.0)

    assert ctx1.get(total) == 25.0
    assert ctx1.get_at(kv, "new") == 7.0
    assert ctx2.get(total) == 11.0
    assert x.value == 1.0
    assert kv.values == {"k": 10.0}
    with pytest.raises(KeyError):
        ctx2.get_at(kv, "new")

    fresh = Context()
    assert fresh.get(total) == 11.0


def test_coalesced_updates_before_get() -> None:
    x = Val(1, name="x")
    calls = 0

    @Fn.define(name="y")
    def y() -> Effect[int]:
        nonlocal calls
        calls += 1
        return (yield from get(x)) * 10

    ctx = Context()
    assert ctx.get(y) == 10
    assert calls == 1

    ctx.set(x, 2)
    ctx.set(x, 3)
    ctx.set(x, 4)
    assert ctx.get(y) == 40
    assert calls == 2


def test_early_cutoff_clamp_skips_downstream() -> None:
    x = Val(-1.0, name="x")
    clamp_calls = 0
    downstream_calls = 0

    @Fn.define(name="clamped")
    def clamped() -> Effect[float]:
        nonlocal clamp_calls
        clamp_calls += 1
        return max(0.0, (yield from get(x)))

    @Fn.define(name="downstream")
    def downstream() -> Effect[float]:
        nonlocal downstream_calls
        downstream_calls += 1
        return (yield from get(clamped)) + 100.0

    ctx = Context()
    assert ctx.get(downstream) == 100.0
    assert (clamp_calls, downstream_calls) == (1, 1)

    ctx.set(x, -5.0)
    assert ctx.get(downstream) == 100.0
    assert (clamp_calls, downstream_calls) == (2, 1)

    ctx.set(x, 3.0)
    assert ctx.get(downstream) == 103.0
    assert (clamp_calls, downstream_calls) == (3, 2)


def test_early_cutoff_series_of_val_pairs() -> None:
    pairs = Val([(JAN, 100.0), (FEB, 200.0)], name="pairs")
    rev = Series.of(exact, pairs, name="Revenue")
    jan_calls = 0
    feb_calls = 0

    @Fn.define(name="jan_tax")
    def jan_tax() -> Effect[Maybe[float]]:
        nonlocal jan_calls
        jan_calls += 1
        return maybe.mul_some((yield from get_at(rev, JAN)), 0.25)

    @Fn.define(name="feb_tax")
    def feb_tax() -> Effect[Maybe[float]]:
        nonlocal feb_calls
        feb_calls += 1
        return maybe.mul_some((yield from get_at(rev, FEB)), 0.25)

    ctx = Context()
    assert ctx.get(jan_tax) == 25.0
    assert ctx.get(feb_tax) == 50.0
    assert (jan_calls, feb_calls) == (1, 1)

    ctx.set(pairs, [(JAN, 100.0), (FEB, 400.0)])
    assert ctx.get(jan_tax) == 25.0
    assert ctx.get(feb_tax) == 100.0
    assert (jan_calls, feb_calls) == (1, 2)


def test_early_cutoff_type_changes_do_not_cutoff() -> None:
    x: Val[int | float | bool] = Val(1, name="x")
    observed_types: list[type[object]] = []

    @Fn.define(name="passthrough")
    def passthrough() -> Effect[int | float | bool]:
        return (yield from get(x))

    @Fn.define(name="observer")
    def observer() -> Effect[type[object]]:
        val = yield from get(passthrough)
        observed_types.append(type(val))
        return type(val)

    ctx = Context()
    assert ctx.get(observer) is int
    assert observed_types == [int]

    ctx.set(x, 1.0)
    assert ctx.get(observer) is float
    assert observed_types == [int, float]

    ctx.set(x, True)
    assert ctx.get(observer) is bool
    assert observed_types == [int, float, bool]


def test_early_cutoff_na_cuts_off_and_nan_does_not() -> None:
    x = Val(1, name="x")
    na_downstream_calls = 0
    nan_downstream_calls = 0

    @Fn.define(name="always_na")
    def always_na() -> Effect[Maybe[float]]:
        _ = yield from get(x)
        return Na

    @Fn.define(name="na_downstream")
    def na_downstream() -> Effect[bool]:
        nonlocal na_downstream_calls
        na_downstream_calls += 1
        return isna((yield from get(always_na)))

    @Fn.define(name="fresh_nan")
    def fresh_nan() -> Effect[float]:
        _ = yield from get(x)
        return float("nan")

    @Fn.define(name="nan_downstream")
    def nan_downstream() -> Effect[bool]:
        nonlocal nan_downstream_calls
        nan_downstream_calls += 1
        return math.isnan((yield from get(fresh_nan)))

    ctx = Context()
    assert ctx.get(na_downstream) is True
    assert ctx.get(nan_downstream) is True
    assert (na_downstream_calls, nan_downstream_calls) == (1, 1)

    ctx.set(x, 2)
    assert ctx.get(na_downstream) is True
    assert ctx.get(nan_downstream) is True
    assert na_downstream_calls == 1
    assert nan_downstream_calls == 2


def test_early_cutoff_uncomparable_eq_objects() -> None:
    class _AmbiguousBool:
        def __bool__(self) -> bool:
            raise ValueError("truth value of an array is ambiguous")

    class _ArrayLike:
        def __init__(self, data: int) -> None:
            self.data = data

        def __eq__(self, other: object) -> Any:
            return _AmbiguousBool()

    class _RaisesTypeError:
        def __init__(self, data: int) -> None:
            self.data = data

        def __eq__(self, other: object) -> bool:
            raise TypeError("not comparable")

    x = Val(1, name="x")
    arr_calls = 0
    err_calls = 0

    @Fn.define(name="make_arr")
    def make_arr() -> Effect[_ArrayLike]:
        return _ArrayLike((yield from get(x)))

    @Fn.define(name="arr_obs")
    def arr_obs() -> Effect[int]:
        nonlocal arr_calls
        arr_calls += 1
        return (yield from get(make_arr)).data

    @Fn.define(name="make_err")
    def make_err() -> Effect[_RaisesTypeError]:
        return _RaisesTypeError((yield from get(x)))

    @Fn.define(name="err_obs")
    def err_obs() -> Effect[int]:
        nonlocal err_calls
        err_calls += 1
        return (yield from get(make_err)).data

    ctx = Context()
    assert ctx.get(arr_obs) == 1
    assert ctx.get(err_obs) == 1
    assert (arr_calls, err_calls) == (1, 1)

    ctx.set(x, 2)
    assert ctx.get(arr_obs) == 2
    assert ctx.get(err_obs) == 2
    assert (arr_calls, err_calls) == (2, 2)

    shared = _ArrayLike(42)
    arr_val = Val(shared, name="arr_val")
    same_calls = 0

    @Fn.define(name="same_obs")
    def same_obs() -> Effect[int]:
        nonlocal same_calls
        same_calls += 1
        return (yield from get(arr_val)).data

    assert ctx.get(same_obs) == 42
    ctx.set(arr_val, shared)
    assert ctx.get(same_obs) == 42
    assert same_calls == 1


def test_raising_eq_counts_as_changed() -> None:
    class _CurrencyMismatch(Exception):
        pass

    class _Money:
        def __init__(self, amount: float, currency: str) -> None:
            self.amount = amount
            self.currency = currency

        def __eq__(self, other: object) -> bool:
            assert isinstance(other, _Money)
            if self.currency != other.currency:
                raise _CurrencyMismatch
            return self.amount == other.amount

    price = Val(_Money(1.0, "USD"), name="price")

    @Fn.define(name="doubled")
    def doubled() -> Effect[_Money]:
        value = yield from get(price)
        return _Money(2.0 * value.amount, value.currency)

    @Fn.define(name="label")
    def label() -> Effect[str]:
        value = yield from get(doubled)
        return f"{value.amount} {value.currency}"

    ctx = Context()
    assert ctx.get(label) == "2.0 USD"

    ctx.set(price, _Money(1.0, "EUR"))
    assert ctx.get(price).currency == "EUR"
    assert ctx.get(label) == "2.0 EUR"


def test_ordered_deps_skip_dead_branch_that_would_raise() -> None:
    use_div = Val(True, name="use_div")
    denom = Val(2.0, name="denom")
    div_calls = 0

    @Fn.define(name="ratio")
    def ratio() -> Effect[float]:
        nonlocal div_calls
        div_calls += 1
        return 10.0 / (yield from get(denom))

    @Fn.define(name="safe")
    def safe() -> Effect[float]:
        flag = yield from get(use_div)
        if flag:
            val = yield from get(ratio)
            assert (yield from get(use_div)) is True
            return val
        return 0.0

    ctx = Context()
    assert ctx.get(safe) == 5.0
    assert div_calls == 1

    ctx.set(use_div, False)
    ctx.set(denom, 0.0)
    assert ctx.get(safe) == 0.0
    assert div_calls == 1

    ctx.set(denom, 5.0)
    assert ctx.get(safe) == 0.0
    assert div_calls == 1


def test_deep_chain_verification_and_recomputation_no_recursion_error() -> None:
    depth = 1500
    leaf = Val(1, name="leaf")
    unrelated = Val(0, name="unrelated")
    calls = [0] * depth

    def make_node(idx: int, prev: Fn[int] | Val[int]) -> Fn[int]:
        def compute() -> Effect[int]:
            calls[idx] += 1
            val = yield from get(prev)
            if idx == 500:
                return min(val, 1000)
            return val + 1

        return Fn(compute, name=f"n{idx}")

    cur: Fn[int] | Val[int] = leaf
    nodes: list[Fn[int]] = []
    for i in range(depth):
        node = make_node(i, cur)
        nodes.append(node)
        cur = node

    top = nodes[-1]
    ctx = Context()
    assert ctx.get(top) == 1500
    assert all(c == 1 for c in calls)

    ctx.set(unrelated, 99)
    assert ctx.get(top) == 1500
    assert all(c == 1 for c in calls)

    ctx.set(leaf, 600)
    assert ctx.get(top) == 1999
    assert all(c == 2 for c in calls)

    ctx.set(leaf, 900)
    assert ctx.get(top) == 1999
    assert all(c == 3 for c in calls[:501])
    assert all(c == 2 for c in calls[501:])


def test_sweep_keep_revisions_and_overrides_and_introspection() -> None:
    x = Val(10.0, name="x")
    y = Val(20.0, name="y")
    z = Val(30.0, name="z")
    calls = {"a": 0, "b": 0, "c": 0}

    @Fn.define(name="a")
    def a() -> Effect[float]:
        calls["a"] += 1
        return (yield from get(x)) + 1.0

    @Fn.define(name="b")
    def b() -> Effect[float]:
        calls["b"] += 1
        return (yield from get(y)) + 2.0

    @Fn.define(name="c")
    def c() -> Effect[float]:
        calls["c"] += 1
        return (yield from get(a)) + (yield from get(z))

    ctx = Context()
    assert ctx.get(a) == 11.0
    assert ctx.get(b) == 22.0
    assert ctx.get(c) == 41.0
    assert calls == {"a": 1, "b": 1, "c": 1}

    ctx.set(x, 100.0)
    assert ctx.get(a) == 101.0
    assert calls == {"a": 2, "b": 1, "c": 1}

    assert ctx.sweep(keep_revisions=2) == 0

    ctx.set(y, 200.0)
    assert ctx.get(b) == 202.0
    assert calls == {"a": 2, "b": 2, "c": 1}

    evicted = ctx.sweep(keep_revisions=2)
    assert evicted >= 2

    assert ctx.get(a) == 101.0
    assert ctx.get(b) == 202.0
    assert calls == {"a": 2, "b": 2, "c": 1}

    assert ctx.depends_on(b, y)
    assert ctx.depends_on(c, x)
    assert calls == {"a": 2, "b": 2, "c": 2}
    path = ctx.path_to(c, x)
    assert path is not None
    assert [n.name for n in path] == ["c", "a", "x"]
    assert path[-1].value == 100.0
    tree = ctx.dependencies(c)
    assert tree.value == 131.0

    evicted_all = ctx.sweep(keep_revisions=0)
    assert evicted_all >= 3
    assert ctx.get(x) == 100.0
    assert ctx.get(y) == 200.0
    assert ctx.get(c) == 131.0
    assert calls["a"] == 3
    assert calls["c"] == 3


def test_sweep_reclaims_ephemeral_series_flatten_and_continue_series_rules() -> None:
    base_val = Val(100.0, name="base_val")
    cont_rate = Val(1.5, name="cont_rate")
    weak_continuations: list[weakref.ref[Series[Period, Maybe[float], Maybe[float]]]] = []

    def base_step(p: Period) -> Effect[tuple[Period, float, Period] | None]:
        if p == FEB:
            return None
        return p, (yield from get(base_val)), FEB

    base = Series.unfold(accrue(YF.cmonthly), seed=JAN, step=base_step, name="Base")

    def make_cont(
        last_node: Cons[Period, Maybe[float]] | None,
    ) -> Series[Period, Maybe[float], Maybe[float]]:
        assert last_node is not None
        tail = Series.of(
            accrue(YF.cmonthly),
            [(FEB, 50.0), (MAR, 60.0)],
            name="Cont",
        )
        scaled = ops.scale(tail, cont_rate, name="ScaledCont")
        weak_continuations.append(weakref.ref(scaled))
        return scaled

    chain = continue_series(base, make_cont, name="ContChain")
    flat = Series.flatten(chain, query=covered, split_keys=period_split, name="Flat")

    ctx = Context()
    assert ctx.get_at(flat, Q1) == pytest.approx(100.0 + (50.0 + 60.0) * 1.5)
    assert len(weak_continuations) == 1

    pairs = Val([(JAN, 10.0), (FEB, 20.0)], name="pairs")
    lit = Series.of(accrue(YF.cmonthly), pairs, name="Lit")
    assert ctx.get_at(lit, Q1) is Na
    assert ctx.get_at(lit, JAN) == 10.0

    for i in range(1, 5):
        ctx.set(base_val, 100.0 + i * 10.0)
        ctx.set(pairs, [(JAN, 10.0 + i), (FEB, 20.0 + i)])
        assert ctx.get_at(flat, Q1) == pytest.approx((100.0 + i * 10.0) + 110.0 * 1.5)
        assert ctx.get_at(lit, FEB) == pytest.approx(20.0 + i)
        evicted = ctx.sweep(keep_revisions=1)
        assert evicted > 0

    gc.collect()
    assert weak_continuations[0]() is None
    assert weak_continuations[-1]() is not None

    assert ctx.depends_on((flat, Q1), base_val)
    assert ctx.depends_on((flat, Q1), cont_rate)
    assert ctx.depends_on((lit, FEB), pairs)


def test_sweep_preserves_override_changed_at() -> None:
    x = Val(1.0, name="x")
    y = Val(2.0, name="y")
    dep_calls = 0

    @Fn.define(name="dep_x")
    def dep_x() -> Effect[float]:
        nonlocal dep_calls
        dep_calls += 1
        return (yield from get(x)) * 10.0

    ctx = Context()
    ctx.set(x, 5.0)
    assert ctx.get(dep_x) == 50.0
    assert dep_calls == 1

    ctx.set(y, 99.0)
    assert ctx.get(dep_x) == 50.0
    assert dep_calls == 1
    ctx.sweep(keep_revisions=1)

    ctx.set(y, 100.0)
    assert ctx.get(dep_x) == 50.0
    assert dep_calls == 1


def test_cycle_clean_skipped_and_dirty_resolved_entry_eq_and_ne_cut() -> None:
    bias = Val(1.0, name="bias")
    unrelated = Val(0.0, name="unrelated")
    a_calls = 0
    b_calls = 0

    @Fn.define(name="a")
    def a() -> Effect[float]:
        nonlocal a_calls
        a_calls += 1
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        return 0.5 * b_val + (yield from get(bias))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        nonlocal b_calls
        b_calls += 1
        return 0.5 * (yield from get(a))

    for first_rule, second_rule in ((a, b), (b, a)):
        a_calls = 0
        b_calls = 0
        ctx = Context()
        expected_first = Context().get(first_rule)
        expected_second = Context().get(second_rule)
        assert ctx.get(first_rule) == pytest.approx(expected_first)
        assert ctx.get(second_rule) == pytest.approx(expected_second)
        solved_counts = (a_calls, b_calls)

        ctx.set(unrelated, 42.0)
        assert ctx.get(first_rule) == pytest.approx(expected_first)
        assert ctx.get(second_rule) == pytest.approx(expected_second)
        assert (a_calls, b_calls) == solved_counts

        ctx.set(bias, 3.0)
        fresh = Context()
        fresh.set(bias, 3.0)
        assert ctx.get(first_rule) == pytest.approx(fresh.get(first_rule))
        assert ctx.get(second_rule) == pytest.approx(fresh.get(second_rule))
        assert a_calls > solved_counts[0]
        assert b_calls > solved_counts[1]

        ctx.set(unrelated, 99.0)
        evicted = ctx.sweep(keep_revisions=1)
        assert evicted >= 2
        before_sweep_recompute = (a_calls, b_calls)
        assert ctx.get(first_rule) == pytest.approx(fresh.get(first_rule))
        assert ctx.get(second_rule) == pytest.approx(fresh.get(second_rule))
        assert a_calls > before_sweep_recompute[0]
        assert b_calls > before_sweep_recompute[1]


def test_cycle_cold_starts_from_seed_matching_fresh_context() -> None:
    k = Val(1.0, name="k")

    @Fn.define(name="a")
    def a() -> Effect[float]:
        b_val = yield from get(b, seed=0.0, distance=abs_distance, tol=0.2, max_iter=50)
        return 0.5 * b_val + (yield from get(k))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        return (yield from get(a))

    ctx = Context()
    ctx.get(a)

    ctx.set(k, 10.0)
    fresh = Context()
    fresh.set(k, 10.0)
    assert ctx.get(a) == fresh.get(a)
    assert ctx.get(b) == fresh.get(b)


def test_self_loop_incremental_and_sweep() -> None:
    k = Val(1.0, name="k")
    unrelated = Val(0.0, name="unrelated")
    calls = 0

    @Fn.define(name="self_loop")
    def self_loop() -> Effect[float]:
        nonlocal calls
        calls += 1
        prev = yield from get(self_loop, seed=0.0, distance=abs_distance)
        return 0.5 * prev + (yield from get(k))

    ctx = Context()
    assert ctx.get(self_loop) == pytest.approx(2.0)
    solved = calls

    ctx.set(unrelated, 1.0)
    assert ctx.get(self_loop) == pytest.approx(2.0)
    assert calls == solved

    ctx.set(k, 4.0)
    fresh = Context()
    fresh.set(k, 4.0)
    assert ctx.get(self_loop) == pytest.approx(fresh.get(self_loop))
    assert calls > solved

    assert ctx.sweep(keep_revisions=0) >= 1
    before = calls
    assert ctx.get(self_loop) == pytest.approx(8.0)
    assert calls > before


def test_average_balance_debt_interest_incremental() -> None:
    start_date = date(2025, 12, 31)
    m_delta = relativedelta(months=1, day=31)
    p1 = Period(start_date, start_date + m_delta)
    p2 = p1.from_end(m_delta)
    d1 = p1.end
    d2 = p2.end

    opening_debt = Val(100.0, name="OpeningDebt")
    monthly_rate = KeyedVal({p1: 0.10, p2: 0.10}, name="MonthlyRate")
    unrelated = Val(0.0, name="Unrelated")
    interest_calls: dict[Period, int] = {p1: 0, p2: 0}

    seed_date: date | None = None

    @Series.define(last, seed=seed_date, name="Debt")
    def debt(prior_date: date | None) -> Effect[tuple[date, Maybe[float], date]]:
        if prior_date is None:
            return start_date, (yield from get(opening_debt)), start_date
        current_date = prior_date + m_delta
        begin = yield from get_at(debt, prior_date)
        interest_amt = yield from get_at(interest, Period(prior_date, current_date))
        return current_date, maybe.sum_some(begin, interest_amt), current_date

    @Series.define(accrue_drop(YF.act360), seed=p1, name="Interest")
    def interest(period: Period) -> Effect[tuple[Period, float, Period]]:
        interest_calls[period] = interest_calls.get(period, 0) + 1
        begin = yield from get_at(debt, period.start)
        end = yield from get_at(debt, period.end, seed=0.0, distance=maybe_abs_distance)
        rate = yield from get_at(monthly_rate, period)
        if isna(begin):
            avg_balance = 0.0
        else:
            avg_balance = begin if isna(end) else (begin + end) * 0.5
        return period, avg_balance * rate, period.from_end(m_delta)

    ctx = Context()
    d2_v1 = ctx.get_at(debt, d2)
    d1_v1 = ctx.get_at(debt, d1)
    fresh1 = Context()
    assert d1_v1 == pytest.approx(fresh1.get_at(debt, d1))
    assert d2_v1 == pytest.approx(fresh1.get_at(debt, d2))
    p1_after_init = interest_calls[p1]
    p2_after_init = interest_calls[p2]

    ctx.set(unrelated, 1.0)
    assert ctx.get_at(debt, d2) == pytest.approx(d2_v1)
    assert interest_calls[p1] == p1_after_init
    assert interest_calls[p2] == p2_after_init

    ctx.set_at(monthly_rate, p2, 0.20)
    d2_v2 = ctx.get_at(debt, d2)
    assert interest_calls[p1] == p1_after_init
    assert interest_calls[p2] > p2_after_init
    fresh2 = Context()
    fresh2.set_at(monthly_rate, p2, 0.20)
    assert d2_v2 == pytest.approx(fresh2.get_at(debt, d2))

    p1_before_open = interest_calls[p1]
    ctx.set(opening_debt, 250.0)
    d1_v3 = ctx.get_at(debt, d1)
    d2_v3 = ctx.get_at(debt, d2)
    assert interest_calls[p1] > p1_before_open
    fresh3 = Context()
    fresh3.set_at(monthly_rate, p2, 0.20)
    fresh3.set(opening_debt, 250.0)
    assert d1_v3 == pytest.approx(fresh3.get_at(debt, d1))
    assert d2_v3 == pytest.approx(fresh3.get_at(debt, d2))


def test_cycle_early_cutoff_skips_downstream_and_partial_member_cutoff() -> None:
    x = Val(-1.0, name="x")
    obs_a_calls = 0
    obs_b_calls = 0

    @Fn.define(name="a")
    def a() -> Effect[float]:
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        return max(0.0, 0.5 * b_val)

    @Fn.define(name="b")
    def b() -> Effect[float]:
        return (yield from get(x)) + 0.5 * (yield from get(a))

    @Fn.define(name="obs_a")
    def obs_a() -> Effect[float]:
        nonlocal obs_a_calls
        obs_a_calls += 1
        return (yield from get(a)) + 10.0

    @Fn.define(name="obs_b")
    def obs_b() -> Effect[float]:
        nonlocal obs_b_calls
        obs_b_calls += 1
        return (yield from get(b)) + 10.0

    ctx = Context()
    assert ctx.get(obs_a) == pytest.approx(10.0)
    assert ctx.get(obs_b) == pytest.approx(9.0)
    assert (obs_a_calls, obs_b_calls) == (1, 1)

    ctx.set(x, -5.0)
    assert ctx.get(obs_a) == pytest.approx(10.0)
    assert ctx.get(obs_b) == pytest.approx(5.0)
    assert obs_a_calls == 1
    assert obs_b_calls == 2


def test_cycle_disappearing_does_not_trigger_dead_branch() -> None:
    enabled = Val(True, name="enabled")
    denom = Val(2.0, name="denom")
    dead_calls = 0

    @Fn.define(name="dead")
    def dead() -> Effect[float]:
        nonlocal dead_calls
        dead_calls += 1
        return 1.0 / (yield from get(denom))

    @Fn.define(name="a")
    def a() -> Effect[float]:
        if not (yield from get(enabled)):
            return 42.0
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        return 0.5 * b_val + (yield from get(dead))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        if not (yield from get(enabled)):
            raise AssertionError("b must not run when disabled")
        return 0.5 * (yield from get(a))

    ctx = Context()
    assert ctx.get(a) == pytest.approx(2.0 / 3.0)
    dead_after_init = dead_calls
    assert dead_after_init >= 1

    ctx.set(enabled, False)
    ctx.set(denom, 0.0)
    assert ctx.get(a) == 42.0
    assert dead_calls == dead_after_init
    assert not ctx.depends_on(a, b)


def test_cycle_disappearing_when_guard_lives_in_other_scc_member() -> None:
    enabled = Val(True, name="enabled")
    denom = Val(2.0, name="denom")
    dead_calls = 0

    @Fn.define(name="dead")
    def dead() -> Effect[float]:
        nonlocal dead_calls
        dead_calls += 1
        return 1.0 / (yield from get(denom))

    @Fn.define(name="a")
    def a() -> Effect[float]:
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        if b_val < 0.0:
            return 0.0
        return 0.5 * b_val + (yield from get(dead))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        if not (yield from get(enabled)):
            return -1.0
        return 0.5 * (yield from get(a))

    ctx = Context()
    assert ctx.get(a) == pytest.approx(2.0 / 3.0)
    dead_after_init = dead_calls
    assert dead_after_init >= 1

    ctx.set(enabled, False)
    ctx.set(denom, 0.0)
    assert ctx.get(a) == 0.0
    assert dead_calls == dead_after_init


@pytest.mark.parametrize("entry", ["a", "b"])
def test_cycle_verification_ignores_error_behind_guard_on_cyclic_value(entry: str) -> None:
    x = Val(1.0, name="x")
    denom = Val(1.0, name="denom")

    @Fn.define(name="ratio")
    def ratio() -> Effect[float]:
        return 1.0 / (yield from get(denom))

    @Fn.define(name="a")
    def a() -> Effect[float]:
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        return 0.1 * b_val + (yield from get(x))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        a_val = yield from get(a, seed=0.0, distance=abs_distance)
        if a_val > 0.0:
            return 0.1 * a_val + (yield from get(ratio))
        return 0.1 * a_val

    rule = {"a": a, "b": b}[entry]
    ctx = Context()
    ctx.get(rule)

    # The new ``x`` turns the guard off, so the failing ``ratio`` is unreachable.
    ctx.set(x, -10.0)
    ctx.set(denom, 0.0)
    fresh = Context()
    fresh.set(x, -10.0)
    fresh.set(denom, 0.0)
    assert ctx.get(rule) == pytest.approx(fresh.get(rule))
    assert not ctx.depends_on(rule, ratio)

    # With the guard back on, the same error is real and must surface.
    ctx.set(x, 1.0)
    with pytest.raises(ZeroDivisionError):
        ctx.get(rule)
    ctx.set(denom, 1.0)
    assert ctx.get(rule) == pytest.approx(Context().get(rule))


def test_real_error_below_chained_cycles_surfaces_without_repeated_work() -> None:
    periods = 200
    rate = Val(0.01, name="rate")
    divisor = Val(1.0, name="divisor")
    calls = 0

    @KeyedFn.define(name="debt")
    def debt(n: int) -> Effect[float]:
        nonlocal calls
        calls += 1
        if n == 0:
            return 100.0 / (yield from get(divisor))
        begin = yield from get_at(debt, n - 1)
        return begin + (yield from get_at(interest, n))

    @KeyedFn.define(name="interest")
    def interest(n: int) -> Effect[float]:
        begin = yield from get_at(debt, n - 1)
        end = yield from get_at(debt, n, seed=0.0, distance=abs_distance)
        return 0.5 * (begin + end) * (yield from get(rate))

    ctx = Context()
    expected = ctx.get_at(debt, periods)

    ctx.set(divisor, 0.0)
    calls = 0
    with pytest.raises(ZeroDivisionError):
        ctx.get_at(debt, periods)
    assert calls <= 2 * (periods + 1)

    ctx.set(divisor, 1.0)
    assert ctx.get_at(debt, periods) == pytest.approx(expected)


@pytest.mark.parametrize("iterate_on_forward_only", [False, True])
def test_new_cycle_appearing_with_iterate(iterate_on_forward_only: bool) -> None:
    cyclic = Val(False, name="cyclic")
    top_calls = 0

    @Fn.define(name="a")
    def a() -> Effect[float]:
        if iterate_on_forward_only:
            b_val = yield from get(b, seed=0.0, distance=abs_distance)
        else:
            b_val = yield from get(b)
        return min(1.5, b_val + 1.0)

    @Fn.define(name="b")
    def b() -> Effect[float]:
        return (yield from get(c))

    @Fn.define(name="c")
    def c() -> Effect[float]:
        if (yield from get(cyclic)):
            if iterate_on_forward_only:
                return 0.5 * (yield from get(a))
            return 0.5 * (yield from get(a, seed=0.0, distance=abs_distance))
        return 1.0

    @Fn.define(name="top")
    def top() -> Effect[float]:
        nonlocal top_calls
        top_calls += 1
        return (yield from get(a)) * 10.0

    ctx = Context()
    assert ctx.get(top) == pytest.approx(15.0)
    assert top_calls == 1

    ctx.set(cyclic, True)
    assert ctx.get(top) == pytest.approx(15.0)
    assert ctx.get(a) == pytest.approx(1.5)
    assert top_calls == 1
    fresh = Context()
    fresh.set(cyclic, True)
    assert ctx.get(top) == pytest.approx(fresh.get(top))


def test_new_cycle_appearing_without_iterate_raises_and_recovers() -> None:
    cyclic_err = Val(False, name="cyclic_err")

    @Fn.define(name="p")
    def p() -> Effect[float]:
        return (yield from get(q)) + 1.0

    @Fn.define(name="q")
    def q() -> Effect[float]:
        if (yield from get(cyclic_err)):
            return (yield from get(p))
        return 5.0

    ctx = Context()
    assert ctx.get(p) == 6.0

    ctx.set(cyclic_err, True)
    with pytest.raises(CycleError):
        ctx.get(p)

    ctx.set(cyclic_err, False)
    assert ctx.get(p) == 6.0


def test_new_cycle_through_previously_cached_branch() -> None:
    link = Val(False, name="link")

    @Fn.define(name="a")
    def a() -> Effect[float]:
        if (yield from get(link)):
            return 1.0 + (yield from get(b, seed=0.0, distance=abs_distance))
        return 0.0

    @Fn.define(name="b")
    def b() -> Effect[float]:
        return (yield from get(c))

    @Fn.define(name="c")
    def c() -> Effect[float]:
        if (yield from get(link)):
            return 0.5 * (yield from get(a))
        return 10.0

    ctx = Context()
    assert ctx.get(b) == 10.0
    assert ctx.get(a) == 0.0

    ctx.set(link, True)
    fresh = Context()
    fresh.set(link, True)
    assert ctx.get(a) == pytest.approx(fresh.get(a))
    assert ctx.get(b) == pytest.approx(fresh.get(b))
    assert ctx.get(c) == pytest.approx(fresh.get(c))


def test_merging_two_sccs_and_existing_scc_reaching_ancestor() -> None:
    merge = Val(False, name="merge")
    d_bias = Val(1.0, name="d_bias")
    unrelated = Val(0.0, name="unrelated")
    calls = {"a": 0, "b": 0, "c": 0, "d": 0}

    @Fn.define(name="a")
    def a() -> Effect[float]:
        calls["a"] += 1
        b_val = yield from get(b, seed=0.0, distance=abs_distance)
        return 0.25 * b_val + 1.0

    @Fn.define(name="b")
    def b() -> Effect[float]:
        calls["b"] += 1
        a_val = yield from get(a)
        if (yield from get(merge)):
            c_val = yield from get(c)
            return 0.25 * a_val + 0.25 * c_val
        return 0.25 * a_val

    @Fn.define(name="c")
    def c() -> Effect[float]:
        calls["c"] += 1
        d_val = yield from get(d, seed=0.0, distance=abs_distance)
        return 0.25 * d_val + 2.0

    @Fn.define(name="d")
    def d() -> Effect[float]:
        calls["d"] += 1
        c_val = yield from get(c)
        bias = yield from get(d_bias)
        if (yield from get(merge)):
            a_val = yield from get(a)
            return 0.25 * c_val + 0.25 * a_val + bias
        return 0.25 * c_val + bias

    ctx = Context()
    assert ctx.get(a) == pytest.approx(Context().get(a))
    assert ctx.get(c) == pytest.approx(Context().get(c))

    ctx.set(merge, True)
    fresh = Context()
    fresh.set(merge, True)
    assert ctx.get(a) == pytest.approx(fresh.get(a))
    assert ctx.get(b) == pytest.approx(fresh.get(b))
    assert ctx.get(c) == pytest.approx(fresh.get(c))
    assert ctx.get(d) == pytest.approx(fresh.get(d))
    merged_counts = dict(calls)

    ctx.set(unrelated, 7.0)
    assert ctx.get(a) == pytest.approx(fresh.get(a))
    assert ctx.get(d) == pytest.approx(fresh.get(d))
    assert calls == merged_counts

    ctx.set(d_bias, 5.0)
    fresh2 = Context()
    fresh2.set(merge, True)
    fresh2.set(d_bias, 5.0)
    assert ctx.get(a) == pytest.approx(fresh2.get(a))
    assert ctx.get(c) == pytest.approx(fresh2.get(c))
    assert all(calls[k] > merged_counts[k] for k in calls)


def test_existing_scc_newly_reaches_active_ancestor() -> None:
    link = Val(False, name="link")

    @Fn.define(name="a")
    def a() -> Effect[float]:
        if (yield from get(link)):
            return 1.0 + 0.2 * (yield from get(c, seed=0.0, distance=abs_distance))
        return 1.0

    @Fn.define(name="e")
    def e() -> Effect[float]:
        return (yield from get(a))

    @Fn.define(name="c")
    def c() -> Effect[float]:
        return 2.0 + 0.2 * (yield from get(d, seed=0.0, distance=abs_distance))

    @Fn.define(name="d")
    def d() -> Effect[float]:
        return 0.2 * (yield from get(e)) + 0.2 * (yield from get(c))

    ctx = Context()
    assert ctx.get(c) == pytest.approx(Context().get(c))
    assert ctx.get(a) == 1.0

    ctx.set(link, True)
    fresh = Context()
    fresh.set(link, True)
    assert ctx.get(a) == pytest.approx(fresh.get(a))
    assert ctx.get(c) == pytest.approx(fresh.get(c))
    assert ctx.get(d) == pytest.approx(fresh.get(d))
    assert ctx.get(e) == pytest.approx(fresh.get(e))


def test_convergence_error_leaves_context_clean() -> None:
    factor = Val(2.0, name="factor")

    @Fn.define(name="diverge")
    def diverge() -> Effect[float]:
        prev = yield from get(diverge, seed=1.0, distance=abs_distance, tol=1e-4, max_iter=10)
        return (yield from get(factor)) * prev + 1.0

    ctx = Context()
    with pytest.raises(ConvergenceError):
        ctx.get(diverge)

    ctx.set(factor, 0.2)
    assert ctx.get(diverge) == pytest.approx(1.25, rel=1e-3)


def test_boundary_type_and_value_errors() -> None:
    val = Val(1.0, name="val")
    kv = KeyedVal({"a": 1.0}, name="kv")
    fn = Fn(lambda: 1.0, name="fn")
    series = Series.of(exact, [(JAN, 1.0)], name="series")
    ctx = Context()

    bad_val: Any = fn
    bad_val2: Any = kv
    bad_kv: Any = series
    bad_kv2: Any = val

    with pytest.raises(TypeError):
        ctx.set(bad_val, 2.0)
    with pytest.raises(TypeError):
        ctx.set(bad_val2, 2.0)
    with pytest.raises(TypeError):
        ctx.set_at(bad_kv, JAN, 2.0)
    with pytest.raises(TypeError):
        ctx.set_at(bad_kv2, "a", 2.0)
    with pytest.raises(ValueError):
        ctx.sweep(keep_revisions=-1)


def test_reentrant_mutations_raise_runtime_error() -> None:
    x = Val(1.0, name="x")
    kv = KeyedVal({"a": 1.0}, name="kv")
    ctx = Context()

    @Fn.define(name="mut_set")
    def mut_set() -> Effect[float]:
        _ = yield from get(x)
        ctx.set(x, 2.0)
        return 0.0

    @Fn.define(name="mut_set_at")
    def mut_set_at() -> Effect[float]:
        _ = yield from get_at(kv, "a")
        ctx.set_at(kv, "a", 2.0)
        return 0.0

    @Fn.define(name="mut_sweep")
    def mut_sweep() -> Effect[float]:
        _ = yield from get(x)
        ctx.sweep()
        return 0.0

    with pytest.raises(RuntimeError):
        ctx.get(mut_set)
    with pytest.raises(RuntimeError):
        ctx.get(mut_set_at)
    with pytest.raises(RuntimeError):
        ctx.get(mut_sweep)

    trigger = Val(False, name="trigger")

    @Fn.define(name="child")
    def child() -> Effect[float]:
        if (yield from get(trigger)):
            ctx.set(x, 99.0)
        return 1.0

    @Fn.define(name="parent")
    def parent() -> Effect[float]:
        return (yield from get(child)) + 1.0

    assert ctx.get(parent) == 2.0
    ctx.set(trigger, True)
    with pytest.raises(RuntimeError):
        ctx.get(parent)

    ctx.set(trigger, False)
    assert ctx.get(parent) == 2.0


def test_nested_iterate_hitting_outer_fp_cut_during_verify() -> None:
    bias = Val(1.0, name="bias")

    @Fn.define(name="c")
    def c() -> Effect[float]:
        return 1.0 + 0.2 * (yield from get(b))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        c_val = yield from get(c, seed=0.0, distance=abs_distance)
        d_val = yield from get(d, seed=0.0, distance=abs_distance)
        return 0.2 * c_val + 0.2 * d_val

    @Fn.define(name="d")
    def d() -> Effect[float]:
        return 0.2 * (yield from get(b)) + (yield from get(bias))

    @Fn.define(name="top")
    def top() -> Effect[float]:
        return (yield from get(c)) + 10.0

    ctx = Context()
    assert ctx.get(top) == pytest.approx(Context().get(top))

    ctx.set(bias, 3.0)
    fresh = Context()
    fresh.set(bias, 3.0)
    assert ctx.get(top) == pytest.approx(fresh.get(top))


def test_inner_iterate_hitting_outer_non_fp_cell_during_verify_raises_cycle_error() -> None:
    link = Val(False, name="link")

    @Fn.define(name="c")
    def c() -> Effect[float]:
        return 1.0 + (yield from get(b))

    @Fn.define(name="b")
    def b() -> Effect[float]:
        d_val = yield from get(d, seed=0.0, distance=abs_distance)
        if (yield from get(link)):
            return d_val + (yield from get(c))
        return 0.2 * d_val

    @Fn.define(name="d")
    def d() -> Effect[float]:
        return 0.2 * (yield from get(b)) + 1.0

    @Fn.define(name="top")
    def top() -> Effect[float]:
        return (yield from get(c)) + 10.0

    ctx = Context()
    assert ctx.get(top) == pytest.approx(Context().get(top))

    ctx.set(link, True)
    fresh = Context()
    fresh.set(link, True)
    with pytest.raises(CycleError):
        fresh.get(top)
    with pytest.raises(CycleError):
        ctx.get(top)


def test_active_fp_cut_verifying_cached_branch_preserves_second_iterate_spec() -> None:
    link = Val(False, name="link")

    @Fn.define(name="c")
    def c() -> Effect[float]:
        x_val = yield from get(x)
        if (yield from get(link)):
            d_val = yield from get(d)
            return 0.5 * (x_val + d_val)
        return 0.5 * x_val

    @Fn.define(name="x")
    def x() -> Effect[float]:
        return 0.0 * (yield from get(c, seed=0.0, distance=abs_distance, max_iter=1))

    @Fn.define(name="d")
    def d() -> Effect[float]:
        return (yield from get(e, seed=100.0, distance=abs_distance, tol=1e-6, max_iter=1))

    @Fn.define(name="e")
    def e() -> Effect[float]:
        return 0.0 * (yield from get(c))

    ctx = Context()
    assert ctx.get(c) == 0.0
    assert ctx.get(d) == 0.0

    ctx.set(link, True)
    fresh = Context()
    fresh.set(link, True)
    with pytest.raises(ConvergenceError):
        fresh.get(c)
    with pytest.raises(ConvergenceError):
        ctx.get(c)


def test_deep_interleaved_verify_and_recompute_no_recursion_error() -> None:
    month = relativedelta(months=1)
    prior_month = relativedelta(months=-1)
    first_month = Period(date(2026, 1, 1), date(2026, 2, 1))
    growth_rate = Val(0.01, name="Growth rate")
    unrelated = Val(0.0, name="Unrelated")
    calls = 0

    @Series.define(accrue(YF.act360), seed=first_month, name="Opening")
    def opening(period: Period) -> tuple[Period, Thunk[float], Period]:
        def amount() -> Effect[float]:
            if period == first_month:
                return 100.0
            prior = yield from get_at(line_item, period.from_start(prior_month))
            if isna(prior):
                raise ValueError(f"Missing prior-month amount for {period}")
            return prior

        return period, Thunk(amount), period.from_end(month)

    @Series.define(accrue(YF.act360), seed=first_month, name="Line item")
    def line_item(period: Period) -> tuple[Period, Thunk[float], Period]:
        def amount() -> Effect[float]:
            nonlocal calls
            calls += 1
            gr = yield from get(growth_rate)
            base = yield from get_at(opening, period)
            if isna(base):
                raise ValueError(f"Missing opening amount for {period}")
            return base + gr

        return period, Thunk(amount), period.from_end(month)

    target = first_month.shift(relativedelta(months=1000))
    ctx = Context()
    assert ctx.get_at(line_item, target) == pytest.approx(100.0 + 1001 * 0.01)
    assert calls == 1001

    ctx.set(growth_rate, 0.001)
    updated = ctx.get_at(line_item, target)
    assert calls == 2002
    fresh = Context()
    fresh.set(growth_rate, 0.001)
    expected = fresh.get_at(line_item, target)
    assert updated == pytest.approx(expected)
    assert calls == 3003

    ctx.set(unrelated, 1.0)
    assert ctx.get_at(line_item, target) == pytest.approx(expected)
    assert calls == 3003


def test_deep_interleaved_verify_recompute_with_early_cutoff() -> None:
    delta = Val(2.0, name="delta")
    links = 800
    clamp_at = 450
    mid_calls = [0] * links
    wrap_calls = [0] * links

    def make_pair(idx: int, prev: Fn[float] | None) -> tuple[Fn[float], Fn[float]]:
        def mid_fn() -> Effect[float]:
            mid_calls[idx] += 1
            if idx <= clamp_at:
                step = yield from get(delta)
                if prev is None:
                    return 100.0 + step
                base = yield from get(prev)
                if idx == clamp_at:
                    return min(base + step, 1500.0)
                return base + step
            assert prev is not None
            return (yield from get(prev)) + 1.0

        mid = Fn(mid_fn, name=f"mid_{idx}")

        def wrap_fn() -> Effect[float]:
            wrap_calls[idx] += 1
            return (yield from get(mid))

        wrap = Fn(wrap_fn, name=f"wrap_{idx}")
        return mid, wrap

    prev_wrap: Fn[float] | None = None
    for i in range(links):
        _, prev_wrap = make_pair(i, prev_wrap)
    assert prev_wrap is not None

    tail_len = links - 1 - clamp_at
    ctx = Context()
    assert ctx.get(prev_wrap) == pytest.approx(100.0 + (clamp_at + 1) * 2.0 + tail_len)

    ctx.set(delta, 4.0)
    assert ctx.get(prev_wrap) == pytest.approx(1500.0 + tail_len)
    assert all(c == 2 for c in mid_calls)
    assert all(c == 2 for c in wrap_calls)

    ctx.set(delta, 5.0)
    assert ctx.get(prev_wrap) == pytest.approx(1500.0 + tail_len)
    assert all(c == 3 for c in mid_calls[: clamp_at + 1])
    assert all(c == 2 for c in mid_calls[clamp_at + 1 :])
    assert all(c == 2 for c in wrap_calls[clamp_at:])


def test_interleaved_verify_recompute_forming_cycle_across_multiple_verify_frames() -> None:
    trigger = Val(False, name="trigger")

    @Fn.define(name="a")
    def a() -> Effect[float]:
        if (yield from get(trigger)):
            return 1.0 + 0.25 * (yield from get(b, seed=0.0, distance=abs_distance))
        return 1.0

    @Fn.define(name="b")
    def b() -> Effect[float]:
        return (yield from get(c))

    @Fn.define(name="c")
    def c() -> Effect[float]:
        if (yield from get(trigger)):
            return 2.0 + 0.25 * (yield from get(d))
        return 2.0

    @Fn.define(name="d")
    def d() -> Effect[float]:
        return (yield from get(e))

    @Fn.define(name="e")
    def e() -> Effect[float]:
        if (yield from get(trigger)):
            return 0.5 * (yield from get(a))
        return 3.0

    ctx = Context()
    assert ctx.get(a) == 1.0
    assert ctx.get(b) == 2.0
    assert ctx.get(d) == 3.0

    ctx.set(trigger, True)
    fresh = Context()
    fresh.set(trigger, True)
    assert ctx.get(a) == pytest.approx(fresh.get(a))
    assert ctx.get(b) == pytest.approx(fresh.get(b))
    assert ctx.get(c) == pytest.approx(fresh.get(c))
    assert ctx.get(d) == pytest.approx(fresh.get(d))
    assert ctx.get(e) == pytest.approx(fresh.get(e))
