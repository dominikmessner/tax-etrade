"""
Parser for E-Trade stock options exercise confirmation PDFs.

Extracts exercise date, shares, FMV (Exercise Market Value), strike price,
and sale price (for same-day sales) from the PDF table.
"""

import contextlib
import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pdfplumber

from ..domain.models import InputDataError


@dataclass
class OptionsExercise:
    """Data extracted from a single options exercise confirmation PDF."""

    exercise_date: date
    exercise_type: str  # "Cash Exercise" or "Same-Day Sale"
    shares_exercised: Decimal
    fmv_usd: Decimal  # Exercise Market Value — used as cost basis
    grant_price_usd: Decimal  # Strike price — for documentation
    sale_price_usd: Decimal | None  # Only present for Same-Day Sale
    shares_sold: Decimal | None  # Only present for Same-Day Sale
    order_number: str
    source_file: str  # file name only, e.g. "cash_exercise.pdf"
    source_path: str = ""  # path relative to the project root, for the evidence bundle

    @property
    def details(self) -> tuple[object, ...]:
        """What the exercise did, without the order number or the file it came from."""
        return (
            self.exercise_date,
            self.exercise_type,
            self.shares_exercised,
            self.fmv_usd,
            self.grant_price_usd,
            self.sale_price_usd,
            self.shares_sold,
        )


def _parse_usd(value: str) -> Decimal | None:
    """Parse a dollar string like '$45.47' or '$1,178.80' to Decimal."""
    cleaned = value.replace("$", "").replace(",", "").strip()
    # Strip trailing parenthetical e.g. "$589.40 (Tax Rate / Taxable Gain)"
    cleaned = cleaned.split("(")[0].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class _UnreadableExercise:
    date: date | None
    order_number: str


def parse_options_pdf(pdf_path: Path) -> OptionsExercise | None:
    """Parse a single options exercise confirmation, or return None if unreadable."""
    result = _parse_options_pdf(pdf_path)
    return result if isinstance(result, OptionsExercise) else None


def _parse_options_pdf(pdf_path: Path) -> OptionsExercise | _UnreadableExercise:
    def unreadable(
        reason: str, exercise_date: date | None = None, order_number: str = ""
    ) -> _UnreadableExercise:
        print(f"Warning: {reason}")
        return _UnreadableExercise(exercise_date, order_number)

    try:
        pdf_context = pdfplumber.open(pdf_path)
    except Exception as e:
        return unreadable(f"Could not open {pdf_path.name}: {e}")

    with pdf_context as pdf:
        if not pdf.pages:
            return unreadable(f"No pages in {pdf_path.name}")

        page = pdf.pages[0]
        full_text = page.extract_text() or ""

        # Extract exercise date from text (format: MM/DD/YYYY after "Exercise Date:")
        date_match = re.search(r"Exercise Date:\s*(\d{2}/\d{2}/\d{4})", full_text)
        if not date_match:
            return unreadable(f"Could not find exercise date in {pdf_path.name}")
        exercise_date = datetime.strptime(date_match.group(1), "%m/%d/%Y").date()

        # Extract exercise type
        type_match = re.search(r"Exercise Type:\s*(.+?)(?:\s+Registration:|\n)", full_text)
        exercise_type = type_match.group(1).strip() if type_match else "Unknown"

        # Extract order number
        order_match = re.search(r"Order Number\s+(\d+)", full_text)
        order_number = order_match.group(1) if order_match else ""

        # Parse the exercise details table
        table_data: dict[str, str] = {}
        for table in page.extract_tables():
            for row in table:
                if row and len(row) >= 2 and row[0] and row[1]:
                    key = row[0].strip()
                    val = row[1].strip()
                    table_data[key] = val

        # Extract key fields from table
        fmv_str = table_data.get("Exercise Market Value", "")
        fmv_usd = _parse_usd(fmv_str)
        if fmv_usd is None:
            return unreadable(
                f"Could not parse Exercise Market Value '{fmv_str}' in {pdf_path.name}",
                exercise_date,
                order_number,
            )

        grant_price_str = table_data.get("Grant Price", "")
        grant_price_usd = _parse_usd(grant_price_str) or Decimal("0")

        shares_str = table_data.get("Shares Exercised", "").replace(",", "")
        try:
            shares_exercised = Decimal(shares_str)
        except InvalidOperation:
            return unreadable(
                f"Could not parse Shares Exercised '{shares_str}' in {pdf_path.name}",
                exercise_date,
                order_number,
            )

        # Same-day sale fields
        sale_price_usd: Decimal | None = None
        shares_sold: Decimal | None = None

        sale_price_str = table_data.get("Sale Price", "")
        if sale_price_str:
            sale_price_usd = _parse_usd(sale_price_str)

        shares_sold_str = table_data.get("Shares Sold", "").replace(",", "")
        if shares_sold_str:
            with contextlib.suppress(InvalidOperation):
                shares_sold = Decimal(shares_sold_str)

        return OptionsExercise(
            exercise_date=exercise_date,
            exercise_type=exercise_type,
            shares_exercised=shares_exercised,
            fmv_usd=fmv_usd,
            grant_price_usd=grant_price_usd,
            sale_price_usd=sale_price_usd,
            shares_sold=shares_sold,
            order_number=order_number,
            source_file=pdf_path.name,
            source_path=pdf_path.as_posix(),
        )


