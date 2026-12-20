"""
Property-based tests for the moving average engine.

The example tests and the sample-data golden test pin specific numbers. These
tests generate random but valid transaction histories and check the rules that
must hold for every history, not just the ones written down by hand.
"""

import random
from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from tax_engine import TaxEngine
from tax_engine.models import EventType, StockEvent

SHARE_STEP = Decimal("0.0001")
# Each rounding of a per-share amount to 4 decimals moves it by at most this.
HALF_UNIT = Decimal("0.00005")

ACQUISITION_TYPES = (EventType.VEST, EventType.BUY, EventType.EXERCISE)

shares_st = st.integers(min_value=1, max_value=5_000_000).map(lambda n: Decimal(n) * SHARE_STEP)
price_st = st.integers(min_value=1, max_value=200_000).map(lambda n: Decimal(n) / 100)
fx_st = st.integers(min_value=5_000, max_value=15_000).map(lambda n: Decimal(n) / 10_000)


@st.composite
def histories(draw, min_size=1, max_size=40, close_at_end=False, distinct_dates=False):
    """A chronologically ordered, always-valid list of events.

    Sells are drawn as a fraction of the shares held at that point, so the
    depot check (Rule C) never trips on a valid history.
    """
    n = draw(st.integers(min_value=min_size, max_value=max_size))
    day = date(2018, 1, 1)
    held = Decimal("0")
    events: list[StockEvent] = []
    sold_today = False

    for _ in range(n):
        # The engine moves same-day acquisitions ahead of sales, so a sale ends
        # the day here too; otherwise the generator's running count would not
        # match the order the engine processes in.
        min_gap = 1 if distinct_dates or sold_today else 0
        gap = draw(st.integers(min_value=min_gap, max_value=200))
        day += timedelta(days=gap)
        sold_today = False
        price, fx = draw(price_st), draw(fx_st)

        if held > 0 and draw(st.booleans()):
            if draw(st.integers(0, 3)) == 0:
                qty = held
            else:
                frac = draw(st.integers(1, 9999)) / Decimal(10_000)
                qty = max(SHARE_STEP, (held * frac).quantize(SHARE_STEP, ROUND_DOWN))
            events.append(StockEvent(day, EventType.SELL, qty, price, fx))
            held -= qty
            sold_today = True
        else:
            kind = draw(st.sampled_from(ACQUISITION_TYPES))
            qty = draw(shares_st)
            events.append(StockEvent(day, kind, qty, price, fx))
            held += qty

    if close_at_end and held > 0:
        day += timedelta(days=1)
        events.append(StockEvent(day, EventType.SELL, held, draw(price_st), draw(fx_st)))

    return events


def run(events: list[StockEvent]) -> TaxEngine:
    engine = TaxEngine()
    engine.process_all(events)
    return engine


def test_a_residual_of_one_share_step_is_kept():
    """Four-decimal share counts are real holdings, not rounding noise."""
    day = date(2024, 1, 1)
    engine = run(
        [
            StockEvent(day, EventType.VEST, Decimal("10.0001"), Decimal("50"), Decimal("0.9")),
            StockEvent(day, EventType.SELL, Decimal("10"), Decimal("60"), Decimal("0.9")),
        ]
    )
    assert engine.state.total_shares == SHARE_STEP


@settings(max_examples=300)
@given(histories())
def test_share_count_matches_the_ledger(events):
    """Shares held always equal acquired minus sold, and never go negative."""
    engine = run(events)
    held = Decimal("0")
    for pe in engine.processed_events:
        sign = -1 if pe.event.event_type == EventType.SELL else 1
        held += sign * pe.event.shares
        assert pe.total_shares_after == held
        assert pe.total_shares_after >= 0


@settings(max_examples=300)
@given(histories())
def test_selling_never_changes_the_average(events):
    """Rule B: a sale reduces quantity only; the average is untouched unless the position closes."""
    engine = run(events)
    for pe in engine.processed_events:
        if pe.event.event_type != EventType.SELL:
            continue
        if pe.total_shares_after == 0:
            assert pe.avg_cost_eur_after == 0
        else:
            assert pe.avg_cost_eur_after == pe.avg_cost_eur_before


