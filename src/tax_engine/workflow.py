"""Shared calculation and preview stages for the CLI and local wizard."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .domain.calculator import CalculationResult, calculate
from .evidence.confirmations import attach_confirmations
from .integrations.ecb_rates import RateProvider, resolve_fx_rates
from .loaders import load_all_events
from .models import StockEvent


class NoYearData(ValueError):
    def __init__(self, available_years: tuple[int, ...]) -> None:
        super().__init__("No data for the selected tax year")
        self.available_years = available_years


class RateResolutionError(ValueError):
    pass


@dataclass(frozen=True)
class YearInputs:
    events: list[StockEvent]
    available_years: tuple[int, ...]
    excluded: int


def load_inputs(
    input_dir: Path, year: int | None, *, require_readable_options: bool = False
) -> list[StockEvent]:
    events = load_all_events(
        input_dir, required_options_through_year=year if require_readable_options else None
    )
    if year is not None:
        attach_confirmations(events, input_dir)
    return events


def select_year(
    events: list[StockEvent], year: int | None, *, through: date | None = None
) -> YearInputs:
    selected = [
        event
        for event in events
        if (year is None or event.event_date.year <= year)
        and (through is None or event.event_date <= through)
    ]
    return YearInputs(
        selected,
        tuple(sorted({event.event_date.year for event in events})),
        len(events) - len(selected),
    )


def calculate_year(
    inputs: YearInputs, year: int | None, rate_provider: RateProvider | None = None
) -> CalculationResult:
    try:
        events = resolve_fx_rates(inputs.events, rate_provider)
    except (ValueError, RuntimeError) as exc:
        raise RateResolutionError(str(exc)) from exc
    result = calculate(events)
    if year is not None and not any(summary.year == year for summary in result.summaries):
        raise NoYearData(inputs.available_years)
    return result
