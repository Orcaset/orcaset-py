from collections.abc import Iterator
from datetime import date

from dateutil.relativedelta import relativedelta

from orcaset import (
    Chain,
    Context,
    Effect,
    Fn,
    Period,
    Series,
    Thunk,
    get,
    keys_until,
    ops,
    period_union,
    resample,
)
from orcaset.maybe import Maybe, Na, isna
from orcaset.query import covered, exact, last

Q1 = Period(date(2026, 1, 1), date(2026, 4, 1))


def month(index: int) -> Period:
    return Period(date(2026, index, 1), date(2026, index + 1, 1))


MONTHS = [month(1), month(2), month(3)]


def covering(q: Period, cells: Chain[Period, float]) -> Effect[Maybe[float]]:
    """Value of the cell whose period contains ``q``."""
    node = yield from get(cells)
    while node is not None:
        if node.key < q:
            node = yield from get(node.tail)
        elif node.key.start <= q.start and q.end <= node.key.end:
            return (yield from get(node.value))
        else:
            return Na
    return Na


def revenue() -> tuple[
    Series[Period, float, Maybe[float]], Series[Period, Maybe[float], Maybe[float]]
]:
    price = Series.of(covering, [(Q1, 10.0)], name="Price")
    volume = Series.of(covered, list(zip(MONTHS, [100.0, 200.0, 300.0])), name="Volume")
    return volume, ops.mul(price, volume, merge_keys=period_union, name="Revenue")


def test_resample_aggregates_cells_where_the_source_looks_through():
    volume, looked_through = revenue()
    monthly = resample(looked_through, volume.walk(), covered, name="Monthly revenue")
    ctx = Context()

    # The op multiplies the quarterly answers: 10 * (100 + 200 + 300).
    assert ctx.get_at(looked_through, Q1) == 6_000.0
    two_months = Period(MONTHS[0].start, MONTHS[1].end)
    assert ctx.get_at(looked_through, two_months) == 3_000.0
    # Both agree here because price is flat; the reified series answers from
    # its own cells, so a key cutting a cell follows `covered`, not the sources.
    assert ctx.get_at(monthly, Q1) == 6_000.0
    assert ctx.get_at(monthly, two_months) == 3_000.0
    half_jan = Period(date(2026, 1, 1), date(2026, 1, 16))
    assert isna(ctx.get_at(monthly, half_jan))


def test_resample_sums_cell_products_rather_than_multiplying_aggregates():
    price = Series.of(covered, list(zip(MONTHS, [1.0, 2.0, 3.0])), name="Price")
    volume = Series.of(covered, list(zip(MONTHS, [100.0, 200.0, 300.0])), name="Volume")
    product = ops.mul(price, volume, merge_keys=period_union, name="Revenue")
    monthly = resample(product, product.walk(), covered, name="Monthly revenue")
    ctx = Context()

    assert ctx.get_at(product, Q1) == 6.0 * 600.0
    assert ctx.get_at(monthly, Q1) == 100.0 + 400.0 + 900.0


def test_resample_onto_coarser_keys_holds_source_answers():
    volume = Series.of(covered, list(zip(MONTHS, [100.0, 200.0, 300.0])), name="Volume")
    quarterly = resample(volume, [Q1], exact, name="Quarterly volume")
    ctx = Context()

    assert ctx.get_at(quarterly, Q1) == 600.0
    # Off the new keys the new query answers alone; it does not reach the source.
    assert isna(ctx.get_at(quarterly, MONTHS[0]))


def test_resample_onto_an_infinite_period_seq_in_several_contexts():
    volume = Series.of(covered, list(zip(MONTHS, [100.0, 200.0, 300.0])), name="Volume")
    half_months = Period.seq(date(2026, 1, 1), relativedelta(days=15))
    fine = resample(volume, half_months, exact, name="Fine volume")

    first = Period(date(2026, 1, 1), date(2026, 1, 16))
    third = Period(date(2026, 1, 31), date(2026, 2, 15))
    for _ in range(2):
        # The generator is drawn once; every context sees the same keys.
        ctx = Context()
        keys = ctx.get(Fn(lambda: keys_until(fine.walk(), third), name="keys"))
        assert keys[0] == first
        assert third in keys
        assert isna(ctx.get_at(fine, first))


def test_resample_onto_the_keys_of_another_series():
    volume = Series.of(covered, list(zip(MONTHS, [100.0, 200.0, 300.0])), name="Volume")
    budget = Series.of(exact, [(Q1, "approved")], name="Budget")
    quarterly = resample(volume, budget.walk(), exact, name="Quarterly volume")

    assert Context().get_at(quarterly, Q1) == 600.0


def test_resample_is_lazy_over_infinite_keys_and_never_forces_unread_cells():
    calls: list[date] = []
    d1, d2, d3 = date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)

    def level(key: date) -> Thunk[float]:
        def compute() -> float:
            calls.append(key)
            return float(key.month)

        return Thunk(compute)

    source = Series.of(last, [(d1, level(d1)), (d2, level(d2))], name="Stock")

    def days() -> Iterator[date]:
        day = d1.toordinal()
        while True:
            yield date.fromordinal(day)
            day += 1

    stock = resample(source, days(), exact, name="Daily stock")
    ctx = Context()

    stop = date(2026, 2, 3)
    keys = ctx.get(Fn(lambda: keys_until(stock.walk(), stop), name="keys"))
    assert keys[:3] == [d1, date(2026, 2, 1), date(2026, 2, 2)]
    assert calls == []
    assert ctx.get_at(stock, date(2026, 2, 15)) == 1.0
    assert calls == [d1]
    assert ctx.get_at(stock, d3) == 2.0
