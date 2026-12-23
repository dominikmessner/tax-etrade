from datetime import date
from pathlib import Path

import pandas as pd

from ..domain.models import EventType, StockEvent
from ..domain.models import InputDataError as InputDataError
from .cells import _clean_number, _is_blank, _parse_date, _parse_decimal, symbol_for


def parse_order_date(raw: object) -> date | None:
    return _parse_date(raw, ("%m/%d/%Y", "%Y-%m-%d"))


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

        event_date = parse_order_date(raw_date)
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
                symbol=symbol_for(row),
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