@settings(max_examples=300)
@given(histories())
def test_average_stays_within_the_prices_paid(events):
    """The moving average lies between the cheapest and dearest acquisition since the position was last empty."""
    engine = run(events)
    lo = hi = Decimal("0")
    acquisitions = 0
    for pe in engine.processed_events:
        if pe.event.event_type in ACQUISITION_TYPES:
            p = pe.event.price_eur
            lo, hi = (p, p) if acquisitions == 0 else (min(lo, p), max(hi, p))
            acquisitions += 1
        if pe.total_shares_after == 0:
            acquisitions = 0
            continue
        # Each acquisition rounds the lot value (off by up to half a unit in
        # total, so more per share on tiny positions) and the new average.
        slack = acquisitions * (HALF_UNIT + HALF_UNIT / pe.total_shares_after)
        assert lo - slack <= pe.avg_cost_eur_after <= hi + slack


@settings(max_examples=300)
@given(histories(close_at_end=True))
def test_gains_add_up_to_proceeds_minus_cost(events):
    """Conservation: once everything is sold, total realised gain is proceeds minus cost.

    The only slack allowed is the 4-decimal rounding of the average after each
    acquisition (at most half a unit per share held) and of each sale's gain.
    """
    engine = run(events)
    proceeds = cost = realised = tolerance = Decimal("0")
    for pe in engine.processed_events:
        e = pe.event
        if e.event_type == EventType.SELL:
            proceeds += e.price_eur * e.shares
            tolerance += HALF_UNIT
        else:
            cost += e.total_value_eur
            tolerance += HALF_UNIT * pe.total_shares_after + HALF_UNIT
        realised += pe.realized_gain_loss

    assert engine.state.total_shares == 0
    assert abs(realised - (proceeds - cost)) <= tolerance


@settings(max_examples=300)
@given(histories())
def test_yearly_summaries_account_for_every_sale(events):
    """Each year's gains and losses are exactly that year's realised results, split by sign."""
    engine = run(events)
    by_year: dict[int, list[Decimal]] = {}
    for pe in engine.processed_events:
        by_year.setdefault(pe.event.event_date.year, []).append(pe.realized_gain_loss)

    assert {s.year for s in engine.get_all_yearly_summaries()} == set(by_year)
    for s in engine.get_all_yearly_summaries():
        results = by_year[s.year]
        assert s.total_gains == sum((r for r in results if r > 0), Decimal("0"))
        assert s.total_losses == sum((r for r in results if r < 0), Decimal("0"))
        assert s.total_gains >= 0 >= s.total_losses
        assert s.taxable_gain == max(Decimal("0"), s.net_gain_loss)
        assert s.kest_due == (s.taxable_gain * Decimal("0.275")).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )


@settings(max_examples=200)
@given(histories())
def test_each_year_opens_where_the_previous_one_closed(events):
    engine = run(events)
    years = range(events[0].event_date.year, events[-1].event_date.year + 1)
    for y in years:
        assert engine.get_closing_position(y) == engine.get_opening_position(y + 1)


@settings(max_examples=200)
@given(histories(distinct_dates=True), st.randoms(use_true_random=False))
def test_input_order_does_not_matter(events, rnd: random.Random):
    """The engine sorts by date itself, so a shuffled input gives the same ledger."""
    expected = run(events)
    shuffled = list(events)
    rnd.shuffle(shuffled)
    actual = run(shuffled)

    assert actual.state == expected.state
    assert [pe.realized_gain_loss for pe in actual.processed_events] == [
        pe.realized_gain_loss for pe in expected.processed_events
    ]


@settings(max_examples=300)
@given(histories(), price_st, fx_st, st.integers(1, 9999))
def test_splitting_a_sale_gives_the_same_gain(events, price, fx, split):
    """Selling in two lots on the same day realises the same gain as one sale, up to rounding."""
    engine = run(events)
    held = engine.state.total_shares
    if held < 2 * SHARE_STEP:
        return
    day = events[-1].event_date + timedelta(days=1)
    first = max(SHARE_STEP, (held * split / Decimal(10_000)).quantize(SHARE_STEP, ROUND_DOWN))
    if first >= held:
        return

    whole = run(events + [StockEvent(day, EventType.SELL, held, price, fx)])
    parts = run(
        events
        + [
            StockEvent(day, EventType.SELL, first, price, fx),
            StockEvent(day, EventType.SELL, held - first, price, fx),
        ]
    )

    gain_whole = whole.processed_events[-1].realized_gain_loss
    gain_parts = sum((pe.realized_gain_loss for pe in parts.processed_events[-2:]), Decimal("0"))
    assert abs(gain_whole - gain_parts) <= 2 * HALF_UNIT
    assert whole.state == parts.state
