"""
Confirmation PDFs as evidence for RSU releases and ESPP purchases.

The tax calculation reads RSU releases and ESPP purchases from the Benefit
History workbook. E-Trade also issues one confirmation PDF per release or
purchase; it is the stronger document to hand to the Finanzamt, so when a
matching PDF is on disk the event cites it instead of the workbook row.

PDFs are matched by date, share count and market value per share, so a PDF
can only stand in for an event whose numbers it confirms. Downloading them is
optional: after the calculation, ``offer_confirmation_download`` asks whether
to fetch the ones a single-year bundle relies on.
"""

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path

import pdfplumber

from ..domain.models import EventType, ProcessedEvent, StockEvent
from ..ingestion.rsu_parser import parse_rsu_pdf
from ..loaders import ESPP_CONFIRMATIONS_DIR, RSU_DIR, iso_date_or_none
from .index import TABULAR_SUFFIXES, relevant_events

# "RSU_Confirmation_2021-05-15_50708666.pdf" -> "2021-05-15"
_FILE_DATE = re.compile(r"_(\d{4}-\d{2}-\d{2})_\d+$")

# A confirmation can be dated a few days after its event (e.g. on settlement),
# so PDFs dated up to this many days later are fetched and read too. Matching
# uses the date printed inside the PDF, so a wider window cannot mismatch.
CONFIRMATION_LAG_DAYS = 7


def with_lag(dates: set[date]) -> set[date]:
    """``dates`` plus the following CONFIRMATION_LAG_DAYS days of each."""
    return {d + timedelta(days=n) for d in dates for n in range(CONFIRMATION_LAG_DAYS + 1)}


@dataclass(frozen=True)
class ConfirmationFacts:
    """What a confirmation PDF states about one release or purchase."""

    event_date: date
    shares: Decimal
    price_usd: Decimal  # market value per share


@dataclass(frozen=True)
class ConfirmationKind:
    """Where the confirmations of one event type live and how to read them."""

    event_type: EventType
    folder: Path  # relative to the input directory
    filename_prefix: str
    benefit_type: str  # E-Trade's Benefit Type filter value
    label: str
    reference: str  # source_reference of an event backed by such a PDF
    parse: Callable[[Path], ConfirmationFacts | None]


