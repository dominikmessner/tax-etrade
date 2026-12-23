"""
Download the sell-order history from E-Trade into input/orders/orders.xlsx.

Applying the full-history filter on the Orders page makes the page fetch every
order, including its order history, as JSON; we read the execution date from
that history, which is what the tax engine needs (the order date can be weeks
earlier for limit orders).
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd
from playwright.sync_api import Locator, Page

from ...ingestion.orders import parse_order_date
from .common import DownloadError, fetch_history, run_download, stockplan_page

OUTPUT_DIR = Path("input/orders")
OUTPUT_FILE = OUTPUT_DIR / "orders.xlsx"

YEAR_FILTER_SELECTOR = '[data-test-id="orders.year"]'
ORDERS_API = "/webapisp/stockplan/ah/orders.json"

# The order's ``planType`` code and the "Benefit Type" the orders table shows for it.
BENEFIT_TYPES = {
    "R": "Restricted Stock",  # RSU sell-to-cover at release
    "S": "Restricted Stock",  # sale of released RSU shares
    "P": "ESPP",
    "G": "Stock Options",
}
EXECUTED = "Order Executed"
EXECUTED_STATUSES = {"settled", "executed", "filled", "partially filled", "partially executed"}


def _maybe_decimal(raw: object) -> Decimal | None:
    """The finite number in ``raw``, or None for "--", NaN and the like."""
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _decimal(raw: object, what: str, trade_id: object) -> Decimal:
    value = _maybe_decimal(raw)
    if value is None:
        raise DownloadError(f"order {trade_id}: unreadable {what} {raw!r}")
    return value


def _plain(value: Decimal) -> str:
    """Write a number without exponent or trailing zeros: 47.0 -> "47", 1E-4 -> "0.0001"."""
    return format(value.normalize(), "f")


def _api_timestamp_date(raw: object, trade_id: object) -> date:
    """The date of an order-history timestamp such as "20230816093000"."""
    try:
        return datetime.strptime(str(raw)[:8], "%Y%m%d").date()
    except ValueError as e:
        raise DownloadError(f"order {trade_id}: unreadable timestamp {raw!r}") from e


def orders_from_api(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    """
    Turn the orders API's ``list`` into orders.xlsx rows, newest first.

    Orders that never executed (canceled or still open) are left out. Sold Qty.
    is the executed quantity and Execution Price the volume-weighted average
    over all fills, unrounded. Raises DownloadError for an order it cannot read
    rather than dropping a sale from the report.
    """
    rows: list[tuple[date, dict[str, str]]] = []
    for order in records:
        trade_id = order.get("tradeId")
        fills = [h for h in order.get("orderHistory") or [] if h.get("transaction") == EXECUTED]
        if not fills:
            status = order.get("status")
            raw_price = order.get("executedPrice")
            price = _maybe_decimal(raw_price)
            if str(status).strip().lower() in EXECUTED_STATUSES or (
                price is not None and price > 0
            ):
                raise DownloadError(
                    f"order {trade_id}: no executions in order history despite status "
                    f"{status!r} and executedPrice {raw_price!r}; {OUTPUT_FILE} was left unchanged."
                )
            print(f"  Skipping order {trade_id}: never executed (status {status!r})")
            continue

        plan_type = order.get("planType")
        if plan_type not in BENEFIT_TYPES:
            raise DownloadError(
                f"order {trade_id}: unknown plan type {plan_type!r} "
                f"({order.get('transType')!r}); add it to BENEFIT_TYPES"
            )

        try:
            order_date = datetime.strptime(str(order.get("createdDate")).split()[0], "%m/%d/%Y")
        except (ValueError, IndexError) as e:
            raise DownloadError(
                f"order {trade_id}: unreadable order date {order.get('createdDate')!r}"
            ) from e

        fill_dates = sorted({_api_timestamp_date(h.get("dateTime"), trade_id) for h in fills})
        if len(fill_dates) > 1:
            print(
                f"  WARNING: order {trade_id} placed on {order_date:%m/%d/%Y} executed on "
                f"several dates {[f'{d:%m/%d/%Y}' for d in fill_dates]}; using the first. "
                "This order may need manual review."
            )
        execution_date = fill_dates[0]

        sold = sum(
            (_decimal(h.get("saleQty"), "fill quantity", trade_id) for h in fills), Decimal(0)
        )
        ordered = _decimal(order.get("numberOfShares"), "share count", trade_id)
        if sold != ordered:
            print(f"  NOTE: order {trade_id} filled {_plain(sold)} of {_plain(ordered)} shares.")
        price = _decimal(order.get("executedPrice"), "execution price", trade_id)

        symbol = order.get("symbol") or order.get("ticker") or order.get("stockSymbol")
        rows.append(
            (
                execution_date,
                {
                    **({"Symbol": str(symbol)} if symbol else {}),
                    "Execution Date": f"{execution_date:%m/%d/%Y}",
                    "Order Date": f"{order_date:%m/%d/%Y}",
                    "Sold Qty.": _plain(sold),
                    "Execution Price": f"${_plain(price)}",
                    "Benefit Type": BENEFIT_TYPES[plan_type],
                },
            )
        )
    rows.sort(key=lambda r: r[0], reverse=True)
    return [row for _, row in rows]


def merge_with_older_orders(new: pd.DataFrame, existing_file: Path, start: date) -> pd.DataFrame:
    """
    Combine freshly downloaded orders with those in ``existing_file`` that were
    placed before ``start``.

    E-Trade only lets us download from the oldest year in its Year filter, so
    without this a new download would drop older sales from orders.xlsx.
    Existing rows whose Order Date cannot be read are kept too, so nothing is
    silently lost.
    """
    if not existing_file.exists():
        return new
    existing = pd.read_excel(existing_file)
    if "Order Date" not in existing.columns:
        return new
    order_dates = existing["Order Date"].map(parse_order_date)
    unreadable = order_dates.isna()
    if unreadable.any():
        print(
            f"  WARNING: {int(unreadable.sum())} row(s) in {existing_file} have an unreadable "
            "Order Date and are kept as they are; check them for duplicates."
        )
    older = existing[unreadable | (order_dates < start)]
    if older.empty:
        return new
    print(f"Keeping {len(older)} order(s) from before {start:%m/%d/%Y} already in {existing_file}.")
    return pd.concat([older, new], ignore_index=True)


def _ready(page: Page) -> Locator:
    return page.locator(YEAR_FILTER_SELECTOR)


def download_orders(
    target: Path = OUTPUT_FILE,
    *,
    session_file: Path | None = None,
    allow_empty: bool = False,
    archive: Path | None = None,
) -> int:
    with stockplan_page(
        "orders",
        ready=_ready,
        **({"session_file": session_file} if session_file is not None else {}),
    ) as page:
        start, _, data = fetch_history(
            page, api_path=ORDERS_API, year_dropdown=page.locator(YEAR_FILTER_SELECTOR)
        )

    listing = data.get("pse") or {}
    raw_records = listing.get("list")
    records = raw_records or []
    expected = listing.get("count")
    if expected is not None and str(expected).isdigit() and int(expected) != len(records):
        raise DownloadError(
            f"E-Trade reports {expected} orders but sent {len(records)}; "
            f"{target} was left unchanged."
        )
    print(f"E-Trade returned {len(records)} order(s) since {start:%m/%d/%Y}.")

    rows = orders_from_api(records)
    if not rows and not (
        allow_empty
        and not listing.get("hasError")
        and (isinstance(raw_records, list) or (raw_records is None and str(expected) == "0"))
    ):
        raise DownloadError(
            f"E-Trade returned no executed orders since {start:%m/%d/%Y}; "
            f"{target} was left unchanged."
        )
    if not rows and archive is None:
        return 0

    merged = merge_with_older_orders(pd.DataFrame(rows), archive or target, start)
    if merged.empty:
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_suffix(".part.xlsx")
    try:
        merged.to_excel(pending, index=False)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    print(f"Saved {len(rows)} order(s) to {target}")
    return len(rows)


def main() -> int:
    return run_download(download_orders)


if __name__ == "__main__":
    raise SystemExit(main())
