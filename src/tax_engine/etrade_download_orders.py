"""
Download the sell-order history from E-Trade into input/orders/orders.xlsx.

For every order the detail row is expanded to read the actual execution
date, which is what the tax engine needs (the order date can be weeks
earlier for limit orders).
"""

import contextlib
import re
from datetime import date
from pathlib import Path

import pandas as pd
from playwright.sync_api import Locator, Page

from .etrade_common import (
    MAX_RELOGINS,
    DownloadError,
    SessionError,
    apply_history_filter,
    click_view_all,
    is_logged_out,
    run_download,
    stockplan_page,
    wait_for_relogin,
)

OUTPUT_DIR = Path("input/orders")
OUTPUT_FILE = OUTPUT_DIR / "orders.xlsx"

YEAR_FILTER_SELECTOR = '[data-test-id="orders.year"]'
ORDER_HISTORY_SELECTOR = 'div[data-test-id="orders.ordertbl.odrhistoryexpand"]'
DETAIL_TIMEOUT_MS = 5_000

# Orders-table columns we read, by header text. Their positions are looked up
# from the header row so a reordered or renamed column fails loudly.
COL_BENEFIT_TYPE = "Benefit Type"
COL_ORDER_DATE = "Order Date"
COL_SOLD_QTY = "Sold Qty."
COL_EXEC_PRICE = "Execution Price"


def _orders_table(page: Page) -> Locator:
    """The main orders table: the one whose header has an "Order Date" column."""
    return page.locator("table").filter(has=page.locator("thead th", has_text=COL_ORDER_DATE)).first


def _column_indices(table: Locator) -> dict[str, int]:
    """Map the columns we need to their 0-based positions in ``table``."""
    # A header cell reads e.g. "Order Date\nSort Order Date"; the first line is the name.
    headers = [
        h.split("\n")[0].strip() for h in table.locator(":scope > thead th").all_inner_texts()
    ]
    wanted = (COL_BENEFIT_TYPE, COL_ORDER_DATE, COL_SOLD_QTY, COL_EXEC_PRICE)
    missing = [name for name in wanted if name not in headers]
    if missing:
        raise DownloadError(f"orders table has no column(s) {missing}; headers are {headers}")
    return {name: headers.index(name) for name in wanted}


def _toggle_detail(row: Locator) -> None:
    """The first cell of a row carries the expand/collapse chevron."""
    row.locator("td").first.click()


def _collapse_detail(row: Locator, page: Page) -> None:
    """Collapse the detail panel only if it is actually open, so we never flip it open."""
    detail = page.locator(ORDER_HISTORY_SELECTOR)
    with contextlib.suppress(Exception):
        if detail.count() and detail.first.is_visible():
            _toggle_detail(row)


def _get_execution_date(row: Locator, order_date: str, page: Page) -> str:
    """
    Expand the row, read the execution date(s) from its Order History panel,
    collapse it again and return the date string (MM/DD/YYYY).

    Falls back to ``order_date`` if anything goes wrong.

    HTML structure (from DevTools inspection):
      div[data-test-id="orders.ordertbl.odrhistoryexpand"]
        button[aria-expanded]
        div.collapse.in
          table tbody tr                   (one tbody per transaction)
            td.text-left  <- "Order Placed" / "Order Executed"
            td.text-left  <- "11/17/2025 09:30:00 AM ET"
    """
    try:
        _toggle_detail(row)
    except Exception as e:
        print(f"  WARNING: Could not click row to expand detail: {e}")
        return order_date

    order_history_div = page.locator(ORDER_HISTORY_SELECTOR)
    try:
        order_history_div.wait_for(state="visible", timeout=DETAIL_TIMEOUT_MS)
        executed_cells = order_history_div.locator("td").filter(has_text="Order Executed").all()
    except Exception as e:
        print(f"  WARNING: Order History section unavailable: {e}")
        _collapse_detail(row, page)
        return order_date

    exec_dates: list[str] = []
    for exec_cell in executed_cells:
        try:
            # Date & Time is the immediately following sibling td,
            # e.g. "12/08/2025 02:52:41 PM ET" — keep only the date part.
            date_text = exec_cell.locator("xpath=following-sibling::td[1]").inner_text().strip()
            exec_dates.append(date_text.split()[0])
        except Exception as e:
            print(f"  WARNING: Could not read execution date cell: {e}")

    _collapse_detail(row, page)

    if not exec_dates:
        print(
            f"  WARNING: No execution dates found for order dated {order_date}, using Order Date."
        )
        return order_date

    unique_dates = set(exec_dates)
    if len(unique_dates) > 1:
        print(
            f"  WARNING: Order placed on {order_date} has executions on MULTIPLE dates: "
            f"{sorted(unique_dates)}. Using the first execution date. "
            f"This order may need manual review."
        )

    return exec_dates[0]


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
    order_dates = pd.to_datetime(existing["Order Date"], format="%m/%d/%Y", errors="coerce")
    unreadable = order_dates.isna()
    if unreadable.any():
        print(
            f"  WARNING: {int(unreadable.sum())} row(s) in {existing_file} have an unreadable "
            "Order Date and are kept as they are; check them for duplicates."
        )
    older = existing[unreadable | (order_dates < pd.Timestamp(start))]
    if older.empty:
        return new
    print(f"Keeping {len(older)} order(s) from before {start:%m/%d/%Y} already in {existing_file}.")
    return pd.concat([older, new], ignore_index=True)


