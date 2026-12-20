"""
Loaders that turn downloaded E-Trade files into StockEvent objects.

Every loader takes an explicit path and returns an empty list when the file
or directory is missing, so users who only have one kind of benefit (for
example RSUs but no ESPP) can still run the engine.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from .models import EventType, StockEvent
from .options_parser import load_options_events
from .rsu_parser import load_rsu_events

DEFAULT_INPUT_DIR = Path("input")

# Paths relative to the input directory, as written by the download scripts.
# The Benefit History workbook holds the ESPP purchases and the RSU releases.
ESPP_FILE = Path("espp") / "BenefitHistory.xlsx"
ORDERS_FILE = Path("orders") / "orders.xlsx"
RSU_DIR = Path("rsu")
OPTIONS_DIR = Path("options")
ESPP_CONFIRMATIONS_DIR = Path("espp") / "confirmations"

RSU_SHEET = "Restricted Stock"
CENT = Decimal("0.01")

_MISSING_CELL_MARKERS = ("", "--", "N/A", "nan", "None")


class InputDataError(ValueError):
    """A downloaded file contains a transaction that cannot be used as-is."""


def _is_blank(raw: object) -> bool:
    """True for None, NaN/NaT and empty strings as read from a spreadsheet."""
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip() == ""
    if isinstance(raw, float):
        return raw != raw  # NaN
    return raw is pd.NaT


def _clean_number(raw: object) -> str:
    """Strip currency symbols and thousands separators from a spreadsheet cell."""
    return str(raw).replace("$", "").replace(",", "").strip()


def _parse_decimal(raw: object) -> Decimal | None:
    """Parse a spreadsheet cell to a finite Decimal, or None if it is blank/invalid."""
    if _is_blank(raw):
        return None
    cleaned = _clean_number(raw)
    if cleaned in _MISSING_CELL_MARKERS:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _parse_date(raw: object, formats: tuple[str, ...]) -> date | None:
    """Parse a spreadsheet cell to a date, accepting pandas timestamps or strings."""
    if _is_blank(raw):
        return None
    if hasattr(raw, "date"):
        parsed: date = raw.date()
        return parsed
    text = str(raw).strip()
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def load_espp_events_from_excel(excel_path: Path) -> list[StockEvent]:
    """
    Load ESPP purchase events from the BenefitHistory.xlsx file.

    The cost basis used is the fair market value on the purchase date, not the
    discounted price paid; see docs/TAX_CALCULATION_METHOD.md for why.
    """
    if not excel_path.exists():
        print(f"Warning: {excel_path} not found. No ESPP purchases loaded.")
        return []

    # sheet_name is recorded on each event so the bundle can quote the right sheet;
    # None means "the first sheet", the same fallback used here.
    sheet_name: str | None = "ESPP"
    try:
        df = pd.read_excel(excel_path, sheet_name="ESPP")
    except ValueError:
        print("Warning: Sheet 'ESPP' not found, attempting to read the first sheet.")
        df = pd.read_excel(excel_path, sheet_name=0)
        sheet_name = None

    events: list[StockEvent] = []

    for i, (_, row) in enumerate(df.iterrows()):
        row_num = i + 2  # Excel row number (1-based + header)

        if row.get("Record Type") != "Purchase":
            continue

        event_date = _parse_date(row.get("Purchase Date"), ("%d-%b-%Y",))
        if event_date is None:
            print(f"Warning: Missing or invalid purchase date in row {row_num}, skipping.")
            continue

        shares = _parse_decimal(row.get("Purchased Qty."))
        if shares is None or shares <= 0:
            print(f"Warning: Invalid quantity in row {row_num}, skipping.")
            continue

        price_usd = _parse_decimal(row.get("Purchase Date FMV"))
        if price_usd is None or price_usd <= 0:
            print(f"Warning: Invalid price in row {row_num}, skipping.")
            continue

        events.append(
            StockEvent(
                event_date=event_date,
                event_type=EventType.BUY,
                shares=shares,
                price_usd=price_usd,
                notes="ESPP Purchase",
                source_document=excel_path.as_posix(),
                source_reference=(
                    f"sheet '{sheet_name}', row {row_num}" if sheet_name else f"row {row_num}"
                ),
                source_sheet=sheet_name,
                source_row=row_num,
            )
        )

    events.sort(key=lambda x: x.event_date)
    return events


def load_rsu_events_from_benefit_history(excel_path: Path) -> list[StockEvent] | None:
    """
    Load RSU releases from the "Restricted Stock" sheet of the Benefit History
    workbook, or return None if the workbook or that sheet is missing.

    Each release is a "Vest Schedule" row (vest date, released quantity) plus
    the "Tax Withholding" row of the same grant and vest period, whose taxable
    gain is the released shares at market value. The market value per share is
    that gain divided by the shares; release confirmations quote it in whole
    cents, so any other result means the rows do not describe one release and
    raises InputDataError rather than guessing a price.
    """
    if not excel_path.exists():
        return None
    try:
        df = pd.read_excel(excel_path, sheet_name=RSU_SHEET)
    except ValueError:
        return None

    # (grant, vest period) -> [(worksheet row, taxable gain)]
    gains: dict[tuple[str, str], list[tuple[int, Decimal | None]]] = {}
    for i, (_, row) in enumerate(df.iterrows()):
        if row.get("Record Type") == "Tax Withholding":
            key = (str(row.get("Grant Number")), str(row.get("Vest Period")))
            gains.setdefault(key, []).append((i + 2, _parse_decimal(row.get("Taxable Gain"))))

    events: list[StockEvent] = []
    problems: list[str] = []
    for i, (_, row) in enumerate(df.iterrows()):
        row_num = i + 2  # Excel row number (1-based + header)
        if row.get("Record Type") != "Vest Schedule":
            continue
        shares = _parse_decimal(row.get("Released Qty"))
        if shares is None or shares <= 0:
            continue  # not released yet

        grant = row.get("Grant Number")
        event_date = _parse_date(row.get("Vest Date"), ("%m/%d/%Y", "%d-%b-%Y"))
        if event_date is None:
            problems.append(f"row {row_num}: unreadable Vest Date {row.get('Vest Date')!r}")
            continue

        tax_rows = gains.get((str(grant), str(row.get("Vest Period"))), [])
        values = {gain for _, gain in tax_rows}
        if not tax_rows or None in values:
            problems.append(f"row {row_num}: no taxable gain for the {event_date} release")
            continue
        if len(values) > 1:
            problems.append(
                f"row {row_num}: the {event_date} release has differing taxable gains "
                f"{sorted(v for v in values if v is not None)}"
            )
            continue
        (gain,) = values
        assert gain is not None
        price_usd = gain / shares
        if price_usd <= 0 or price_usd != price_usd.quantize(CENT):
            problems.append(
                f"row {row_num}: taxable gain {gain} / {shares} shares = {price_usd:.6f} is "
                "not a market value in whole cents"
            )
            continue

        events.append(
            StockEvent(
                event_date=event_date,
                event_type=EventType.VEST,
                shares=shares,
                price_usd=price_usd.quantize(CENT),
                notes="RSU Vest",
                source_document=excel_path.as_posix(),
                source_reference=f"sheet '{RSU_SHEET}', row {row_num}",
                source_sheet=RSU_SHEET,
                source_row=row_num,
                source_extra_rows=tuple(r for r, _ in tax_rows),
            )
        )

    if problems:
        details = "\n".join(f"  {p}" for p in problems)
        raise InputDataError(
            f"{excel_path} (sheet '{RSU_SHEET}') has RSU releases that cannot be read:\n"
            f"{details}\nRe-download the Benefit History (tax-download-espp) before "
            "calculating tax; skipping them would leave vests out of the cost basis."
        )
    events.sort(key=lambda x: x.event_date)
    return events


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
        return events
    return load_rsu_events(input_dir / RSU_DIR)


def load_orders_from_excel(excel_path: Path) -> list[StockEvent]:
    """
    Load sell orders from the orders.xlsx file.

    Canceled (``--`` quantity) and zero-quantity orders are skipped. Any other
    row that cannot be parsed is a sale the report would otherwise leave out,
    understating the realized gain, so it raises InputDataError instead.
    """
    if not excel_path.exists():
        print(f"Warning: {excel_path} not found. No sell orders loaded.")
        return []

    df = pd.read_excel(excel_path)
    events: list[StockEvent] = []
    problems: list[str] = []

    for i, (_, row) in enumerate(df.iterrows()):
        row_num = i + 2  # Excel row number (1-based + header)

        # Stock Options rows are covered by the options confirmation PDFs
        # (see load_options_stock_events), so skip them here.
        if str(row.get("Benefit Type", "")).strip() == "Stock Options":
            continue

        # Prefer Execution Date (actual trade date) over Order Date (when the
        # order was placed). Older downloads may only have Order Date.
        raw_date = row.get("Execution Date") if "Execution Date" in row.index else None
        if _is_blank(raw_date):
            raw_date = row.get("Order Date")
        raw_qty = row.get("Sold Qty.")
        if _clean_number(raw_qty) == "--":
            print(f"Skipping row #{row_num}: canceled order")
            continue
        shares = _parse_decimal(raw_qty)
        if shares is None:
            problems.append(f"row {row_num}: unreadable Sold Qty. {raw_qty!r}")
            continue
        if shares <= 0:
            print(f"Skipping row #{row_num}: zero quantity")
            continue

        event_date = _parse_date(raw_date, ("%m/%d/%Y", "%Y-%m-%d"))
        if event_date is None:
            problems.append(f"row {row_num}: unreadable date {raw_date!r}")
            continue

        raw_price = row.get("Execution Price")
        price_usd = _parse_decimal(raw_price)
        if price_usd is None or price_usd <= 0:
            problems.append(
                f"row {row_num}: {shares} shares sold but no execution price {raw_price!r}"
            )
            continue

        events.append(
            StockEvent(
                event_date=event_date,
                event_type=EventType.SELL,
                shares=shares,
                price_usd=price_usd,
                notes="Sell Order",
                source_document=excel_path.as_posix(),
                source_reference=f"row {row_num}",
                # The workbook has a single sheet; leaving it unset means "the first
                # sheet", which is what the loader itself reads.
                source_row=row_num,
            )
        )

    if problems:
        details = "\n".join(f"  {p}" for p in problems)
        raise InputDataError(
            f"{excel_path} has sell orders that cannot be read:\n{details}\n"
            "Fix these rows (or re-run tax-download-orders) before calculating tax; "
            "skipping them would leave sales out of the report."
        )

    return events


def load_options_stock_events(options_dir: Path = Path("input/options")) -> list[StockEvent]:
    """
    Convert options exercise confirmations into StockEvent objects.

    Each exercise creates an EXERCISE event (acquisition at FMV).
    Same-day sales additionally create a SELL event at the sale price.
    """
    events: list[StockEvent] = []

    for ex in load_options_events(options_dir):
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


def load_all_events(input_dir: Path = DEFAULT_INPUT_DIR) -> list[StockEvent]:
    """Load every supported event type found under ``input_dir``."""
    return (
        load_espp_events_from_excel(input_dir / ESPP_FILE)
        + load_orders_from_excel(input_dir / ORDERS_FILE)
        + load_rsu_events_for(input_dir)
        + load_options_stock_events(input_dir / OPTIONS_DIR)
    )
