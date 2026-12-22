from datetime import date
from typing import assert_type

from orcaset import YF, Context, DepNode, Fn, KeyedVal, Period, Series, Val, ops
from orcaset.query import accrue

JAN = Period(date(2026, 1, 1), date(2026, 2, 1))
revenue = Series.of(accrue(YF.cmonthly), [(JAN, 100.0)], name="Revenue")
costs = ops.scale(revenue, -0.5, name="Costs")
total = Val(1.0, name="total")
computed = Fn(lambda: 1.0, name="computed")
rates = KeyedVal({"a": 0.05}, name="rates")
ctx = Context()

assert_type(ctx.depends_on((costs, JAN), (revenue, JAN)), bool)
assert_type(ctx.depends_on(total, (revenue, JAN)), bool)
assert_type(ctx.depends_on((costs, JAN), total), bool)
assert_type(ctx.path_to((costs, JAN), (revenue, JAN)), tuple[DepNode, ...] | None)
assert_type(ctx.path_to(total, total, structural=True), tuple[DepNode, ...] | None)
assert_type(ctx.dependencies(costs, JAN), DepNode)
assert_type(ctx.dependencies(total), DepNode)
assert_type(ctx.dependencies(costs, JAN, structural=True), DepNode)
assert_type(ctx.set(total, 2.0), None)
assert_type(ctx.set_at(rates, "a", 0.08), None)
assert_type(ctx.sweep(), int)
assert_type(ctx.sweep(keep_revisions=0), int)

ctx.depends_on((costs, "jan"), (revenue, JAN))  # pyrefly: ignore[bad-argument-type]
ctx.depends_on((costs, JAN), (revenue, date(2026, 1, 1)))  # pyrefly: ignore[bad-argument-type]
ctx.depends_on(costs, (revenue, JAN))  # pyrefly: ignore[bad-argument-type]
ctx.depends_on((total, JAN), (revenue, JAN))  # pyrefly: ignore[bad-argument-type]
ctx.path_to((costs, JAN), revenue)  # pyrefly: ignore[bad-argument-type]
ctx.dependencies(costs)  # pyrefly: ignore[bad-argument-type]
ctx.dependencies(total, JAN)  # pyrefly: ignore[bad-argument-type]
ctx.set(total, "bad")  # pyrefly: ignore[bad-argument-type]
ctx.set(computed, 2.0)  # pyrefly: ignore[bad-argument-type]
ctx.set(rates, 2.0)  # pyrefly: ignore[bad-argument-type]
ctx.set_at(rates, 1, 0.08)  # pyrefly: ignore[bad-argument-type]
ctx.set_at(rates, "a", "bad")  # pyrefly: ignore[bad-argument-type]
ctx.set_at(revenue, JAN, 2.0)  # pyrefly: ignore[bad-argument-type]
ctx.set_at(total, "a", 2.0)  # pyrefly: ignore[bad-argument-type]
ctx.sweep(1)  # pyrefly: ignore[bad-argument-count]
ctx.sweep(keep_revisions="1")  # pyrefly: ignore[bad-argument-type]
