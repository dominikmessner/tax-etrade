import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from tax_engine import EventType, StockEvent, calculate, resolve_fx_rates
from tax_engine.loaders import InputDataError, load_espp_events_from_excel
from tax_engine.reporting import build_year_report
from tax_engine.reporting.console import print_ledger
from tax_engine.reporting.html import render_html
from tax_engine.workflow import calculate_year, select_year


def test_calculator_runs_without_site_packages() -> None:
    subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            """
from datetime import date
from decimal import Decimal
from tax_engine.domain import EventType, StockEvent, calculate
events = [
    StockEvent(date(2025, 1, 1), EventType.BUY, 10, 20, 1),
    StockEvent(date(2025, 2, 1), EventType.SELL, 2, 23, 1),
]
assert calculate(events).summaries[0].kest_due == Decimal("1.65")
""",
        ],
        check=True,
        cwd=Path(__file__).resolve().parents[1] / "src",
    )


def test_rate_resolution_preserves_manual_rates_and_imports() -> None:
    day = date(2025, 1, 1)
    events = [
        StockEvent(day, EventType.BUY, Decimal(2), Decimal(10)),
        StockEvent(day, EventType.SELL, Decimal(1), Decimal(20), Decimal("0.90")),
    ]
    with pytest.raises(InputDataError, match="Missing FX rate"):
        calculate(events)
    priced = resolve_fx_rates(events, lambda dates: {dates[0]: Decimal("0.80")})
    result = calculate(priced)
    assert events[0].fx_rate is None
    assert result.summaries[0].total_gains == Decimal(10)
    priced[0].shares = Decimal(500)
    assert result.transactions[0].event.shares == Decimal(2)


def test_shared_year_cutoff_keeps_opening_history_and_excludes_future_fx() -> None:
    opening, sale, later, future = (
        date(2024, 12, 30),
        date(2025, 1, 2),
        date(2025, 2, 3),
        date(2026, 1, 2),
    )
    events = [
        StockEvent(opening, EventType.BUY, Decimal("3.25"), Decimal(10)),
        StockEvent(sale, EventType.SELL, Decimal("1.50"), Decimal(12)),
        StockEvent(later, EventType.SELL, Decimal(20), Decimal(15)),
        StockEvent(future, EventType.SELL, Decimal(20), Decimal(15)),
    ]

    def rates(days: list[date]) -> dict[date, Decimal]:
        assert days == [opening, sale]
        return dict.fromkeys(days, Decimal("0.80"))

    assert select_year(events, 2025).excluded == 1
    selected = select_year(events, 2025, through=sale)
    report = build_year_report(calculate_year(selected, 2025, rates), 2025)
    assert selected.excluded == 2
    assert report.opening.total_shares == Decimal("3.25")
    assert report.opening.avg_cost_eur == Decimal("8.0000")
    assert report.summaries[0].total_gains == Decimal("2.4000")
    assert [row.event.event_date for row in report.transactions] == [sale]
    assert report.sale_acquisition_rows() == {1: (0,)}


def test_different_workbook_symbols_cannot_share_a_cost_basis(tmp_path: Path) -> None:
    path = tmp_path / "benefits.xlsx"
    pd.DataFrame(
        {
            "Symbol": ["ABC", "XYZ"],
            "Record Type": "Purchase",
            "Purchase Date": "05-DEC-2022",
            "Purchased Qty.": 10,
            "Purchase Date FMV": "$37.56",
        }
    ).to_excel(path, sheet_name="ESPP", index=False)
    events = resolve_fx_rates(
        load_espp_events_from_excel(path), lambda dates: {dates[0]: Decimal(1)}
    )
    with pytest.raises(InputDataError, match="Mixed securities: ABC and XYZ"):
        calculate(events)


def test_year_report_keeps_fractional_shares_and_original_rows(capsys) -> None:
    purchase = StockEvent(
        date(2024, 1, 1),
        EventType.BUY,
        Decimal("12.4500"),
        Decimal(50),
        Decimal("0.90"),
        source_document="history.xlsx",
        source_row=7,
    )
    purchase.attach_confirmation("purchase.pdf", "Purchase Confirmation")
    sale = StockEvent(
        date(2025, 1, 1), EventType.SELL, Decimal("1.2345"), Decimal(80), Decimal("0.90")
    )
    report = build_year_report(calculate([sale, purchase]), 2025, with_evidence=True)
    source = report.supporting_transactions[0].event.evidence
    assert source is not None and source.original.rows == (7,)
    assert report.evidence is not None and report.evidence.documents[0].name == "purchase.pdf"
    print_ledger(report)
    output = capsys.readouterr().out
    html = render_html(report)
    for quantity in ["12.45", "-1.2345", "11.2155"]:
        assert quantity in output and quantity in html
    assert "(72.0000 - 45.0000) * 1.2345 = 33.3315" in html
