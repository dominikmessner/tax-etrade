"""Compatibility exports for the domain types."""

from .domain.models import (
    EventType,
    InputDataError,
    LazyFxRateWarning,
    ProcessedEvent,
    SourceReference,
    StockEvent,
    TaxEngineState,
    TransactionEvidence,
    YearlyTaxSummary,
)
from .domain.tax_rules import MONEY_PRECISION

__all__ = [
    "EventType",
    "InputDataError",
    "LazyFxRateWarning",
    "StockEvent",
    "ProcessedEvent",
    "YearlyTaxSummary",
    "TaxEngineState",
    "SourceReference",
    "TransactionEvidence",
    "MONEY_PRECISION",
]
