"""
Data models for the Austrian Tax Engine.

Contains all dataclasses and enums used throughout the application.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from pathlib import Path

from .tax_rules import MONEY_PRECISION, RULES


class InputDataError(ValueError):
    """A downloaded file contains a transaction that cannot be used as-is."""


class LazyFxRateWarning(UserWarning):
    """Compatibility name. Missing rates now raise InputDataError."""


class EventType(Enum):
    """Types of stock events."""

    VEST = "VEST"  # RSU vesting - treated as acquisition at market price
    BUY = "BUY"  # ESPP purchase
    SELL = "SELL"  # Manual sell or sell-to-cover
    EXERCISE = "EXERCISE"  # Stock option exercise - cost basis = FMV at exercise


@dataclass(frozen=True)
class SourceReference:
    document: str
    sheet: str | None = None
    rows: tuple[int, ...] = ()
    reference: str = ""


@dataclass(frozen=True)
class TransactionEvidence:
    original: SourceReference
    confirmation: SourceReference | None = None

    @property
    def preferred(self) -> SourceReference:
        return self.confirmation or self.original


@dataclass
class StockEvent:
    """
    Represents a single stock event (vest, buy, or sell).

    Attributes:
        event_date: The date of the event
        event_type: VEST, BUY, or SELL
        shares: Number of shares (positive for buys/vests, positive for sells too)
        price_usd: Price per share in USD
        fx_rate: USD to EUR exchange rate on that day (required before calculation)
        notes: Optional notes for the transaction
        source_document: Preferred citation. The original file and rows remain
            available through evidence.original when a PDF replaces a workbook citation.
        source_reference: Where inside that file the event comes from, e.g.
            "Sheet 'ESPP', row 12". Empty for single-event documents like RSU PDFs.
    """

    event_date: date
    event_type: EventType
    shares: Decimal
    price_usd: Decimal
    fx_rate: Decimal | None = None
    notes: str = ""
    source_document: str | None = None
    source_reference: str = ""
    source_sheet: str | None = None  # worksheet name, for workbook sources
    source_row: int | None = None  # 1-based worksheet row, for workbook sources
    # Further worksheet rows the event is read from, e.g. the tax row holding an
    # RSU release's taxable gain next to its vest schedule row.
    source_extra_rows: tuple[int, ...] = ()
    symbol: str | None = None
    _original: SourceReference | None = field(default=None, repr=False, kw_only=True)

    @property
    def evidence(self) -> TransactionEvidence | None:
        if not self.source_document:
            return None
        rows = (() if self.source_row is None else (self.source_row,)) + self.source_extra_rows
        current = SourceReference(
            self.source_document, self.source_sheet, rows, self.source_reference
        )
        return (
            TransactionEvidence(self._original, current)
            if self._original
            else TransactionEvidence(current)
        )

    def attach_confirmation(self, document: str, reference: str) -> None:
        evidence = self.evidence
        if evidence is None or evidence.confirmation:
            raise ValueError("Expected an unconfirmed source")
        self._original = evidence.original
        self.source_document = document
        self.source_reference = reference
        self.source_sheet = self.source_row = None
        self.source_extra_rows = ()

    def set_resolved_fx_rate(self, rate: Decimal) -> None:
        if not rate.is_finite() or rate <= 0:
            raise InputDataError(f"Invalid FX rate for {self.event_date}: {rate}")
        self.fx_rate = rate

    @property
    def resolved_fx_rate(self) -> Decimal:
        if self.fx_rate is None:
            raise InputDataError(
                f"Missing FX rate for {self.event_date}; call resolve_fx_rates first"
            )
        return self.fx_rate

    @property
    def price_eur(self) -> Decimal:
        """Calculate the price per share in EUR."""
        return (self.price_usd * self.resolved_fx_rate).quantize(MONEY_PRECISION, RULES.rounding)

    @property
    def total_value_eur(self) -> Decimal:
        """Calculate total transaction value in EUR."""
        return (self.shares * self.price_eur).quantize(MONEY_PRECISION, RULES.rounding)

    @property
    def source_citation(self) -> str:
        """Human readable pointer to the underlying document, e.g. for the report."""
        if not self.source_document:
            return ""
        name = Path(self.source_document.replace("\\", "/")).name
        if self.source_reference:
            return f"{name} ({self.source_reference})"
        return name

    def __post_init__(self) -> None:
        """Convert numeric fields to Decimal if needed and validate."""
        # Do not use object.__setattr__ on a non-frozen dataclass.
        if not isinstance(self.shares, Decimal):
            self.shares = Decimal(str(self.shares))
        if not isinstance(self.price_usd, Decimal):
            self.price_usd = Decimal(str(self.price_usd))
        if self.fx_rate is not None and not isinstance(self.fx_rate, Decimal):
            self.fx_rate = Decimal(str(self.fx_rate))

        # Validate: shares and price must be finite and positive. NaN is a valid
        # Decimal literal (e.g. from an empty spreadsheet cell) but ordering
        # comparisons against it raise an opaque InvalidOperation, so reject it
        # explicitly with a readable message.
        for name, value in (("Shares", self.shares), ("Price", self.price_usd)):
            if not value.is_finite():
                raise ValueError(f"{name} must be a finite number, got {value}")
            if value <= 0:
                raise ValueError(f"{name} must be positive, got {value}")
        if self.fx_rate is not None:
            if not self.fx_rate.is_finite():
                raise ValueError(f"FX rate must be a finite number, got {self.fx_rate}")
            if self.fx_rate <= 0:
                raise ValueError(f"FX rate must be positive, got {self.fx_rate}")


@dataclass
class ProcessedEvent:
    """
    Result of processing a stock event through the tax engine.

    Contains the original event plus calculated values.
    """

    event: StockEvent
    total_shares_after: Decimal
    avg_cost_eur_after: Decimal
    realized_gain_loss: Decimal = Decimal("0")
    cost_change_eur: Decimal = Decimal("0")
    total_portfolio_cost_eur: Decimal = Decimal("0")
    # Average cost per share in force when this event was applied. For a SELL
    # this is the basis used to compute realized_gain_loss.
    avg_cost_eur_before: Decimal = Decimal("0")


@dataclass
class YearlyTaxSummary:
    """Tax summary for a single year."""

    year: int
    total_gains: Decimal = Decimal("0")
    total_losses: Decimal = Decimal("0")

    @property
    def net_gain_loss(self) -> Decimal:
        """Net gain/loss for the year (losses can offset gains within same year)."""
        return self.total_gains + self.total_losses

    @property
    def taxable_gain(self) -> Decimal:
        """
        Taxable gain after offsetting losses.
        In Austria, losses can offset gains within the same year,
        but cannot be carried forward to future years.
        """
        return max(Decimal("0"), self.net_gain_loss)

    @property
    def kest_due(self) -> Decimal:
        """
        KESt (Kapitalertragsteuer) due at 27.5% rate.
        """
        return (self.taxable_gain * RULES.kest_rate).quantize(RULES.tax_precision, RULES.rounding)


@dataclass
class TaxEngineState:
    """
    Current state of the tax engine.

    Tracks the portfolio position and moving average cost basis.
    """

    total_shares: Decimal = Decimal("0")
    avg_cost_eur: Decimal = Decimal("0")
    total_portfolio_cost_eur: Decimal = Decimal("0")

    def clone(self) -> "TaxEngineState":
        """Create a copy of the current state."""
        return TaxEngineState(
            total_shares=self.total_shares,
            avg_cost_eur=self.avg_cost_eur,
            total_portfolio_cost_eur=self.total_portfolio_cost_eur,
        )
