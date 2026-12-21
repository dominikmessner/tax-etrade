from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pandas as pd

from ..domain.models import EventType, StockEvent
from ..domain.models import InputDataError as InputDataError
from .cells import _is_blank, _parse_date, _parse_decimal, symbol_for

RSU_SHEET = "Restricted Stock"
CENT = Decimal("0.01")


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
                symbol=symbol_for(row),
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


def _release_key(row: pd.Series) -> tuple[str, str] | None:
    """(grant, vest period) of a Restricted Stock row, or None if either is blank."""
    grant, period = row.get("Grant Number"), row.get("Vest Period")
    if _is_blank(grant) or _is_blank(period):
        return None
    return str(grant), str(period)


def _price_from_gain(gain: Decimal, shares: Decimal) -> Decimal | None:
    """
    The positive whole-cent price per share whose value for ``shares`` is
    ``gain`` once rounded to cents, the nearest one if several are; None if
    there is none.
    """
    if gain <= 0 or shares <= 0:
        return None
    exact = gain / shares
    lower = exact.quantize(CENT, rounding=ROUND_FLOOR)
    candidates = [p for p in (lower, lower + CENT) if p > 0]
    candidates.sort(key=lambda p: abs(p * shares - gain))
    for price in candidates:
        if abs(price * shares - gain) <= Decimal("0.005"):
            return price
    return None


def load_rsu_events_from_benefit_history(excel_path: Path) -> list[StockEvent] | None:
    """
    Load RSU releases from the "Restricted Stock" sheet of the Benefit History
    workbook, or return None if the workbook or that sheet is missing.

    Each release is a "Vest Schedule" row (vest date, released quantity) plus
    the "Tax Withholding" row of the same grant and vest period, whose taxable
    gain is the released shares at market value. A row whose grant or vest
    period is blank is paired with the Tax Withholding rows directly below it,
    which is where E-Trade puts them.

    The market value per share is the whole-cent price whose value for the
    released shares rounds to that gain (the gain is itself rounded to cents,
    so for a fractional quantity the plain quotient is not a whole cent). If
    no such price exists the rows do not describe one release, and
    InputDataError is raised rather than guessing a price.
    """
    if not excel_path.exists():
        return None
    try:
        df = pd.read_excel(excel_path, sheet_name=RSU_SHEET)
    except ValueError:
        return None

    rows = list(df.iterrows())

    def tax_row(i: int) -> tuple[int, Decimal | None]:
        return i + 2, _parse_decimal(rows[i][1].get("Taxable Gain"))

    # (grant, vest period) -> [(worksheet row, taxable gain)]; rows with a blank
    # key are left out, or they would all share one "nan" key.
    gains: dict[tuple[str, str], list[tuple[int, Decimal | None]]] = {}
    for i, (_, row) in enumerate(rows):
        if row.get("Record Type") == "Tax Withholding":
            key = _release_key(row)
            if key is not None:
                gains.setdefault(key, []).append(tax_row(i))

    events: list[StockEvent] = []
    problems: list[str] = []
    for i, (_, row) in enumerate(rows):
        row_num = i + 2  # Excel row number (1-based + header)
        if row.get("Record Type") != "Vest Schedule":
            continue
        shares = _parse_decimal(row.get("Released Qty"))
        if shares is None or shares <= 0:
            continue  # not released yet

        event_date = _parse_date(row.get("Vest Date"), ("%m/%d/%Y", "%d-%b-%Y"))
        if event_date is None:
            problems.append(f"row {row_num}: unreadable Vest Date {row.get('Vest Date')!r}")
            continue

        key = _release_key(row)
        if key is not None:
            tax_rows = gains.get(key, [])
        else:
            tax_rows = []
            j = i + 1
            while j < len(rows) and rows[j][1].get("Record Type") == "Tax Withholding":
                tax_rows.append(tax_row(j))
                j += 1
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
        price_usd = _price_from_gain(gain, shares)
        if price_usd is None:
            problems.append(
                f"row {row_num}: no whole-cent market value gives a taxable gain of "
                f"{gain} for {shares} shares (gain / shares = {gain / shares:.6f})"
            )
            continue

        events.append(
            StockEvent(
                event_date=event_date,
                event_type=EventType.VEST,
                shares=shares,
                price_usd=price_usd,
                notes="RSU Vest",
                symbol=symbol_for(row),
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


def has_rsu_sheet(excel_path: Path) -> bool:
    """True if the Benefit History workbook exists and has a "Restricted Stock" sheet."""
    if not excel_path.exists():
        return False
    try:
        return RSU_SHEET in pd.ExcelFile(excel_path).sheet_names
    except Exception:  # noqa: BLE001 - an unreadable workbook has no usable sheet
        return False
