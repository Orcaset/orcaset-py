from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from dateutil.relativedelta import relativedelta

from orcaset import (
    YF,
    Context,
    Effect,
    Fn,
    KeyedVal,
    Maybe,
    Na,
    Period,
    Series,
    Thunk,
    Val,
    formatter,
    get,
    get_at,
    maybe,
    maybe_abs_distance,
    ops,
    period_union,
    query,
    stmt,
)

type GrowthSchedule = tuple[tuple[Period, float], ...]

START_DATE = date(2025, 12, 31)
QUARTER = relativedelta(months=3, day=31)
PRIOR_QUARTER = relativedelta(months=-3, day=31)

Q1 = Period(START_DATE, START_DATE + QUARTER)
Q2 = Q1.from_end(QUARTER)
Q3 = Q2.from_end(QUARTER)
Q4 = Q3.from_end(QUARTER)

QUARTERS: tuple[Period, ...] = (Q1, Q2, Q3, Q4)
QUARTER_LABELS: dict[Period, str] = {Q1: "Q1", Q2: "Q2", Q3: "Q3", Q4: "Q4"}
DEBT_DATES: tuple[date, ...] = (START_DATE, Q1.end, Q2.end, Q3.end, Q4.end)
DEBT_LABELS: dict[date, str] = {
    START_DATE: "Open",
    Q1.end: "Q1",
    Q2.end: "Q2",
    Q3.end: "Q3",
    Q4.end: "Q4",
}
STATEMENT_COLUMNS: tuple[stmt.StmtKey, ...] = (START_DATE, Q1, Q2, Q3, Q4)


@dataclass(slots=True)
class EvalCounts:
    revenue: dict[Period, int]
    costs: dict[Period, int]
    debt: dict[date, int]
    interest: dict[Period, int]
    exit_value: int = 0
    net_proceeds: int = 0

    @classmethod
    def zero(cls) -> EvalCounts:
        return cls(
            revenue={q: 0 for q in QUARTERS},
            costs={q: 0 for q in QUARTERS},
            debt={d: 0 for d in DEBT_DATES},
            interest={q: 0 for q in QUARTERS},
        )

    def snapshot(self) -> EvalCounts:
        return EvalCounts(
            revenue=dict(self.revenue),
            costs=dict(self.costs),
            debt=dict(self.debt),
            interest=dict(self.interest),
            exit_value=self.exit_value,
            net_proceeds=self.net_proceeds,
        )

    def delta_since(self, before: EvalCounts) -> EvalCounts:
        return EvalCounts(
            revenue={q: self.revenue[q] - before.revenue[q] for q in QUARTERS},
            costs={q: self.costs[q] - before.costs[q] for q in QUARTERS},
            debt={d: self.debt[d] - before.debt[d] for d in DEBT_DATES},
            interest={q: self.interest[q] - before.interest[q] for q in QUARTERS},
            exit_value=self.exit_value - before.exit_value,
            net_proceeds=self.net_proceeds - before.net_proceeds,
        )


@dataclass(frozen=True, slots=True)
class StepSnapshot:
    statement: stmt.StatementResult
    exit_value: float
    net_proceeds: float
    delta: EvalCounts


counts = EvalCounts.zero()

initial_revenue = Val(100.0, name="Initial revenue")
growth_schedule: Val[GrowthSchedule] = Val(
    ((Q2, 0.05), (Q3, 0.05), (Q4, 0.04)),
    name="Growth schedule",
)
growth = Series.of(query.exact, growth_schedule, name="Revenue growth")
cost_rates = KeyedVal({Q1: 0.40, Q2: 0.40, Q3: 0.40, Q4: 0.40}, name="Cost rate")
opening_debt = Val(200.0, name="Opening debt")
interest_rate = Val(0.02, name="Quarterly interest rate")
exit_multiple = Val(8.0, name="Exit multiple")
min_exit_value = Val(300.0, name="Minimum exit value")


