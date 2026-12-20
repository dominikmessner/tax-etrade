"""
Tests for RSU releases read from the Benefit History workbook, and for citing
confirmation PDFs instead of workbook rows as evidence.
"""

import dataclasses
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from tax_engine import confirmations
from tax_engine.confirmations import (
    ConfirmationFacts,
    attach_confirmations,
    missing_confirmations,
    offer_confirmation_download,
    parse_espp_text,
)
from tax_engine.evidence import build_evidence_index
from tax_engine.loaders import (
    ESPP_FILE,
    RSU_SHEET,
    InputDataError,
    load_rsu_events_for,
    load_rsu_events_from_benefit_history,
)
from tax_engine.models import EventType, StockEvent
from tax_engine.tax_engine import TaxEngine


def _vest_rows(
    grant: int, period: int, vest_date: str, released: float, gain: float | None
) -> list[dict[str, Any]]:
    """A Vest Schedule row and its Tax Withholding row, as E-Trade exports them."""
    rows: list[dict[str, Any]] = [
        {
            "Record Type": "Vest Schedule",
            "Grant Number": float(grant),
            "Vest Period": float(period),
            "Vest Date": vest_date,
            "Released Qty": released,
        }
    ]
    if gain is not None:
        rows.append(
            {
                "Record Type": "Tax Withholding",
                "Grant Number": float(grant),
                "Vest Period": float(period),
                "Taxable Gain": gain,
            }
        )
    return rows


