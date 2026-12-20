"""
Austrian Tax Engine Core Logic.

Implements the moving average cost basis method (Gleitender Durchschnittspreis)
required by Austrian tax law for calculating capital gains on stocks.
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from .models import (
    EventType,
    InputDataError,
    ProcessedEvent,
    StockEvent,
    TaxEngineState,
    YearlyTaxSummary,
)
from .tax_rules import MONEY_PRECISION, RULES

# Same-day ordering: acquisitions must be applied before sales so that a
# sell-to-cover on vest day has inventory to sell from.
_EVENT_TYPE_PRIORITY: dict[EventType, int] = {
    EventType.VEST: 0,
    EventType.BUY: 1,
    EventType.EXERCISE: 1,
    EventType.SELL: 2,
}

# Share counts from RSU confirmations carry four decimals, so a residual
# position smaller than this is rounding noise rather than a real holding.
_ZERO_POSITION_THRESHOLD = RULES.share_precision


def event_sort_key(event: StockEvent) -> tuple[date, int]:
    """Sort key placing events in chronological order, acquisitions before sales."""
    return (event.event_date, _EVENT_TYPE_PRIORITY[event.event_type])


class Calculator:
    """
    Austrian Tax Engine using Moving Average Cost Basis.

    Implements the Gleitender Durchschnittspreis method required by
    Austrian tax law (Finanzamt) for calculating capital gains on stocks.

    Rules implemented:
    - Rule A: Moving average recalculated on every acquisition (VEST/BUY)
    - Rule B: Selling doesn't change the average cost, only reduces quantity
    - Rule C: Cannot sell more shares than currently held (depot check)
    """

    def __init__(self) -> None:
        self.symbol: str | None = None
        self.state = TaxEngineState()
        self.processed_events: list[ProcessedEvent] = []
        self.yearly_summaries: dict[int, YearlyTaxSummary] = {}

    def reset(self) -> None:
        """Reset the engine to initial state."""
        self.symbol = None
        self.state = TaxEngineState()
        self.processed_events = []
        self.yearly_summaries = {}

    def _sort_events(self, events: list[StockEvent]) -> list[StockEvent]:
        """
        Sort events by date, with acquisitions before sells on same day.

        This is critical for correct processing - if a VEST and SELL happen
        on the same day (common with sell-to-cover), the VEST must be
        processed first.
        """
        return sorted(events, key=event_sort_key)

    def _process_acquisition(self, event: StockEvent) -> ProcessedEvent:
        """
        Process a BUY, VEST or EXERCISE event.

        Updates the moving average cost basis using the formula:
        new_avg = (old_shares * old_avg + new_cost) / (old_shares + new_shares)

        Gains are computed from the rounded average, so ``total_portfolio_cost_eur``
        can differ from shares x average by a fraction of a cent.
        """
        avg_before = self.state.avg_cost_eur
        new_cost_eur = event.total_value_eur
        new_shares = event.shares

        new_total_cost = self.state.total_shares * avg_before + new_cost_eur
        new_total_shares = self.state.total_shares + new_shares

        if new_total_shares > 0:
            new_avg_cost = (new_total_cost / new_total_shares).quantize(
                MONEY_PRECISION, RULES.rounding
            )
        else:
            new_avg_cost = Decimal("0")

        self.state.total_shares = new_total_shares
        self.state.avg_cost_eur = new_avg_cost
        self.state.total_portfolio_cost_eur = new_total_cost.quantize(
            MONEY_PRECISION, RULES.rounding
        )

        return ProcessedEvent(
            event=event,
            total_shares_after=self.state.total_shares,
            avg_cost_eur_after=self.state.avg_cost_eur,
            realized_gain_loss=Decimal("0"),
            cost_change_eur=new_cost_eur,
            total_portfolio_cost_eur=self.state.total_portfolio_cost_eur,
            avg_cost_eur_before=avg_before,
        )

    def _process_sell(self, event: StockEvent) -> ProcessedEvent:
        """
        Process a SELL event.

        The average cost stays the same (Rule B).
        Calculates realized gain/loss = (sell_price - avg_cost) * shares
        """
        shares_sold = event.shares
        avg_before = self.state.avg_cost_eur

        # Rule C: Depot check - cannot sell more than we have
        if shares_sold > self.state.total_shares:
            raise ValueError(
                f"Cannot sell {shares_sold} shares on {event.event_date}. "
                f"Only {self.state.total_shares} shares held. "
                f"Check for timing issues with sell-to-cover transactions."
            )

        # Calculate realized gain/loss
        sell_price_eur = event.price_eur
        gain_loss = ((sell_price_eur - avg_before) * shares_sold).quantize(
            MONEY_PRECISION, RULES.rounding
        )

        # Cost basis removed from portfolio
        cost_removed = (avg_before * shares_sold).quantize(MONEY_PRECISION, RULES.rounding)

        # Update state (avg_cost stays the same per Rule B)
        self.state.total_shares -= shares_sold
        self.state.total_portfolio_cost_eur -= cost_removed

        if self.state.total_shares < _ZERO_POSITION_THRESHOLD:
            self.state.total_shares = Decimal("0")
            self.state.avg_cost_eur = Decimal("0")
            self.state.total_portfolio_cost_eur = Decimal("0")

        return ProcessedEvent(
            event=event,
            total_shares_after=self.state.total_shares,
            avg_cost_eur_after=self.state.avg_cost_eur,
            realized_gain_loss=gain_loss,
            cost_change_eur=-cost_removed,
            total_portfolio_cost_eur=self.state.total_portfolio_cost_eur,
            avg_cost_eur_before=avg_before,
        )

    def process_event(self, event: StockEvent) -> ProcessedEvent:
        """Process a single stock event."""
        symbol = (event.symbol or "").strip().upper()
        if self.symbol and symbol and self.symbol != symbol:
            raise InputDataError(
                f"Mixed securities: {self.symbol} and {symbol}. Calculate each separately."
            )
        if event.event_type in (EventType.VEST, EventType.BUY, EventType.EXERCISE):
            result = self._process_acquisition(event)
        elif event.event_type == EventType.SELL:
            result = self._process_sell(event)
        else:
            raise ValueError(f"Unknown event type: {event.event_type}")

        # Track for yearly summary
        year = event.event_date.year
        summary = self.yearly_summaries.setdefault(year, YearlyTaxSummary(year=year))

        if result.realized_gain_loss > 0:
            summary.total_gains += result.realized_gain_loss
        elif result.realized_gain_loss < 0:
            summary.total_losses += result.realized_gain_loss

        self.symbol = self.symbol or symbol or None
        self.processed_events.append(result)
        return result

    def process_all(self, events: list[StockEvent]) -> list[ProcessedEvent]:
        """
        Process all events in chronological order.

        Sorts events by date (acquisitions before sells on same day),
        then processes each one sequentially.
        """
        self.reset()
        sorted_events = self._sort_events(events)

        for event in sorted_events:
            self.process_event(event)

        return self.processed_events

    def get_yearly_summary(self, year: int) -> YearlyTaxSummary | None:
        """Get the tax summary for a specific year."""
        return self.yearly_summaries.get(year)

    def get_all_yearly_summaries(self) -> list[YearlyTaxSummary]:
        """Get all yearly tax summaries, sorted by year."""
        return sorted(self.yearly_summaries.values(), key=lambda s: s.year)

    def result(self) -> "CalculationResult":
        return CalculationResult(
            tuple(self.processed_events), tuple(replace(s) for s in self.get_all_yearly_summaries())
        )

    def calculate(self, events: list[StockEvent]) -> "CalculationResult":
        self.process_all([replace(event, fx_rate=event.resolved_fx_rate) for event in events])
        return self.result()

    def get_opening_position(self, year: int) -> TaxEngineState:
        return self.result().position_at_end(year - 1)

    def get_closing_position(self, year: int) -> TaxEngineState:
        return self.result().position_at_end(year)


@dataclass(frozen=True)
class CalculationResult:
    transactions: tuple[ProcessedEvent, ...]
    summaries: tuple[YearlyTaxSummary, ...]

    def position_at_end(self, year: int | None = None) -> TaxEngineState:
        for pe in reversed(self.transactions):
            if year is None or pe.event.event_date.year <= year:
                return TaxEngineState(
                    pe.total_shares_after, pe.avg_cost_eur_after, pe.total_portfolio_cost_eur
                )
        return TaxEngineState()


def calculate(events: list[StockEvent]) -> CalculationResult:
    return Calculator().calculate(events)