@Series.define(query.accrue(YF.cmonthly), seed=Q1, name="Revenue")
def revenue(period: Period) -> tuple[Period, Thunk[Maybe[float]], Period] | None:
    if period > Q4:
        return None

    def compute() -> Effect[Maybe[float]]:
        counts.revenue[period] += 1
        if period == Q1:
            return (yield from get(initial_revenue))
        prior = yield from get_at(revenue, period.shift(PRIOR_QUARTER))
        rate = yield from get_at(growth, period)
        return maybe.mul_some(prior, maybe.sum_some(1.0, rate))

    return period, Thunk(compute), period.from_end(QUARTER)


@Series.define(query.accrue(YF.cmonthly), seed=Q1, name="Costs")
def costs(period: Period) -> tuple[Period, Thunk[Maybe[float]], Period] | None:
    if period > Q4:
        return None

    def compute() -> Effect[Maybe[float]]:
        counts.costs[period] += 1
        rev = yield from get_at(revenue, period)
        rate = yield from get_at(cost_rates, period)
        return maybe.mul_some(rev, -rate)

    return period, Thunk(compute), period.from_end(QUARTER)


noi = ops.add(revenue, costs, merge_keys=period_union, name="NOI")


@Series.define(query.last, seed=START_DATE, name="Debt")
def debt(current_date: date) -> Effect[tuple[date, Maybe[float], date] | None]:
    if current_date > Q4.end:
        return None
    counts.debt[current_date] += 1
    if current_date == START_DATE:
        return START_DATE, (yield from get(opening_debt)), START_DATE + QUARTER

    prior_date = current_date + PRIOR_QUARTER
    begin = yield from get_at(debt, prior_date)
    interest_amt = yield from get_at(interest, Period(prior_date, current_date))
    return current_date, maybe.sum_some(begin, interest_amt), current_date + QUARTER


@Series.define(query.accrue_drop(YF.act360), seed=Q1, name="Interest")
def interest(period: Period) -> Effect[tuple[Period, float, Period] | None]:
    if period > Q4:
        return None
    counts.interest[period] += 1
    begin = yield from get_at(debt, period.start)
    end = yield from get_at(debt, period.end, seed=0.0, distance=maybe_abs_distance)
    rate = yield from get(interest_rate)
    if maybe.isna(begin):
        avg_balance = 0.0
    else:
        avg_balance = begin if maybe.isna(end) else (begin + end) * 0.5
    return period, avg_balance * rate, period.from_end(QUARTER)


@Fn.define(name="Exit value")
def exit_value() -> Effect[Maybe[float]]:
    counts.exit_value += 1
    q4_noi = yield from get_at(noi, Q4)
    multiple = yield from get(exit_multiple)
    floor = yield from get(min_exit_value)
    if maybe.isna(q4_noi):
        return Na
    return max(floor, q4_noi * multiple)


@Fn.define(name="Net proceeds")
def net_proceeds() -> Effect[Maybe[float]]:
    counts.net_proceeds += 1
    gross = yield from get(exit_value)
    q4_debt = yield from get_at(debt, Q4.end)
    return maybe.sub_some(gross, q4_debt)


statement = stmt.Stmt(stmt.Total(noi, [revenue, costs]), debt, interest)


def require_float(value: Maybe[float], label: str) -> float:
    if maybe.isna(value):
        raise AssertionError(f"{label} unexpectedly resolved to Na")
    return value


def evaluate(ctx: Context) -> StepSnapshot:
    before = counts.snapshot()
    result = statement.values(ctx, STATEMENT_COLUMNS)
    gross = require_float(ctx.get(exit_value), "Exit value")
    proceeds = require_float(ctx.get(net_proceeds), "Net proceeds")
    return StepSnapshot(
        statement=result,
        exit_value=gross,
        net_proceeds=proceeds,
        delta=counts.delta_since(before),
    )


def format_quarter_counts(per_quarter: dict[Period, int]) -> str:
    parts = " ".join(f"{QUARTER_LABELS[q]}={per_quarter[q]}" for q in QUARTERS)
    return f"{parts} (total {sum(per_quarter.values())})"