def load_options_events(
    options_dir: Path = Path("input/options"), *, required_through_year: int | None = None
) -> list["OptionsExercise"]:
    """
    Load all options exercise confirmations from the given directory.

    Returns a list of OptionsExercise objects sorted by exercise date.
    """
    if not options_dir.exists():
        return []

    pdf_files = sorted(options_dir.glob("*.pdf"))
    if not pdf_files:
        return []

    print(f"Found {len(pdf_files)} options confirmation PDF(s).")

    seen: dict[str, OptionsExercise] = {}
    by_details: dict[tuple[object, ...], OptionsExercise] = {}
    unreadable_orders: dict[str, Path] = {}
    for pdf_path in pdf_files:
        result = _parse_options_pdf(pdf_path)
        if isinstance(result, OptionsExercise):
            # Without an order number, only identical files prove a duplicate.
            key = result.order_number or "pdf:" + hashlib.sha256(pdf_path.read_bytes()).hexdigest()
            details = result.details
            previous = seen.get(key)
            if previous is not None:
                if previous.details != details:
                    raise InputDataError(
                        f"Conflicting confirmations for options order {result.order_number}: "
                        f"{previous.source_file} and {pdf_path.name}. Check both before filing."
                    )
                print(
                    f"  Warning: skipping {pdf_path.name}, a duplicate of {previous.source_file}."
                )
                continue
            match = by_details.get(details)
            if match is not None and not (match.order_number and result.order_number):
                raise InputDataError(
                    f"{match.source_file} and {pdf_path.name} show identical options exercise "
                    f"details for {result.exercise_date}, but at least one order number is missing. "
                    "Check for duplicate PDFs. For separate exercises, supply confirmations "
                    "with distinct order numbers."
                )
            seen[key] = result
            by_details[details] = result
            print(
                f"  {result.exercise_date} | {result.exercise_type} | "
                f"{result.shares_exercised} shares | FMV ${result.fmv_usd} | "
                f"Strike ${result.grant_price_usd}"
            )
        else:
            if required_through_year is not None:
                if result.date is None or result.date.year <= required_through_year:
                    raise InputDataError(f"Unreadable options confirmation: {pdf_path.name}")
                if result.order_number:
                    unreadable_orders.setdefault(result.order_number, pdf_path)
            print(f"  Warning: Failed to parse {pdf_path.name}")

    if required_through_year is not None:
        for order, pdf_path in unreadable_orders.items():
            previous = seen.get(order)
            if previous is not None and previous.exercise_date.year <= required_through_year:
                raise InputDataError(
                    f"Unreadable options confirmation: {pdf_path.name} shows order {order}, "
                    f"also listed in {previous.source_file}"
                )

    return sorted(seen.values(), key=lambda e: e.exercise_date)
