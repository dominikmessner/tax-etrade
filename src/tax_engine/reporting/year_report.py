from dataclasses import dataclass

from ..domain.calculator import CalculationResult
from ..domain.models import ProcessedEvent, TaxEngineState, YearlyTaxSummary
from ..evidence.index import EvidenceIndex, index_transactions, relevant_events


@dataclass(frozen=True)
class TaxYearReport:
    """A single filing, or the complete ledger when no year was requested."""

    year: int | None
    opening: TaxEngineState
    closing: TaxEngineState
    transactions: tuple[ProcessedEvent, ...]
    supporting_transactions: tuple[ProcessedEvent, ...]
    summaries: tuple[YearlyTaxSummary, ...]
    evidence: EvidenceIndex | None
    notice: str = ""


def build_year_report(
    result: CalculationResult,
    year: int | None,
    evidence: EvidenceIndex | None = None,
    *,
    with_evidence: bool = False,
    notice: str = "",
) -> TaxYearReport:
    if evidence is not None and evidence.year != year:
        raise ValueError("Evidence must cover the requested tax year")
    if year is None:
        return TaxYearReport(
            None,
            TaxEngineState(),
            result.position_at_end(),
            result.transactions,
            (),
            result.summaries,
            None,
            notice,
        )
    supporting, transactions = relevant_events(result.transactions, year)
    if with_evidence and evidence is None:
        evidence = index_transactions(supporting, transactions, year)
    return TaxYearReport(
        year,
        result.position_at_end(year - 1),
        result.position_at_end(year),
        tuple(transactions),
        tuple(supporting),
        tuple(s for s in result.summaries if s.year == year),
        evidence,
        notice,
    )