def format_debt_counts(per_date: dict[date, int]) -> str:
    parts = " ".join(f"{DEBT_LABELS[d]}={per_date[d]}" for d in DEBT_DATES)
    return f"{parts} (total {sum(per_date.values())})"


def print_deltas(label: str, delta: EvalCounts) -> None:
    print(f"{label}:")
    print(f"  revenue:      {format_quarter_counts(delta.revenue)}")
    print(f"  costs:        {format_quarter_counts(delta.costs)}")
    print(f"  debt:         {format_debt_counts(delta.debt)}")
    print(f"  interest:     {format_quarter_counts(delta.interest)}")
    print(f"  exit_value:   {delta.exit_value}")
    print(f"  net_proceeds: {delta.net_proceeds}")


def main() -> None:
    zero_quarters = {q: 0 for q in QUARTERS}
    zero_debt = {d: 0 for d in DEBT_DATES}

    ctx = Context()

    print("=== Step 1: Initial evaluation ===")
    step1 = evaluate(ctx)
    print(formatter.fixed_width_table(step1.statement))
    print(f"Exit value:   {step1.exit_value:,.2f}")
    print(f"Net proceeds: {step1.net_proceeds:,.2f}")
    print_deltas("Initial call counts", step1.delta)

    assert step1.delta.revenue == {q: 1 for q in QUARTERS}
    assert step1.delta.costs == {q: 1 for q in QUARTERS}
    assert step1.delta.debt[START_DATE] == 1
    assert all(step1.delta.debt[q.end] > 1 for q in QUARTERS)
    assert all(step1.delta.interest[q] > 1 for q in QUARTERS)
    assert step1.delta.exit_value == 1
    assert step1.delta.net_proceeds == 1
    assert math.isclose(step1.exit_value, 550.368, rel_tol=1e-12)

    print("\n=== Step 2: Narrow update (exit_multiple = 10.0) ===")
    ctx.set(exit_multiple, 10.0)
    step2 = evaluate(ctx)
    print(f"Exit value:   {step2.exit_value:,.2f}")
    print(f"Net proceeds: {step2.net_proceeds:,.2f}")
    print_deltas("Recomputation deltas", step2.delta)

    assert step2.delta.revenue == zero_quarters
    assert step2.delta.costs == zero_quarters
    assert step2.delta.debt == zero_debt
    assert step2.delta.interest == zero_quarters
    assert step2.delta.exit_value == 1
    assert step2.delta.net_proceeds == 1
    assert math.isclose(step2.exit_value, 687.96, rel_tol=1e-12)

    print("\n=== Step 3: Per-key update (cost_rates[Q3] = 0.45) ===")
    ctx.set_at(cost_rates, Q3, 0.45)
    step3 = evaluate(ctx)
    print(formatter.fixed_width_table(step3.statement))
    print(f"Exit value:   {step3.exit_value:,.2f}")
    print(f"Net proceeds: {step3.net_proceeds:,.2f}")
    print_deltas("Recomputation deltas", step3.delta)

    assert step3.delta.revenue == zero_quarters
    assert step3.delta.costs == {Q1: 0, Q2: 0, Q3: 1, Q4: 0}
    assert step3.delta.debt == zero_debt
    assert step3.delta.interest == zero_quarters
    assert step3.delta.exit_value == 0
    assert step3.delta.net_proceeds == 0
    assert step3.net_proceeds == step2.net_proceeds

    print("\n=== Step 4a: Early cutoff on growth_schedule (Q4 changes from 0.04 to 0.12) ===")
    updated_growth: GrowthSchedule = ((Q2, 0.05), (Q3, 0.05), (Q4, 0.12))
    ctx.set(growth_schedule, updated_growth)
    step4a = evaluate(ctx)
    print(f"Exit value:   {step4a.exit_value:,.2f}")
    print(f"Net proceeds: {step4a.net_proceeds:,.2f}")
    print_deltas("Recomputation deltas", step4a.delta)

    assert step4a.delta.revenue == {Q1: 0, Q2: 0, Q3: 0, Q4: 1}
    assert step4a.delta.costs == {Q1: 0, Q2: 0, Q3: 0, Q4: 1}
    assert step4a.delta.debt == zero_debt
    assert step4a.delta.interest == zero_quarters
    assert step4a.delta.exit_value == 1
    assert step4a.delta.net_proceeds == 1
    assert math.isclose(step4a.exit_value, 740.88, rel_tol=1e-12)

    print(
        "\n=== Step 4b: Early cutoff on clamp (min_exit_value = 350.0, still below valuation) ==="
    )
    ctx.set(min_exit_value, 350.0)
    step4b = evaluate(ctx)
    print(f"Exit value:   {step4b.exit_value:,.2f}")
    print(f"Net proceeds: {step4b.net_proceeds:,.2f}")
    print_deltas("Recomputation deltas", step4b.delta)

    assert step4b.delta.revenue == zero_quarters
    assert step4b.delta.costs == zero_quarters
    assert step4b.delta.debt == zero_debt
    assert step4b.delta.interest == zero_quarters
    assert step4b.delta.exit_value == 1
    assert step4b.delta.net_proceeds == 0
    assert step4b.exit_value == step4a.exit_value
    assert step4b.net_proceeds == step4a.net_proceeds

    print("\n=== Step 5: Cyclic solver update (interest_rate = 0.03) ===")
    ctx.set(interest_rate, 0.03)
    step5 = evaluate(ctx)
    print(formatter.fixed_width_table(step5.statement))
    print(f"Exit value:   {step5.exit_value:,.2f}")
    print(f"Net proceeds: {step5.net_proceeds:,.2f}")
    print_deltas("Recomputation deltas", step5.delta)

    assert step5.delta.revenue == zero_quarters
    assert step5.delta.costs == zero_quarters
    assert step5.delta.debt[START_DATE] == 0
    assert all(step5.delta.debt[q.end] > 0 for q in QUARTERS)
    assert all(step5.delta.interest[q] > 0 for q in QUARTERS)
    assert step5.delta.exit_value == 0
    assert step5.delta.net_proceeds == 1

    fresh = Context()
    fresh.set(exit_multiple, 10.0)
    fresh.set_at(cost_rates, Q3, 0.45)
    fresh.set(growth_schedule, updated_growth)
    fresh.set(min_exit_value, 350.0)
    fresh.set(interest_rate, 0.03)
    fresh_proceeds = require_float(fresh.get(net_proceeds), "Fresh net proceeds")
    print(
        f"Fresh Context net proceeds: {fresh_proceeds:,.2f} "
        f"(matches incremental: {step5.net_proceeds == fresh_proceeds})"
    )
    assert step5.net_proceeds == fresh_proceeds

    print("\n=== Step 6: Context isolation and sweep(keep_revisions=1) ===")
    isolated = Context()
    isolated_exit = require_float(isolated.get(exit_value), "Isolated exit value")
    isolated_proceeds = require_float(isolated.get(net_proceeds), "Isolated net proceeds")
    print(
        f"Fresh Context defaults: Exit value {isolated_exit:,.2f}, "
        f"Net proceeds {isolated_proceeds:,.2f}"
    )
    assert isolated_exit == step1.exit_value
    assert isolated_proceeds == step1.net_proceeds

    evicted = ctx.sweep(keep_revisions=1)
    print(f"Evicted stale cells (keep_revisions=1): {evicted}")
    assert evicted > 0

    step6 = evaluate(ctx)
    print_deltas("Recomputation deltas after sweep", step6.delta)
    assert step6.delta.revenue == zero_quarters
    assert step6.delta.costs == zero_quarters
    assert step6.delta.debt == zero_debt
    assert step6.delta.interest == zero_quarters
    assert step6.delta.exit_value == 0
    assert step6.delta.net_proceeds == 0
    assert step6.exit_value == step5.exit_value
    assert step6.net_proceeds == step5.net_proceeds


if __name__ == "__main__":
    main()