def _write_workbook(path: Path, rsu_rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame([{"Record Type": "Purchase"}]).to_excel(writer, sheet_name="ESPP", index=False)
        pd.DataFrame([{"Record Type": "Grant", "Grant Number": 1.0}, *rsu_rows]).to_excel(
            writer, sheet_name=RSU_SHEET, index=False
        )


class TestRsuFromBenefitHistory:
    def test_release_becomes_vest_at_gain_per_share(self, tmp_path: Path) -> None:
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 1, "05/15/2021", 63.0, 2940.84))

        (event,) = load_rsu_events_from_benefit_history(path) or []

        assert event.event_type == EventType.VEST
        assert event.event_date == date(2021, 5, 15)
        assert event.shares == Decimal("63")
        assert event.price_usd == Decimal("46.68")
        assert event.source_sheet == RSU_SHEET
        # Row 1 is the header, row 2 the grant, then the vest and its tax row.
        assert (event.source_row, event.source_extra_rows) == (3, (4,))

    def test_unreleased_vests_are_skipped(self, tmp_path: Path) -> None:
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 9, "05/15/2030", 0.0, None))
        assert load_rsu_events_from_benefit_history(path) == []

    def test_release_without_taxable_gain_fails(self, tmp_path: Path) -> None:
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 1, "05/15/2021", 63.0, None))
        with pytest.raises(InputDataError, match="no taxable gain"):
            load_rsu_events_from_benefit_history(path)

    def test_gain_that_is_not_whole_cents_per_share_fails(self, tmp_path: Path) -> None:
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 1, "05/15/2021", 3.0, 100.00))
        with pytest.raises(InputDataError, match="not a market value in whole cents"):
            load_rsu_events_from_benefit_history(path)

    def test_missing_sheet_or_file_returns_none(self, tmp_path: Path) -> None:
        assert load_rsu_events_from_benefit_history(tmp_path / "nope.xlsx") is None
        path = tmp_path / "BenefitHistory.xlsx"
        pd.DataFrame([{"Record Type": "Purchase"}]).to_excel(path, sheet_name="ESPP")
        assert load_rsu_events_from_benefit_history(path) is None

    def test_pdfs_are_the_fallback_without_the_sheet(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pdf_event = StockEvent(date(2021, 5, 15), EventType.VEST, Decimal(1), Decimal(1))
        monkeypatch.setattr("tax_engine.loaders.load_rsu_events", lambda _dir: [pdf_event])
        assert load_rsu_events_for(tmp_path) == [pdf_event]

    def test_workbook_wins_over_pdfs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _write_workbook(tmp_path / ESPP_FILE, _vest_rows(1, 1, "05/15/2021", 63.0, 2940.84))
        monkeypatch.setattr(
            "tax_engine.loaders.load_rsu_events",
            lambda _dir: pytest.fail("PDFs must not be read when the workbook has releases"),
        )
        assert len(load_rsu_events_for(tmp_path)) == 1


WORKBOOK = "input/espp/BenefitHistory.xlsx"


def _workbook_vest(day: date, shares: str = "63", price: str = "46.68") -> StockEvent:
    return StockEvent(
        day,
        EventType.VEST,
        Decimal(shares),
        Decimal(price),
        fx_rate=Decimal("1"),
        source_document=WORKBOOK,
        source_reference=f"sheet '{RSU_SHEET}', row 3",
        source_sheet=RSU_SHEET,
        source_row=3,
        source_extra_rows=(4,),
    )


def _workbook_buy(day: date) -> StockEvent:
    return StockEvent(
        day,
        EventType.BUY,
        Decimal("10"),
        Decimal("40"),
        fx_rate=Decimal("1"),
        source_document=WORKBOOK,
        source_reference="sheet 'ESPP', row 2",
        source_sheet="ESPP",
        source_row=2,
    )


class TestEvidenceAcrossSheets:
    def test_each_sheet_is_its_own_document(self) -> None:
        engine = TaxEngine()
        engine.process_all([_workbook_vest(date(2025, 5, 15)), _workbook_buy(date(2025, 6, 5))])

        index = build_evidence_index(engine.processed_events, 2025)

        rsu = index.by_path(WORKBOOK, RSU_SHEET)
        espp = index.by_path(WORKBOOK, "ESPP")
        assert rsu is not None and espp is not None and rsu.number != espp.number
        assert rsu.kind == "RSU Release History (Benefit History)"
        assert rsu.rows == [3, 4]  # the vest row and its tax row
        assert espp.rows == [2]
        vest, buy = engine.processed_events
        assert index.citation_for(vest).startswith(rsu.number)
        assert index.citation_for(buy).startswith(espp.number)


def test_parse_espp_text() -> None:
    text = (
        "Plan NQPP Shares Purchased 166.0000\nPurchase Begin Date 12-06-2025\n"
        "Purchase Date 06-05-2026\nPurchase Value per Share $42.190000\n"
    )
    assert parse_espp_text(text) == ConfirmationFacts(
        date(2026, 6, 5), Decimal("166"), Decimal("42.19")
    )
    assert parse_espp_text("no confirmation here") is None


@pytest.fixture()
def fake_rsu_pdfs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An input dir whose RSU PDFs are "parsed" from a table instead of read."""
    facts = {
        "RSU_Confirmation_2025-05-15_11.pdf": ConfirmationFacts(
            date(2025, 5, 15), Decimal("63"), Decimal("46.68")
        ),
        "RSU_Confirmation_2025-08-15_12.pdf": ConfirmationFacts(
            date(2025, 8, 15), Decimal("21"), Decimal("50.00")
        ),
    }
    folder = tmp_path / "rsu"
    folder.mkdir()
    for name in facts:
        (folder / name).write_bytes(b"%PDF")
    kind = dataclasses.replace(
        confirmations.KINDS[EventType.VEST], parse=lambda path: facts[path.name]
    )
    monkeypatch.setitem(confirmations.KINDS, EventType.VEST, kind)
    return tmp_path


class TestAttachConfirmations:
    def test_matching_pdf_replaces_the_workbook_citation(self, fake_rsu_pdfs: Path) -> None:
        event = _workbook_vest(date(2025, 5, 15))

        assert attach_confirmations([event], fake_rsu_pdfs) == 1

        assert (
            event.source_document
            == (fake_rsu_pdfs / "rsu" / "RSU_Confirmation_2025-05-15_11.pdf").as_posix()
        )
        assert event.source_reference == "Release Confirmation"
        assert (event.source_sheet, event.source_row, event.source_extra_rows) == (None, None, ())

    def test_pdf_with_another_value_is_not_used(
        self, fake_rsu_pdfs: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        event = _workbook_vest(date(2025, 8, 15), shares="21", price="50.01")

        assert attach_confirmations([event], fake_rsu_pdfs) == 0

        assert event.source_document == WORKBOOK
        assert "citing the workbook" in capsys.readouterr().out

    def test_without_pdfs_nothing_changes(self, tmp_path: Path) -> None:
        event = _workbook_vest(date(2025, 5, 15))
        assert attach_confirmations([event], tmp_path) == 0
        assert event.source_document == WORKBOOK


class TestOfferConfirmationDownload:
    @staticmethod
    def _processed() -> list[Any]:
        engine = TaxEngine()
        engine.process_all(
            [
                _workbook_vest(date(2024, 5, 15)),
                _workbook_vest(date(2025, 5, 15)),
                _workbook_buy(date(2025, 6, 5)),
            ]
        )
        return engine.processed_events

    def test_missing_covers_the_year_and_its_opening_cost(self) -> None:
        missing = missing_confirmations(self._processed(), 2025)
        assert sorted(e.event_date for e in missing) == [
            date(2024, 5, 15),
            date(2025, 5, 15),
            date(2025, 6, 5),
        ]

    def test_declined_or_disabled_downloads_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(
            confirmations, "download_missing", lambda *_: pytest.fail("must not download")
        )
        offer_confirmation_download(self._processed(), 2025, tmp_path, fetch=False)
        # Not a terminal: no question, no download.
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        offer_confirmation_download(self._processed(), 2025, tmp_path, fetch=None)

    def test_fetch_downloads_the_missing_dates_by_type(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        requested: dict[EventType, set[date]] = {}
        monkeypatch.setattr(
            confirmations, "download_missing", lambda dates, _dir: requested.update(dates)
        )
        offer_confirmation_download(self._processed(), 2025, tmp_path, fetch=True)
        assert requested == {
            EventType.VEST: {date(2024, 5, 15), date(2025, 5, 15)},
            EventType.BUY: {date(2025, 6, 5)},
        }

    def test_asks_on_a_terminal(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        calls: list[object] = []
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda _prompt: "y")
        monkeypatch.setattr(confirmations, "download_missing", lambda *args: calls.append(args))
        offer_confirmation_download(self._processed(), 2025, tmp_path, fetch=None)
        assert len(calls) == 1
