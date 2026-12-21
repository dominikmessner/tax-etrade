"""
Evidence tracking for a single-year tax filing.

The Austrian moving average cost basis (Gleitender Durchschnittspreis) carried into
a tax year is built from every acquisition since the depot was last empty. A filing
for one year therefore needs two kinds of documents:

- **Primary evidence**: the documents behind the transactions of the filed year.
- **Supporting evidence**: the documents behind the earlier transactions that
  establish the opening average cost on 1 January of that year.

This module assigns a stable document number (Beleg-Nr.) to each document so the
tax report can cite it and the bundle can ship it under the same number.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..domain.models import EventType, ProcessedEvent

# by_path's default: any sheet of the workbook (None means "no sheet").
ANY_SHEET = object()

# Documents that hold many transactions (one row per transaction) rather than one.
TABULAR_SUFFIXES = {".xlsx", ".xls", ".csv"}


@dataclass
class EvidenceDocument:
    """A single source document referenced by the tax report."""

    number: str  # Beleg-Nr., e.g. "B-007"
    path: str  # path relative to the project root
    kind: str  # "RSU Release Confirmation", "ESPP Purchase History", ...
    first_date: date
    last_date: date
    event_count: int = 0
    is_primary: bool = False  # backs a transaction in the filed year
    is_supporting: bool = False  # backs an earlier transaction behind the opening cost
    references: list[str] = field(default_factory=list)  # row references used
    sheet: str | None = None  # worksheet name, for workbook sources
    rows: list[int] = field(default_factory=list)  # worksheet rows used, sorted
    primary_rows: list[int] = field(default_factory=list)  # rows belonging to the filed year

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def is_tabular(self) -> bool:
        return Path(self.path).suffix.lower() in TABULAR_SUFFIXES

    @property
    def exists(self) -> bool:
        return Path(self.path).exists()

    @property
    def date_range(self) -> str:
        if self.first_date == self.last_date:
            return self.first_date.isoformat()
        return f"{self.first_date.isoformat()} – {self.last_date.isoformat()}"

    @property
    def role(self) -> str:
        """Short role label. A workbook can hold rows of both kinds."""
        if self.is_primary and self.is_supporting:
            return "Primary+Supp."
        return "Primary" if self.is_primary else "Supporting"

    @property
    def role_long(self) -> str:
        """Role spelled out, for the report and the cover sheets."""
        if self.is_primary and self.is_supporting:
            return "Primary and supporting (holds rows of both kinds)"
        if self.is_primary:
            return "Primary evidence"
        return "Supporting evidence (opening cost basis)"


def _classify(path: str, sheet: str | None, event_type: EventType) -> str:
    """Describe a document by its location, sheet and the events it carries."""
    lowered = path.replace("\\", "/").lower()
    if "/rsu/" in lowered:
        return "RSU Release Confirmation"
    if "/options/" in lowered:
        return "Stock Option Exercise Confirmation"
    if "/espp/" in lowered and lowered.endswith(".pdf"):
        return "ESPP Purchase Confirmation"
    if "/espp/" in lowered:
        if event_type == EventType.VEST:
            return "RSU Release History (Benefit History)"
        return "ESPP Purchase History (Benefit History)"
    if "/orders/" in lowered:
        return "Sale Orders / Trade Confirmations"
    return f"{event_type.value} source document"


@dataclass
class EvidenceIndex:
    """
    All documents a single-year filing relies on, numbered for citation.

    Build it with :func:`build_evidence_index`, then look up a citation for a
    processed event with :meth:`citation_for`.
    """

    year: int
    documents: list[EvidenceDocument] = field(default_factory=list)
    opening_date: date | None = None  # first event date of the supporting chain
    missing: list[str] = field(default_factory=list)  # referenced but not on disk
    undocumented_events: int = 0  # events with no source document at all

    def by_path(self, path: str, sheet: object = ANY_SHEET) -> EvidenceDocument | None:
        """
        The document for ``path``. A workbook cited from several sheets is one
        document per sheet; pass ``sheet`` to pick one, matched exactly (None
        picks the document cited without a sheet). Without it the first is
        returned.
        """
        for doc in self.documents:
            if doc.path == path and (sheet is ANY_SHEET or doc.sheet == sheet):
                return doc
        return None

    def number_for(self, event_or_path: "ProcessedEvent | str | None") -> str:
        """Beleg-Nr. for an event's document, or "" if it has none."""
        sheet: object = ANY_SHEET
        path = event_or_path
        if isinstance(event_or_path, ProcessedEvent):
            sources = event_or_path.event.evidence
            if not sources:
                return ""
            path = sources.preferred.document
            sheet = sources.preferred.sheet
        if not path:
            return ""
        doc = self.by_path(str(path), sheet)
        return doc.number if doc else ""

    def citation_for(self, processed: ProcessedEvent) -> str:
        """Full citation for the report, e.g. "B-012" or "B-036, row 7"."""
        sources = processed.event.evidence
        if not sources:
            return "—"
        source = sources.preferred
        doc = self.by_path(source.document, source.sheet)
        if doc is None:
            return "—"
        if doc.is_tabular and source.reference:
            return f"{doc.number}, {source.reference}"
        return doc.number

    @property
    def primary(self) -> list[EvidenceDocument]:
        """Documents backing a transaction of the filed year."""
        return [d for d in self.documents if d.is_primary]

    @property
    def supporting(self) -> list[EvidenceDocument]:
        """Documents backing an earlier transaction behind the opening cost basis.

        A workbook can appear in both lists, since its rows span several years.
        """
        return [d for d in self.documents if d.is_supporting]

    @property
    def both_roles(self) -> list[EvidenceDocument]:
        """Documents that serve both roles - workbooks spanning several years."""
        return [d for d in self.documents if d.is_primary and d.is_supporting]


