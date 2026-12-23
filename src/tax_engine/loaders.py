"""
Loaders that turn downloaded E-Trade files into StockEvent objects.

Every loader takes an explicit path and returns an empty list when the file
or directory is missing, so users who only have one kind of benefit (for
example RSUs but no ESPP) can still run the engine.
"""

import re
from collections import Counter
from datetime import date
from pathlib import Path

from .ingestion.benefit_history import RSU_SHEET as RSU_SHEET
from .ingestion.benefit_history import has_rsu_sheet as has_rsu_sheet
from .ingestion.benefit_history import load_espp_events_from_excel as load_espp_events_from_excel
from .ingestion.benefit_history import (
    load_rsu_events_from_benefit_history as load_rsu_events_from_benefit_history,
)
from .ingestion.options_parser import load_options_events
from .ingestion.orders import load_orders_from_excel as load_orders_from_excel
from .ingestion.rsu_parser import load_rsu_events, parse_rsu_pdf
from .models import EventType, StockEvent
from .models import InputDataError as InputDataError

DEFAULT_INPUT_DIR = Path("input")

# Paths relative to the input directory, as written by the download scripts.
# The Benefit History workbook holds the ESPP purchases and the RSU releases.
ESPP_FILE = Path("espp") / "BenefitHistory.xlsx"
ORDERS_FILE = Path("orders") / "orders.xlsx"
RSU_DIR = Path("rsu")
OPTIONS_DIR = Path("options")
ESPP_CONFIRMATIONS_DIR = Path("espp") / "confirmations"


def load_rsu_events_for(input_dir: Path) -> list[StockEvent]:
    """
    RSU releases from the Benefit History workbook, or from the release
    confirmation PDFs if the workbook has no "Restricted Stock" sheet.

    Never both: they describe the same releases. With the workbook as the
    source, the PDFs serve as evidence only (see confirmations.py).
    """
    events = load_rsu_events_from_benefit_history(input_dir / ESPP_FILE)
    if events is not None:
        print(f"Loaded {len(events)} RSU release(s) from the Benefit History workbook.")
        _check_workbook_covers_pdfs(events, input_dir / ESPP_FILE, input_dir / RSU_DIR)
        return events
    return load_rsu_events(input_dir / RSU_DIR)


def iso_date_or_none(text: str) -> date | None:
    """Parse the YYYY-MM-DD date from a file name, or None if it is not a real date."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


# "RSU_Confirmation_2021-05-15_50708666.pdf" -> "2021-05-15"
_RSU_PDF_NAME = re.compile(r"^RSU_Confirmation_(\d{4}-\d{2}-\d{2})_\d+$")


def _check_workbook_covers_pdfs(events: list[StockEvent], excel_path: Path, rsu_dir: Path) -> None:
    """
    Raise InputDataError if ``rsu_dir`` holds more release confirmations for a
    date than the workbook has releases on it, e.g. because the workbook was
    downloaded before the latest vest. Those releases would otherwise be left
    out of the cost basis without a word.

    Use filenames for the common case. A confirmation date can be later
    than the release, so check the printed dates before reporting a gap.
    """
    if not rsu_dir.is_dir():
        return
    by_date: dict[date | None, list[Path]] = {}
    for path in rsu_dir.glob("*.pdf"):
        match = _RSU_PDF_NAME.match(path.stem)
        if match:
            by_date.setdefault(iso_date_or_none(match.group(1)), []).append(path)
    releases = Counter(e.event_date for e in events)
    pdfs: Counter[date] = Counter()
    for day, paths in by_date.items():
        if day is not None and len(paths) <= releases[day]:
            pdfs[day] += len(paths)
            continue
        for path in paths:
            release = parse_rsu_pdf(path)
            if release is None:
                raise InputDataError(
                    f"Cannot verify the release date in {path} against {excel_path}. "
                    "Check the confirmation PDF or download it again."
                )
            pdfs[release.event_date] += 1
    uncovered = sorted(d for d, n in pdfs.items() if n > releases[d])
    if uncovered:
        listing = ", ".join(f"{d} ({pdfs[d]} PDF(s), {releases[d]} release(s))" for d in uncovered)
        raise InputDataError(
            f"{rsu_dir} has more confirmations than releases in {excel_path} "
            f"(sheet '{RSU_SHEET}'): {listing}.\nCheck for duplicate confirmation PDFs. "
            "If the workbook is missing releases, download an updated Benefit History "
            "with tax-download-espp."
        )


def load_options_stock_events(
    options_dir: Path = Path("input/options"), *, required_through_year: int | None = None
) -> list[StockEvent]:
    """
    Convert options exercise confirmations into StockEvent objects.

    Each exercise creates an EXERCISE event (acquisition at FMV).
    Same-day sales additionally create a SELL event at the sale price.
    """
    events: list[StockEvent] = []

    for ex in load_options_events(options_dir, required_through_year=required_through_year):
        source_doc = ex.source_path or (options_dir / ex.source_file).as_posix()
        events.append(
            StockEvent(
                event_date=ex.exercise_date,
                event_type=EventType.EXERCISE,
                shares=ex.shares_exercised,
                price_usd=ex.fmv_usd,
                notes=f"Options Exercise (strike ${ex.grant_price_usd}, {ex.exercise_type})",
                source_document=source_doc,
                source_reference="Exercise Confirmation",
            )
        )

        if ex.exercise_type == "Same-Day Sale" and ex.sale_price_usd and ex.shares_sold:
            events.append(
                StockEvent(
                    event_date=ex.exercise_date,
                    event_type=EventType.SELL,
                    shares=ex.shares_sold,
                    price_usd=ex.sale_price_usd,
                    notes=f"Options Same-Day Sale (order {ex.order_number})",
                    source_document=source_doc,
                    source_reference=f"Same-Day Sale, order {ex.order_number}",
                )
            )

    return events


def load_all_events(
    input_dir: Path = DEFAULT_INPUT_DIR, *, required_options_through_year: int | None = None
) -> list[StockEvent]:
    """Load every supported event type found under ``input_dir``."""
    return (
        load_espp_events_from_excel(input_dir / ESPP_FILE)
        + load_orders_from_excel(input_dir / ORDERS_FILE)
        + load_rsu_events_for(input_dir)
        + load_options_stock_events(
            input_dir / OPTIONS_DIR, required_through_year=required_options_through_year
        )
    )
