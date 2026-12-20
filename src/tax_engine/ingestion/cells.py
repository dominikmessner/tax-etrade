from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import pandas as pd

_MISSING_CELL_MARKERS = ("", "--", "N/A", "nan", "None")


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


def symbol_for(row: pd.Series) -> str | None:
    for column in ("Symbol", "Ticker", "Stock Symbol", "Ticker Symbol"):
        value = row.get(column)
        if not _is_blank(value) and str(value).strip() not in _MISSING_CELL_MARKERS:
            return str(value).strip().upper()
    return None