def relevant_events(
    processed_events: Sequence[ProcessedEvent], year: int
) -> tuple[list[ProcessedEvent], list[ProcessedEvent]]:
    """
    Split the ledger into the events of ``year`` and the earlier events that
    still matter for it.

    Earlier events matter back to the last point where the depot was empty:
    once the position hits zero the average cost resets, so nothing before that
    influences the filed year.
    """
    in_year = [pe for pe in processed_events if pe.event.event_date.year == year]

    before = [pe for pe in processed_events if pe.event.event_date.year < year]
    # Walk back to the last moment the depot was empty - everything after it
    # contributes to the opening average cost.
    start = 0
    for i, pe in enumerate(before):
        if pe.total_shares_after == Decimal("0"):
            start = i + 1
    return before[start:], in_year


def build_evidence_index(
    processed_events: Sequence[ProcessedEvent], year: int, start_number: int = 1
) -> EvidenceIndex:
    """
    Collect and number every document the ``year`` filing relies on.

    Documents are numbered chronologically by their earliest transaction, so the
    Beleg-Nr. order matches the order of the ledger. Tabular sources (the ESPP
    and orders workbooks) are numbered last because they span many dates.
    """
    supporting_events, year_events = relevant_events(processed_events, year)
    return index_transactions(supporting_events, year_events, year, start_number)


def index_transactions(
    supporting_events: Sequence[ProcessedEvent],
    year_events: Sequence[ProcessedEvent],
    year: int,
    start_number: int = 1,
) -> EvidenceIndex:
    index = EvidenceIndex(year=year)
    if supporting_events:
        index.opening_date = supporting_events[0].event.event_date

    # Gather documents, remembering whether they back a transaction in the filed year.
    # A workbook cited from two sheets (ESPP purchases and RSU releases) is two
    # documents, each with its own rows and extract.
    collected: dict[tuple[str, str | None], EvidenceDocument] = {}
    for processed, is_primary in [(pe, False) for pe in supporting_events] + [
        (pe, True) for pe in year_events
    ]:
        event = processed.event
        sources = event.evidence
        if not sources:
            index.undocumented_events += 1
            continue
        source = sources.preferred
        path = source.document
        key = (path, source.sheet)
        doc = collected.get(key)
        if doc is None:
            doc = EvidenceDocument(
                number="",
                path=path,
                kind=_classify(path, source.sheet, event.event_type),
                sheet=source.sheet,
                first_date=event.event_date,
                last_date=event.event_date,
            )
            collected[key] = doc
        doc.first_date = min(doc.first_date, event.event_date)
        doc.last_date = max(doc.last_date, event.event_date)
        doc.event_count += 1
        doc.is_primary = doc.is_primary or is_primary
        doc.is_supporting = doc.is_supporting or not is_primary
        if source.reference and source.reference not in doc.references:
            doc.references.append(source.reference)
        for row in source.rows:
            if row not in doc.rows:
                doc.rows.append(row)
            if is_primary and row not in doc.primary_rows:
                doc.primary_rows.append(row)

    # Single-transaction documents first (chronologically), workbooks last.
    single = sorted(
        (d for d in collected.values() if not d.is_tabular),
        key=lambda d: (d.first_date, d.name),
    )
    tabular = sorted(
        (d for d in collected.values() if d.is_tabular),
        key=lambda d: (d.first_date, d.name, d.sheet or ""),
    )

    for offset, doc in enumerate(single + tabular, start=start_number):
        doc.number = f"B-{offset:03d}"
        doc.rows.sort()
        doc.primary_rows.sort()
        if not doc.exists and doc.path not in index.missing:
            index.missing.append(doc.path)

    index.documents = single + tabular
    return index
