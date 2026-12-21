"""
Austrian Tax Engine for E-Trade RSUs and ESPP

A tax calculation engine implementing the Austrian moving average cost basis method
(Gleitender Durchschnittspreis) for stocks acquired through RSU vesting and ESPP purchases.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from .domain.calculator import CalculationResult, calculate
from .models import (
    EventType,
    LazyFxRateWarning,
    ProcessedEvent,
    StockEvent,
    TaxEngineState,
    YearlyTaxSummary,
)
from .sample_data import create_sample_events_with_ecb_rates, create_sample_events_with_manual_fx
from .tax_engine import TaxEngine, event_sort_key

if TYPE_CHECKING:
    from .bundle import BundleResult as BundleResult
    from .bundle import build_bundle as build_bundle
    from .ecb_rates import ECBRateFetcher as ECBRateFetcher
    from .ecb_rates import prefetch_ecb_rates as prefetch_ecb_rates
    from .ecb_rates import resolve_fx_rates as resolve_fx_rates
    from .evidence import EvidenceDocument as EvidenceDocument
    from .evidence import EvidenceIndex as EvidenceIndex
    from .evidence import build_evidence_index as build_evidence_index
    from .evidence import relevant_events as relevant_events
    from .loaders import load_all_events as load_all_events
    from .loaders import load_espp_events_from_excel as load_espp_events_from_excel
    from .loaders import load_options_stock_events as load_options_stock_events
    from .loaders import load_orders_from_excel as load_orders_from_excel
    from .options_parser import load_options_events as load_options_events
    from .rsu_parser import load_rsu_events as load_rsu_events

_OPTIONAL_EXPORTS = {
    "BundleResult": "bundle",
    "build_bundle": "bundle",
    "ECBRateFetcher": "ecb_rates",
    "prefetch_ecb_rates": "ecb_rates",
    "EvidenceDocument": "evidence",
    "EvidenceIndex": "evidence",
    "build_evidence_index": "evidence",
    "relevant_events": "evidence",
    "load_all_events": "loaders",
    "load_espp_events_from_excel": "loaders",
    "load_options_stock_events": "loaders",
    "load_orders_from_excel": "loaders",
    "load_options_events": "options_parser",
    "load_rsu_events": "rsu_parser",
    "resolve_fx_rates": "ecb_rates",
}


def __getattr__(name: str) -> Any:
    # Importing the calculator must not load spreadsheet, browser or network clients.
    if name not in _OPTIONAL_EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(f".{_OPTIONAL_EXPORTS[name]}", __name__), name)
    globals()[name] = value
    return value


__version__ = "0.1.0"

__all__ = [
    "calculate",
    "CalculationResult",
    "resolve_fx_rates",
    "EventType",
    "LazyFxRateWarning",
    "StockEvent",
    "ProcessedEvent",
    "YearlyTaxSummary",
    "TaxEngineState",
    "ECBRateFetcher",
    "prefetch_ecb_rates",
    "TaxEngine",
    "event_sort_key",
    "create_sample_events_with_manual_fx",
    "create_sample_events_with_ecb_rates",
    "load_all_events",
    "load_espp_events_from_excel",
    "load_orders_from_excel",
    "load_options_stock_events",
    "load_rsu_events",
    "load_options_events",
    "EvidenceDocument",
    "EvidenceIndex",
    "build_evidence_index",
    "relevant_events",
    "BundleResult",
    "build_bundle",
]
