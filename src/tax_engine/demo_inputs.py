"""Synthetic broker exports. Nothing here reads from the user's input directory."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

from .loaders import ESPP_CONFIRMATIONS_DIR, ESPP_FILE, OPTIONS_DIR, ORDERS_FILE, RSU_DIR
from .reporting.pdf import PdfRenderer

NOTICE = "DEMO - synthetic data, not for filing"


def demo_rates(dates: list[date]) -> dict[date, Decimal]:
    rates = {
        "2020-02-03": "0.80",
        "2020-03-02": "0.80",
        "2020-11-27": "0.80",
        "2021-02-15": "0.80",
        "2021-03-08": "0.90",
        "2021-05-28": "0.80",
        "2021-08-16": "0.80",
        "2021-11-15": "0.90",
        "2022-06-01": "0.85",
    }
    return {day: Decimal(rates[day.isoformat()]) for day in dates}


def _workbooks(root: Path) -> None:
    # The first purchase is sold in full. Only the November purchase carries into 2021.
    purchases = pd.DataFrame(
        [
            ("Purchase", date(2020, 2, 3), 10, "$30.00", "$25.50"),
            ("Purchase", date(2020, 11, 27), 20, "$50.00", "$42.50"),
            ("Purchase", date(2021, 5, 28), 10, "$55.00", "$46.75"),
        ],
        columns=[
            "Record Type",
            "Purchase Date",
            "Purchased Qty.",
            "Purchase Date FMV",
            "Purchase Price",
        ],
    )
    releases = pd.DataFrame(
        [
            ("Grant", 701, None, None, None, None),
            ("Vest Schedule", 701, 1, "02/15/2021", 10.5, None),
            ("Tax Withholding", 701, 1, None, None, "$525.00"),
        ],
        columns=[
            "Record Type",
            "Grant Number",
            "Vest Period",
            "Vest Date",
            "Released Qty",
            "Taxable Gain",
        ],
    )
    with pd.ExcelWriter(root / ESPP_FILE, engine="openpyxl") as writer:
        purchases.assign(Symbol="DEMO").to_excel(writer, sheet_name="ESPP", index=False)
        releases.assign(Symbol="DEMO").to_excel(writer, sheet_name="Restricted Stock", index=False)

    orders = pd.DataFrame(
        [
            ("06/01/2022", "06/01/2022", 35, "$40.00", "ESPP"),
            ("11/01/2021", "11/15/2021", 5, "$60.00", "Restricted Stock"),
            # Also present in the exercise PDF. The order must not cause a second sale.
            ("08/16/2021", "08/16/2021", 10, "$70.00", "Stock Options"),
            ("02/15/2021", "02/15/2021", 4.5, "$40.00", "Restricted Stock"),
            ("03/02/2020", "03/02/2020", 10, "$35.00", "ESPP"),
        ],
        columns=["Order Date", "Execution Date", "Sold Qty.", "Execution Price", "Benefit Type"],
    )
    orders.assign(Symbol="DEMO").to_excel(root / ORDERS_FILE, index=False)


def _confirmation(title: str, details: str, rows: list[tuple[str, str]]) -> str:
    cells = "".join(f"<tr><td>{key}</td><td>{value}</td></tr>" for key, value in rows)
    return f"""<!doctype html><html><head><style>
        body {{ font: 15px sans-serif; }}
        table {{ border-collapse: collapse; width: 100%; }}
        td {{ border: 1px solid black; padding: 8px; }}
        </style></head><body>
        <strong>{NOTICE}</strong><h1>{title}</h1>{details}
        <table>{cells}</table></body></html>"""


def create_demo_inputs(root: Path) -> None:
    """Write a fresh directory of XLSX and PDF files for the production parsers."""
    root.mkdir()
    for folder in (ESPP_CONFIRMATIONS_DIR, ORDERS_FILE.parent, RSU_DIR, OPTIONS_DIR):
        (root / folder).mkdir(parents=True)
    _workbooks(root)
    with PdfRenderer() as renderer:
        renderer.render(
            _confirmation(
                "Release Confirmation",
                "",
                [
                    ("Release Date", "02-15-2021"),
                    ("Shares Released", "10.5000"),
                    ("Market Value Per Share", "$50.000000"),
                ],
            ),
            root / RSU_DIR / "RSU_Confirmation_2021-02-16_101.pdf",
        )
        renderer.render(
            _confirmation(
                "Purchase Confirmation",
                "",
                [
                    ("Purchase Date", "05-28-2021"),
                    ("Shares Purchased", "10"),
                    ("Purchase Value per Share", "$55.00"),
                ],
            ),
            root / ESPP_CONFIRMATIONS_DIR / "ESPP_Confirmation_2021-05-28_102.pdf",
        )
        renderer.render(
            _confirmation(
                "Exercise Confirmation",
                "<p>Exercise Date: 03/08/2021</p><p>Exercise Type: Cash Exercise</p><p>Order Number 103</p>",
                [
                    ("Grant Price", "$15.00"),
                    ("Exercise Market Value", "$60.00"),
                    ("Shares Exercised", "4"),
                ],
            ),
            root / OPTIONS_DIR / "Options_Confirmation_2021-03-08_103.pdf",
        )
        renderer.render(
            _confirmation(
                "Exercise Confirmation",
                "<p>Exercise Date: 08/16/2021</p><p>Exercise Type: Same-Day Sale</p><p>Order Number 104</p>",
                [
                    ("Grant Price", "$20.00"),
                    ("Exercise Market Value", "$65.00"),
                    ("Shares Exercised", "10"),
                    ("Sale Price", "$70.00"),
                    ("Shares Sold", "10"),
                ],
            ),
            root / OPTIONS_DIR / "Options_Confirmation_2021-08-16_104.pdf",
        )