def _number(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def parse_espp_text(text: str) -> ConfirmationFacts | None:
    """Read purchase date, shares purchased and purchase-date market value."""
    date_match = re.search(r"Purchase\s+Date\s+(\d{2}-\d{2}-\d{4})", text)
    shares_match = re.search(r"Shares\s+Purchased\s+([\d,.]+)", text)
    price_match = re.search(r"Purchase\s+Value\s+per\s+Share\s+\$?([\d,.]+)", text)
    if not (date_match and shares_match and price_match):
        return None
    try:
        event_date = datetime.strptime(date_match.group(1), "%m-%d-%Y").date()
    except ValueError:
        return None
    shares = _number(shares_match.group(1))
    price = _number(price_match.group(1))
    if shares is None or price is None:
        return None
    return ConfirmationFacts(event_date, shares, price)


def parse_espp_pdf(pdf_path: Path) -> ConfirmationFacts | None:
    try:
        with pdfplumber.open(pdf_path) as pdf:
            text = pdf.pages[0].extract_text() if pdf.pages else ""
    except Exception as e:  # noqa: BLE001 - an unreadable PDF is just not evidence
        print(f"Warning: could not read {pdf_path.name}: {e}")
        return None
    facts = parse_espp_text(text or "")
    if facts is None:
        print(f"Warning: {pdf_path.name} is not a readable ESPP purchase confirmation.")
    return facts


def parse_rsu_facts(pdf_path: Path) -> ConfirmationFacts | None:
    event = parse_rsu_pdf(pdf_path)
    if event is None:
        return None
    return ConfirmationFacts(event.event_date, event.shares, event.price_usd)


KINDS = {
    EventType.VEST: ConfirmationKind(
        EventType.VEST,
        RSU_DIR,
        "RSU_Confirmation",
        "RS",
        "RSU",
        "Release Confirmation",
        parse_rsu_facts,
    ),
    EventType.BUY: ConfirmationKind(
        EventType.BUY,
        ESPP_CONFIRMATIONS_DIR,
        "ESPP_Confirmation",
        "P",
        "ESPP",
        "Purchase Confirmation",
        parse_espp_pdf,
    ),
}


def needs_confirmation(event: StockEvent) -> bool:
    """True for a release or purchase that cites only a workbook row."""
    return (
        event.event_type in KINDS
        and event.source_document is not None
        and Path(event.source_document).suffix.lower() in TABULAR_SUFFIXES
    )


def _candidate_pdfs(folder: Path, dates: set[date]) -> list[Path]:
    """PDFs in ``folder`` that may confirm an event on one of ``dates``."""
    if not folder.is_dir():
        return []
    wanted = with_lag(dates)
    candidates = []
    for path in sorted(folder.glob("*.pdf")):
        match = _FILE_DATE.search(path.stem)
        # Files we did not name ourselves are read too; they may be on any date.
        day = iso_date_or_none(match.group(1)) if match else None
        if day is None or day in wanted:
            candidates.append(path)
    return candidates


def attach_confirmations(events: list[StockEvent], input_dir: Path) -> int:
    """
    Point each workbook-backed release or purchase at its confirmation PDF, if
    one under ``input_dir`` confirms the same date, shares and market value.

    Returns the number of events now citing a PDF. A PDF with the same date and
    shares but another value is reported and not used.
    """
    attached = 0
    cited = {Path(e.source_document) for e in events if e.source_document}
    for kind in KINDS.values():
        pending = [e for e in events if e.event_type == kind.event_type and needs_confirmation(e)]
        if not pending:
            continue
        pdfs: dict[tuple[date, Decimal, Decimal], list[Path]] = {}
        for path in _candidate_pdfs(input_dir / kind.folder, {e.event_date for e in pending}):
            if path in cited:
                continue
            facts = kind.parse(path)
            if facts is not None:
                key = (facts.event_date, facts.shares, facts.price_usd)
                pdfs.setdefault(key, []).append(path)

        for event in pending:
            matches = pdfs.get((event.event_date, event.shares, event.price_usd))
            if matches:
                path = matches.pop(0)
                event.attach_confirmation(path.as_posix(), kind.reference)
                attached += 1
                continue
            for (day, shares, price), paths in pdfs.items():
                if paths and day == event.event_date and shares == event.shares:
                    print(
                        f"  WARNING: {paths[0].name} shows ${price} per share for the "
                        f"{day} {kind.label} event, the workbook ${event.price_usd}; "
                        "citing the workbook."
                    )
    return attached


def missing_confirmations(processed_events: list[ProcessedEvent], year: int) -> list[StockEvent]:
    """
    The releases and purchases behind the ``year`` bundle (the year's own and
    those carried into its opening cost) that cite only a workbook row.
    """
    supporting, in_year = relevant_events(processed_events, year)
    return [pe.event for pe in supporting + in_year if needs_confirmation(pe.event)]


def dates_by_type(events: list[StockEvent]) -> dict[EventType, set[date]]:
    dates: dict[EventType, set[date]] = {}
    for event in events:
        dates.setdefault(event.event_type, set()).add(event.event_date)
    return dates


def download_missing(
    missing: dict[EventType, set[date]], input_dir: Path, *, session_file: Path | None = None
) -> None:
    """
    Fetch the confirmations dated on (or shortly after) the missing dates.

    The PDFs are optional evidence, so any failure, including a browser or
    network error, is reported and the bundle cites the workbook rows instead.
    With an explicit session path, renew an expired session at most once.
    """
    from ..integrations.etrade.common import (
        ConfirmationBrowserClosed,
        DownloadError,
        SessionError,
        download_confirmations,
    )
    from ..integrations.etrade.login import login

    reauthenticated = False
    for event_type, dates in missing.items():
        kind = KINDS[event_type]
        print(f"\nDownloading {kind.label} confirmations for {len(dates)} date(s)...")
        download = partial(
            download_confirmations,
            benefit_type=kind.benefit_type,
            output_dir=input_dir / kind.folder,
            filename_prefix=kind.filename_prefix,
            label=kind.label,
            dates=with_lag(dates),
            session_file=session_file,
            interactive_relogin=session_file is None,
        )
        try:
            try:
                download()
            except ConfirmationBrowserClosed:
                raise
            except SessionError:
                if session_file is None or reauthenticated:
                    raise
                reauthenticated = True
                login(session_file)
                download()
        except SessionError as e:
            print(f"  {e}\n  The bundle cites the workbook rows instead.")
            return  # every further step would need the same login
        except DownloadError as e:
            print(f"  {kind.label} confirmations: {e}")
        except Exception as e:  # noqa: BLE001 - optional evidence must not stop the report
            print(
                f"  {kind.label} confirmations could not be downloaded "
                f"({type(e).__name__}: {e}).\n  The bundle cites the workbook rows instead."
            )
            return  # a broken browser or connection would fail the next kind too


def _ask(question: str) -> bool:
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes", "j", "ja")


def offer_confirmation_download(
    processed_events: list[ProcessedEvent],
    year: int,
    input_dir: Path,
    *,
    fetch: bool | None,
) -> None:
    """
    After the calculation: find the releases and purchases behind the ``year``
    bundle that have no confirmation PDF, offer to download those PDFs from
    E-Trade and cite them.

    ``fetch`` True downloads without asking, False never downloads, and None
    asks when run interactively (and does not download otherwise).
    """
    missing = missing_confirmations(processed_events, year)
    if not missing or fetch is False:
        return
    labels = {t: sum(1 for e in missing if e.event_type == t) for t in KINDS}
    summary = " and ".join(f"{n} {KINDS[t].label}" for t, n in labels.items() if n)
    print(
        f"\nThe {year} bundle relies on {summary} transaction(s) backed only by the "
        "Benefit History workbook. E-Trade has a confirmation PDF for each, which is "
        "stronger evidence."
    )
    if fetch is None:
        if not sys.stdin.isatty():
            print("Run with --fetch-confirmations to download them.")
            return
        if not _ask("Download those confirmations from E-Trade now (needs a valid login)?"):
            return

    download_missing(dates_by_type(missing), input_dir)
    attached = attach_confirmations([pe.event for pe in processed_events], input_dir)
    print(f"{attached} transaction(s) now cite their confirmation PDF.")
