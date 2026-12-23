"""
Tests for RSU releases read from the Benefit History workbook, and for citing
confirmation PDFs instead of workbook rows as evidence.
"""

import dataclasses
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from playwright.sync_api import Error as PlaywrightError

from tax_engine.confirmations import (
    ConfirmationFacts,
    attach_confirmations,
    missing_confirmations,
    offer_confirmation_download,
    parse_espp_text,
)
from tax_engine.evidence import build_evidence_index, confirmations
from tax_engine.integrations.etrade import common
from tax_engine.integrations.etrade import login as etrade_login
from tax_engine.loaders import (
    ESPP_FILE,
    RSU_DIR,
    RSU_SHEET,
    InputDataError,
    has_rsu_sheet,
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

    def test_gain_no_whole_cent_price_explains_fails(self, tmp_path: Path) -> None:
        # 33.33 * 3 = 99.99 and 33.34 * 3 = 100.02: neither rounds to 100.00.
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 1, "05/15/2021", 3.0, 100.00))
        with pytest.raises(InputDataError, match="no whole-cent market value"):
            load_rsu_events_from_benefit_history(path)

    def test_fractional_release_uses_the_price_that_rounds_to_the_gain(
        self, tmp_path: Path
    ) -> None:
        # 10.5 * 46.67 = 490.035, which the workbook rounds to 490.04.
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, _vest_rows(1, 1, "05/15/2021", 10.5, 490.04))

        (event,) = load_rsu_events_from_benefit_history(path) or []

        assert event.price_usd == Decimal("46.67")

    def test_blank_vest_period_pairs_the_tax_row_below(self, tmp_path: Path) -> None:
        rows = _vest_rows(1, 1, "05/15/2021", 10.0, 500.00) + _vest_rows(
            1, 2, "08/15/2021", 10.0, 600.00
        )
        for row in rows:
            row["Vest Period"] = None
        path = tmp_path / "BenefitHistory.xlsx"
        _write_workbook(path, rows)

        events = load_rsu_events_from_benefit_history(path) or []

        assert [(e.price_usd, e.source_extra_rows) for e in events] == [
            (Decimal("50.00"), (4,)),
            (Decimal("60.00"), (6,)),
        ]

    @pytest.mark.parametrize("filename_date", ["2021-05-17", "2021-02-30"])
    def test_coverage_uses_printed_release_date(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename_date: str
    ) -> None:
        _write_workbook(tmp_path / ESPP_FILE, _vest_rows(1, 1, "05/15/2021", 63.0, 2940.84))
        folder = tmp_path / RSU_DIR
        folder.mkdir()
        (folder / f"RSU_Confirmation_{filename_date}_1.pdf").write_bytes(b"%PDF")
        monkeypatch.setattr(
            "tax_engine.loaders.parse_rsu_pdf", lambda path: _workbook_vest(date(2021, 5, 15))
        )
        assert len(load_rsu_events_for(tmp_path)) == 1

    def test_pdfs_the_workbook_does_not_list_fail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_workbook(tmp_path / ESPP_FILE, _vest_rows(1, 1, "05/15/2021", 63.0, 2940.84))
        rsu = tmp_path / RSU_DIR
        rsu.mkdir()
        (rsu / "RSU_Confirmation_2021-05-15_1.pdf").write_bytes(b"%PDF")
        (rsu / "RSU_Confirmation_2026-03-05_2.pdf").write_bytes(b"%PDF")

        with pytest.raises(InputDataError, match="Cannot verify"):
            load_rsu_events_for(tmp_path)
        monkeypatch.setattr(
            "tax_engine.loaders.parse_rsu_pdf", lambda path: _workbook_vest(date(2026, 3, 5))
        )
        with pytest.raises(InputDataError, match="2026-03-05") as error:
            load_rsu_events_for(tmp_path)
        assert "duplicate confirmation PDFs" in str(error.value)
        assert "tax-download-espp" in str(error.value)

    def test_pdfs_the_workbook_lists_pass(self, tmp_path: Path) -> None:
        _write_workbook(tmp_path / ESPP_FILE, _vest_rows(1, 1, "05/15/2021", 63.0, 2940.84))
        rsu = tmp_path / RSU_DIR
        rsu.mkdir()
        (rsu / "RSU_Confirmation_2021-05-15_1.pdf").write_bytes(b"%PDF")

        assert len(load_rsu_events_for(tmp_path)) == 1

    def test_has_rsu_sheet(self, tmp_path: Path) -> None:
        assert not has_rsu_sheet(tmp_path / "nope.xlsx")
        with_sheet = tmp_path / "with.xlsx"
        _write_workbook(with_sheet, [])
        assert has_rsu_sheet(with_sheet)
        without = tmp_path / "without.xlsx"
        pd.DataFrame([{"Record Type": "Purchase"}]).to_excel(without, sheet_name="ESPP")
        assert not has_rsu_sheet(without)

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

    def test_purchase_without_sheet_does_not_cite_the_rsu_sheet(self) -> None:
        # The ESPP sheet fell back to the first sheet: source_sheet is None.
        buy = dataclasses.replace(_workbook_buy(date(2025, 6, 5)), source_sheet=None)
        engine = TaxEngine()
        engine.process_all([_workbook_vest(date(2025, 5, 15)), buy])

        index = build_evidence_index(engine.processed_events, 2025)

        rsu = index.by_path(WORKBOOK, RSU_SHEET)
        no_sheet = index.by_path(WORKBOOK, None)
        assert rsu is not None and no_sheet is not None and rsu.number != no_sheet.number
        assert index.number_for(engine.processed_events[1]) == no_sheet.number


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
    def test_second_pass_reserves_already_cited_pdf(self, fake_rsu_pdfs: Path) -> None:
        events = [_workbook_vest(date(2025, 5, 15)) for _ in range(2)]
        assert attach_confirmations(events, fake_rsu_pdfs) == 1
        assert attach_confirmations(events, fake_rsu_pdfs) == 0
        assert events[1].source_document == WORKBOOK

    def test_matching_pdf_replaces_the_workbook_citation(self, fake_rsu_pdfs: Path) -> None:
        event = _workbook_vest(date(2025, 5, 15))

        assert attach_confirmations([event], fake_rsu_pdfs) == 1

        assert (
            event.source_document
            == (fake_rsu_pdfs / "rsu" / "RSU_Confirmation_2025-05-15_11.pdf").as_posix()
        )
        assert event.source_reference == "Release Confirmation"
        assert (event.source_sheet, event.source_row, event.source_extra_rows) == (None, None, ())
        assert event.evidence is not None
        assert event.evidence.original.document == WORKBOOK
        assert event.evidence.original.sheet == RSU_SHEET
        assert event.evidence.original.rows == (3, 4)
        assert event.evidence.preferred.document == event.source_document

    def test_pdf_with_another_value_is_not_used(
        self, fake_rsu_pdfs: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        event = _workbook_vest(date(2025, 8, 15), shares="21", price="50.01")

        assert attach_confirmations([event], fake_rsu_pdfs) == 0

        assert event.source_document == WORKBOOK
        assert "citing the workbook" in capsys.readouterr().out

    def test_pdf_dated_after_the_event_is_matched(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Confirmation filed on the settlement day, one day after the purchase.
        folder = tmp_path / confirmations.KINDS[EventType.BUY].folder
        folder.mkdir(parents=True)
        (folder / "ESPP_Confirmation_2025-06-06_7.pdf").write_bytes(b"%PDF")
        facts = ConfirmationFacts(date(2025, 6, 5), Decimal("10"), Decimal("40"))
        kind = dataclasses.replace(confirmations.KINDS[EventType.BUY], parse=lambda _p: facts)
        monkeypatch.setitem(confirmations.KINDS, EventType.BUY, kind)
        event = _workbook_buy(date(2025, 6, 5))

        assert attach_confirmations([event], tmp_path) == 1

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


class TestDownloadMissing:
    def test_requests_the_days_after_each_date_too(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        requested: list[set[date]] = []
        monkeypatch.setattr(
            "tax_engine.integrations.etrade.common.download_confirmations",
            lambda **kwargs: requested.append(kwargs["dates"]),
        )
        confirmations.download_missing({EventType.BUY: {date(2025, 6, 30)}}, tmp_path)
        assert date(2025, 6, 30) in requested[0] and date(2025, 7, 1) in requested[0]

    def test_browser_error_is_reported_not_raised(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def fail(**_kwargs: object) -> None:
            raise TimeoutError("Timeout 30000ms exceeded")

        monkeypatch.setattr("tax_engine.integrations.etrade.common.download_confirmations", fail)
        confirmations.download_missing({EventType.VEST: {date(2025, 5, 15)}}, tmp_path)
        assert "cites the workbook rows instead" in capsys.readouterr().out

    def test_closed_confirmation_browser_falls_back_without_login(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        day = date(2025, 5, 15)
        browser = MagicMock()
        page = browser.__enter__.return_value
        page.context.request.get.side_effect = PlaywrightError("Target closed")
        page.is_closed.return_value = True
        monkeypatch.setattr(common, "stockplan_page", lambda *_args, **_kwargs: browser)
        monkeypatch.setattr(
            common,
            "fetch_history",
            lambda *_args, **_kwargs: (
                day,
                {"encryptedEmployeeId": "test"},
                {
                    "confirmation": {
                        "confirmations": [{"confirmationDate": "05/15/2025", "confirmationId": "1"}]
                    }
                },
            ),
        )
        monkeypatch.setattr(etrade_login, "login", lambda _: pytest.fail("Browser was closed"))
        session = tmp_path / "session.json"
        session.touch()
        confirmations.download_missing({EventType.VEST: {day}}, tmp_path, session_file=session)
        page.context.request.get.assert_called_once()
        assert "cites the workbook rows instead" in capsys.readouterr().out

    @pytest.mark.parametrize("retry_expires", [False, True])
    def test_expired_explicit_session_is_renewed_once(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        retry_expires: bool,
    ) -> None:
        session = tmp_path / "session.json"
        session.touch()
        calls = []

        def download(**kwargs: object) -> None:
            assert kwargs["session_file"] == session
            assert kwargs["interactive_relogin"] is False
            calls.append(kwargs["label"])
            if "login" not in calls or retry_expires:
                raise common.SessionError("expired")

        def login(path: Path) -> None:
            assert path == session
            calls.append("login")

        monkeypatch.setattr(common, "download_confirmations", download)
        monkeypatch.setattr(etrade_login, "login", login)
        day = date(2025, 5, 15)
        confirmations.download_missing(
            {EventType.VEST: {day}, EventType.BUY: {day}}, tmp_path, session_file=session
        )
        assert calls[0] == calls[2]
        assert calls.count("login") == 1
        assert len(calls) == (3 if retry_expires else 4)
        assert ("cites the workbook rows instead" in capsys.readouterr().out) is retry_expires