def _print_table_diagnostics(page: Page, skipped: list[str]) -> None:
    """Describe what the orders page shows, to adapt the scraper after a site change."""
    print("  Diagnostics (no orders could be read):")
    print(f"    page URL: {page.url}")
    for line in skipped[:10]:
        print(f"    skipped {line}")
    tables = page.locator("table").all()
    print(f"    tables on the page: {len(tables)}")
    for t in tables[:5]:
        role = t.get_attribute("role")
        n_rows = t.locator("tbody tr").count()
        header = " | ".join(h.strip() for h in t.locator("th").all_inner_texts())[:200]
        print(f"    - role={role!r}, body rows={n_rows}, headers: {header}")
    no_records = page.get_by_text(re.compile(r"no (records|results|orders)", re.I))
    if no_records.count():
        print(f"    page says: {no_records.first.inner_text().strip()[:120]!r}")


def _ready(page: Page) -> Locator:
    return page.locator(YEAR_FILTER_SELECTOR)


def _load_rows(page: Page) -> tuple[date, dict[str, int], list[Locator]]:
    """
    Apply the full-history filter, expand the table and return the filter's
    start date, the column positions and the table's body rows.
    """
    start = apply_history_filter(page, year_dropdown=page.locator(YEAR_FILTER_SELECTOR))
    click_view_all(page)

    print("Scraping table data...")
    table = _orders_table(page)
    if table.count() == 0:
        _print_table_diagnostics(page, [])
        raise DownloadError("orders table not found; see the diagnostics above")
    cols = _column_indices(table)
    return start, cols, table.locator(":scope > tbody > tr").all()


def _read_row(
    row: Locator, i: int, cols: dict[str, int], page: Page, skipped: list[str]
) -> dict[str, str] | None:
    """Read one order row including its execution date; None if it is not a data row."""
    cells = row.locator("td").all()
    if len(cells) < max(cols.values()) + 1:
        skipped.append(f"row {i + 1}: {len(cells)} cells, {row.inner_text()[:80]!r}")
        return None

    benefit_type = cells[cols[COL_BENEFIT_TYPE]].inner_text().strip()
    order_date = cells[cols[COL_ORDER_DATE]].inner_text().strip()
    sold_qty = cells[cols[COL_SOLD_QTY]].inner_text().strip()
    exec_price = cells[cols[COL_EXEC_PRICE]].inner_text().strip()

    print(f"  Row {i + 1}: {benefit_type} {order_date} qty={sold_qty} — fetching execution date...")
    execution_date = _get_execution_date(row, order_date, page)
    if execution_date != order_date:
        print(f"    Order Date: {order_date}  →  Execution Date: {execution_date}")

    return {
        "Execution Date": execution_date,
        "Order Date": order_date,
        "Sold Qty.": sold_qty,
        "Execution Price": exec_price,
        "Benefit Type": benefit_type,
    }


def download_orders() -> None:
    with stockplan_page("orders", ready=_ready) as page:
        start, cols, rows = _load_rows(page)
        print(f"Found {len(rows)} rows.")

        data: list[dict[str, str]] = []
        skipped: list[str] = []
        relogins = 0
        i = 0
        while i < len(rows):
            record = None if is_logged_out(page) else _read_row(rows[i], i, cols, page, skipped)
            # A logout mid-row makes the lookup fall back to the order date, so the
            # record is discarded and the row read again after the user logs back in.
            if is_logged_out(page):
                relogins += 1
                if relogins > MAX_RELOGINS:
                    raise SessionError(
                        f"E-Trade ended the session {relogins} times; giving up after "
                        f"{len(data)} orders. {OUTPUT_FILE} was left unchanged."
                    )
                wait_for_relogin(page, "orders", _ready)
                total = len(rows)
                start, cols, rows = _load_rows(page)
                if len(rows) != total:
                    raise DownloadError(
                        f"order list changed after re-login ({total} -> {len(rows)} rows); "
                        f"{OUTPUT_FILE} was left unchanged, please run the download again."
                    )
                if skipped and skipped[-1].startswith(f"row {i + 1}:"):
                    skipped.pop()
                continue  # retry the same row
            if record is not None:
                data.append(record)
            i += 1

        print(f"Extracted {len(data)} records.")
        if not data:
            _print_table_diagnostics(page, skipped)
            raise DownloadError(
                "no sell orders found in the orders table; see the diagnostics above"
            )

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        merged = merge_with_older_orders(pd.DataFrame(data), OUTPUT_FILE, start)
        merged.to_excel(OUTPUT_FILE, index=False)
        print(f"Saved orders to {OUTPUT_FILE}")


def main() -> int:
    return run_download(download_orders)


if __name__ == "__main__":
    raise SystemExit(main())
