"""
Tests for the E-Trade download commands: their exit codes, and how they turn
the stock plan API's JSON into orders.xlsx rows and confirmation file names.

No browser is started: a missing session file is detected before Playwright
launches, which is enough to exercise the failure paths.
"""

from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pandas as pd
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from tax_engine.etrade_common import DownloadError, SessionError, run_download
from tax_engine.etrade_download_espp import main as espp_main
from tax_engine.etrade_download_options import main as options_main
from tax_engine.etrade_download_orders import main as orders_main
from tax_engine.etrade_download_orders import merge_with_older_orders, orders_from_api
from tax_engine.etrade_download_rsu import main as rsu_main
from tax_engine.ingestion.orders import load_orders_from_excel
from tax_engine.integrations.etrade import common as etrade_common
from tax_engine.integrations.etrade import download_all
from tax_engine.integrations.etrade import download_orders as etrade_orders
from tax_engine.integrations.etrade import login as etrade_login
from tax_engine.web.imports import download_step


@pytest.fixture()
def no_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(etrade_common, "SESSION_FILE", tmp_path / "missing.json")


class TestRunDownload:
    def test_success_returns_zero(self) -> None:
        assert run_download(lambda: None) == 0

    def test_failure_returns_one_and_reports(self, capsys: pytest.CaptureFixture[str]) -> None:
        def step() -> None:
            raise DownloadError("3 of 5 RSU confirmation(s) could not be downloaded")

        assert run_download(step) == 1
        assert "3 of 5 RSU confirmation(s)" in capsys.readouterr().out


@pytest.mark.usefixtures("no_session")
class TestMissingSession:
    @pytest.mark.parametrize("command", [espp_main, orders_main, rsu_main, options_main])
    def test_each_command_exits_nonzero(
        self, command: object, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert callable(command)
        assert command() == 1
        assert "Please run tax-login" in capsys.readouterr().out

    def test_session_error_is_raised_not_printed(self) -> None:
        with pytest.raises(SessionError):
            etrade_common.download_confirmations(
                benefit_type="RS",
                output_dir=Path("input/rsu"),
                filename_prefix="RSU_Confirmation",
                label="RSU",
            )

    def test_download_all_exits_nonzero(self, capsys: pytest.CaptureFixture[str]) -> None:
        with patch.object(download_all, "login"):
            assert download_all.main() == 1
        out = capsys.readouterr().out
        # No workbook on disk, so the RSU confirmations step runs (and fails) too.
        assert "Completed with 4 failed step(s)" in out
        assert "All tasks completed" not in out


class TestDownloadAll:
    def test_all_steps_succeed(self, capsys: pytest.CaptureFixture[str]) -> None:
        steps = [("A", lambda: None), ("B", lambda: None)]
        with (
            patch.object(download_all, "login"),
            patch.object(download_all, "DOWNLOAD_STEPS", steps),
        ):
            assert download_all.main() == 0
        assert "All tasks completed" in capsys.readouterr().out

    def test_one_failed_step_still_runs_the_rest(self, capsys: pytest.CaptureFixture[str]) -> None:
        ran: list[str] = []

        def fail() -> None:
            ran.append("A")
            raise DownloadError("boom")

        steps = [("A", fail), ("B", lambda: ran.append("B"))]
        with (
            patch.object(download_all, "login"),
            patch.object(download_all, "DOWNLOAD_STEPS", steps),
        ):
            assert download_all.main() == 1
        assert ran == ["A", "B"]
        assert "A failed: boom" in capsys.readouterr().out

    def test_rsu_pdfs_skipped_when_the_workbook_has_releases(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(download_all, "has_rsu_sheet", lambda _path: True)
        monkeypatch.setattr(
            download_all, "download_rsu_confirmations", lambda: pytest.fail("must not download")
        )
        download_all.download_rsu_if_not_in_workbook()

    def test_rsu_pdfs_downloaded_without_the_rsu_sheet(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[bool] = []
        monkeypatch.setattr(download_all, "has_rsu_sheet", lambda _path: False)
        monkeypatch.setattr(download_all, "download_rsu_confirmations", lambda: calls.append(True))
        download_all.download_rsu_if_not_in_workbook()
        assert calls == [True]

    def test_login_failure_exits_nonzero(self) -> None:
        with patch.object(download_all, "login", side_effect=RuntimeError("no browser")):
            assert download_all.main() == 1


class TestMergeWithOlderOrders:
    """A new orders download only covers E-Trade's window; older rows must survive."""

    @staticmethod
    def _row(order_date: str, qty: str = "10") -> dict[str, str]:
        return {
            "Execution Date": order_date,
            "Order Date": order_date,
            "Sold Qty.": qty,
            "Execution Price": "$100.00",
            "Benefit Type": "Restricted Stock",
        }

    def test_without_existing_file_returns_new(self, tmp_path: Path) -> None:
        new = pd.DataFrame([self._row("03/01/2025")])
        merged = merge_with_older_orders(new, tmp_path / "orders.xlsx", date(2024, 1, 1))
        assert merged.equals(new)

    def test_keeps_only_rows_before_window(self, tmp_path: Path) -> None:
        existing_file = tmp_path / "orders.xlsx"
        pd.DataFrame(
            [self._row("06/15/2022"), self._row("12/31/2023"), self._row("02/01/2024")]
        ).to_excel(existing_file, index=False)
        new = pd.DataFrame([self._row("02/01/2024"), self._row("03/01/2025")])

        merged = merge_with_older_orders(new, existing_file, date(2024, 1, 1))

        assert list(merged["Order Date"]) == [
            "06/15/2022",
            "12/31/2023",
            "02/01/2024",
            "03/01/2025",
        ]

    def test_keeps_rows_with_unreadable_order_date(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        existing_file = tmp_path / "orders.xlsx"
        pd.DataFrame([self._row("garbage")]).to_excel(existing_file, index=False)
        new = pd.DataFrame([self._row("03/01/2025")])

        merged = merge_with_older_orders(new, existing_file, date(2024, 1, 1))

        assert list(merged["Order Date"]) == ["garbage", "03/01/2025"]
        assert "unreadable Order Date" in capsys.readouterr().out


class FakePage:
    """Just enough of a Playwright Page for wait_for_relogin."""

    def __init__(self, urls: list[str]) -> None:
        self._urls = urls
        self.url = urls[0]
        self.saved_to: str | None = None
        self.context = self

    def wait_for_timeout(self, _ms: int) -> None:
        if len(self._urls) > 1:
            self._urls.pop(0)
        self.url = self._urls[0]

    def goto(self, url: str) -> None:
        self.url = url

    def wait_for_url(self, predicate: object, timeout: int) -> None:
        assert callable(predicate)
        if not predicate(self.url):
            raise TimeoutError

    def wait_for(self, timeout: int) -> None:
        pass

    def is_visible(self) -> bool:
        return False

    def storage_state(self, path: str) -> None:
        self.saved_to = path


def _ready(page: Any) -> Any:
    return page


class TestWaitForRelogin:
    def test_is_logged_out(self) -> None:
        page: Any = FakePage(["https://us.etrade.com/etx/pxy/login"])
        assert etrade_common.is_logged_out(page)

    def test_resumes_and_saves_session_after_login(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(etrade_common, "RELOGIN_SETTLE_SECONDS", 0)
        page: Any = FakePage(
            [
                "https://us.etrade.com/etx/pxy/login",
                "https://us.etrade.com/etx/pxy/login",
                "https://us.etrade.com/etx/pxy/my-account",
            ]
        )
        etrade_common.wait_for_relogin(page, "orders", _ready)
        assert page.url.endswith("orders")
        assert page.saved_to == str(etrade_common.SESSION_FILE)

    def test_login_landing_on_another_page_opens_section(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(etrade_common, "RELOGIN_SETTLE_SECONDS", 0)
        page: Any = FakePage(
            [
                "https://us.etrade.com/etx/pxy/login",
                "https://us.etrade.com/etx/pxy/portfolios/positions",
            ]
        )
        assert etrade_common.wait_for_login(page, "benefitHistory", _ready, 60)
        assert page.url.endswith("benefitHistory")

    def test_times_out_without_login(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(etrade_common, "RELOGIN_TIMEOUT_SECONDS", 0)
        page: Any = FakePage(["https://us.etrade.com/etx/pxy/login"])
        with pytest.raises(SessionError, match="No login within"):
            etrade_common.wait_for_relogin(page, "orders", _ready)
        assert page.saved_to is None

    def test_wizard_can_cancel_while_waiting_for_login(self) -> None:
        page: Any = FakePage(["https://us.etrade.com/etx/pxy/login"])
        checkpoint = Mock(side_effect=[None, etrade_common.DownloadCancelled()])

        with pytest.raises(etrade_common.DownloadCancelled):
            etrade_common.wait_for_login(page, "benefitHistory", _ready, 60, checkpoint=checkpoint)

        assert checkpoint.call_count == 2
        assert page.saved_to is None


def _order(
    trade_id: int,
    fills: list[tuple[str, str, str]],
    *,
    plan_type: str = "R",
    created: str = "08/16/2023 04:23:14",
    shares: str = "77.0",
    price: str = "45.49",
) -> dict[str, Any]:
    """An orders API entry, trimmed to the fields we read; fills are (timestamp, qty, price)."""
    history: list[dict[str, Any]] = [
        {
            "dateTime": "20230816042314",
            "saleQty": shares,
            "price": "MKT",
            "transaction": "Order Placed",
        }
    ]
    history += [
        {"dateTime": ts, "saleQty": qty, "price": p, "transaction": "Order Executed"}
        for ts, qty, p in fills
    ]
    return {
        "tradeId": str(trade_id),
        "planType": plan_type,
        "transType": "RS STC",
        "status": "Settled",
        "createdDate": created,
        "numberOfShares": shares,
        "executedPrice": price,
        "orderHistory": history,
    }


class TestOrdersFromApi:
    def test_reads_execution_date_from_history(self) -> None:
        rows = orders_from_api(
            [_order(1, [("20230817093000", "77.0", "45.49")], created="08/16/2023 04:23:14")]
        )
        assert rows == [
            {
                "Execution Date": "08/17/2023",
                "Order Date": "08/16/2023",
                "Sold Qty.": "77",
                "Execution Price": "$45.49",
                "Benefit Type": "Restricted Stock",
            }
        ]

    def test_keeps_unrounded_average_price_and_sums_fills(self) -> None:
        order = _order(
            2,
            [("20241210093000", "100.0", "57.915"), ("20241210093001", "68.0", "57.905")],
            shares="168.0",
            price="57.911667",
        )
        (row,) = orders_from_api([order])
        assert row["Sold Qty."] == "168"
        assert row["Execution Price"] == "$57.911667"

    def test_fractional_quantity_is_written_without_exponent(self) -> None:
        (row,) = orders_from_api(
            [_order(3, [("20250101093000", "0.0001", "50")], shares="0.0001", price="50.0")]
        )
        assert row["Sold Qty."] == "0.0001"
        assert row["Execution Price"] == "$50"

    @pytest.mark.parametrize(
        ("plan_type", "benefit"),
        [
            ("R", "Restricted Stock"),
            ("S", "Restricted Stock"),
            ("P", "ESPP"),
            ("G", "Stock Options"),
        ],
    )
    def test_maps_plan_type(self, plan_type: str, benefit: str) -> None:
        (row,) = orders_from_api(
            [_order(4, [("20230816093000", "77.0", "45.49")], plan_type=plan_type)]
        )
        assert row["Benefit Type"] == benefit

    def test_unknown_plan_type_fails(self) -> None:
        with pytest.raises(DownloadError, match="unknown plan type 'X'"):
            orders_from_api([_order(5, [("20230816093000", "77.0", "45.49")], plan_type="X")])

    @pytest.mark.parametrize(("status", "price"), [("Canceled", "--"), ("Open", "0.0")])
    def test_skips_orders_that_never_executed(self, status: str, price: str) -> None:
        order = _order(6, [], price=price)
        order["status"] = status
        assert orders_from_api([order]) == []

    def test_settled_order_without_history_stops_download(self) -> None:
        valid = _order(5, [("20230816093000", "77.0", "45.49")])
        settled = _order(6, [], price="--")
        del settled["orderHistory"]
        with pytest.raises(DownloadError, match="order 6: no executions.*Settled"):
            orders_from_api([valid, settled])

    def test_execution_price_without_recognized_fills_stops_download(self) -> None:
        order = _order(6, [])
        order["status"] = "Canceled"
        with pytest.raises(DownloadError, match="order 6: no executions.*45.49"):
            orders_from_api([order])

    def test_fills_on_several_days_use_the_first_and_warn(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        order = _order(7, [("20230818100000", "40.0", "45"), ("20230817100000", "37.0", "46")])
        (row,) = orders_from_api([order])
        assert row["Execution Date"] == "08/17/2023"
        assert "several dates" in capsys.readouterr().out

    def test_unreadable_price_fails(self) -> None:
        with pytest.raises(DownloadError, match="execution price"):
            orders_from_api([_order(8, [("20230816093000", "77.0", "?")], price="None")])

    def test_sorted_newest_first(self) -> None:
        rows = orders_from_api(
            [
                _order(9, [("20210203093000", "1", "1")], created="02/03/2021 04:00:00"),
                _order(10, [("20251210093000", "1", "1")], created="12/10/2025 04:00:00"),
            ]
        )
        assert [r["Execution Date"] for r in rows] == ["12/10/2025", "02/03/2021"]


class TestConfirmationFiles:
    def test_names_files_by_date_and_id(self) -> None:
        files = etrade_common.confirmation_files(
            [{"confirmationDate": "11/15/2021", "confirmationId": "55508531"}],
            "RSU_Confirmation",
        )
        assert files == [
            ("55508531", date(2021, 11, 15), "RSU_Confirmation_2021-11-15_55508531.pdf")
        ]

    def test_unreadable_entry_fails(self) -> None:
        with pytest.raises(DownloadError, match="unreadable confirmation entry"):
            etrade_common.confirmation_files(
                [{"confirmationDate": "11/15/2021", "confirmationId": None}], "RSU_Confirmation"
            )

    def test_pdf_url_uses_the_id_parameter_of_each_type(self) -> None:
        assert etrade_common.pdf_url("RS", "EID", "1").endswith(
            "/getReleaseConfirmation.pdf?eId=EID&cId=1"
        )
        assert etrade_common.pdf_url("G", "EID", "2").endswith(
            "/getExerciseConfirmation.pdf?eId=EID&tId=2"
        )

    def test_unlisted_files_finds_timestamp_named_downloads(self, tmp_path: Path) -> None:
        listed = tmp_path / "Options_Confirmation_2024-05-16_82326069.pdf"
        stray = tmp_path / "Options_Confirmation_2024-05-16_1775591968.pdf"
        for path in (listed, stray, tmp_path / "notes.pdf"):
            path.write_bytes(b"%PDF")
        assert etrade_common.unlisted_files(tmp_path, "Options_Confirmation", {"82326069"}) == [
            stray
        ]

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("1/1/2021", date(2021, 1, 1)), ("01/1/2026", date(2026, 1, 1)), ("", None), (None, None)],
    )
    def test_parse_api_date(self, raw: object, expected: date | None) -> None:
        assert etrade_common.parse_api_date(raw) == expected


@pytest.mark.parametrize("listing", [{"list": [], "count": 0}, {"count": 0}])
def test_wizard_orders_step_accepts_explicitly_empty_history(tmp_path: Path, listing: dict) -> None:
    with (
        patch.object(etrade_orders, "stockplan_page"),
        patch.object(
            etrade_orders,
            "fetch_history",
            return_value=(
                date(2025, 1, 1),
                {},
                {
                    "pse": listing,
                },
            ),
        ),
    ):
        assert download_step("orders", tmp_path, tmp_path / "session.json", lambda *_: None) == 0
        with pytest.raises(DownloadError, match="no executed orders"):
            etrade_orders.download_orders(tmp_path / "orders.xlsx")
    assert list(tmp_path.iterdir()) == []


def test_wizard_orders_step_rejects_missing_history(tmp_path: Path) -> None:
    with (
        patch.object(etrade_orders, "stockplan_page"),
        patch.object(etrade_orders, "fetch_history", return_value=(date(2025, 1, 1), {}, {})),
        pytest.raises(DownloadError, match="no executed orders"),
    ):
        download_step("orders", tmp_path, tmp_path / "session.json", lambda *_: None)


@pytest.mark.parametrize("has_new_orders", [True, False])
def test_wizard_orders_step_preserves_only_archive_rows_outside_download_window(
    tmp_path: Path, has_new_orders: bool
) -> None:
    input_dir = tmp_path / "personal"
    archive = input_dir / "orders" / "orders.xlsx"
    archive.parent.mkdir(parents=True)
    pd.DataFrame({"Order Date": ["08/01/2023", "unreadable", "01/01/2024"]}).to_excel(
        archive, index=False
    )
    original = archive.read_bytes()
    inbox = tmp_path / "staging"
    new = _order(1, [("20250105093000", "77.0", "45.49")], created="01/05/2025 04:23:14")
    records = [new] if has_new_orders else []
    with (
        patch.object(etrade_orders, "stockplan_page"),
        patch.object(
            etrade_orders,
            "fetch_history",
            return_value=(date(2024, 1, 1), {}, {"pse": {"list": records, "count": len(records)}}),
        ),
    ):
        assert download_step(
            "orders", inbox, tmp_path / "session.json", lambda *_: None, input_dir=input_dir
        ) == len(records)
    staged = pd.read_excel(inbox / "orders" / "orders.xlsx")
    assert list(staged["Order Date"]) == ["08/01/2023", "unreadable"] + (
        ["01/05/2025"] if has_new_orders else []
    )
    assert archive.read_bytes() == original


def test_wizard_does_not_keep_an_iso_dated_archive_sale_inside_download_window(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "personal" / "orders" / "orders.xlsx"
    archive.parent.mkdir(parents=True)
    new = _order(1, [("20250105093000", "77.0", "45.49")], created="01/05/2025 04:23:14")
    rows = orders_from_api([new])
    rows[0].update({"Order Date": "2025-01-05", "Execution Date": "2025-01-05"})
    pd.DataFrame(rows).to_excel(archive, index=False)
    assert [sale.event_date for sale in load_orders_from_excel(archive)] == [date(2025, 1, 5)]

    inbox = tmp_path / "staging"
    with (
        patch.object(etrade_orders, "stockplan_page"),
        patch.object(
            etrade_orders,
            "fetch_history",
            return_value=(date(2024, 1, 1), {}, {"pse": {"list": [new], "count": 1}}),
        ),
    ):
        download_step(
            "orders",
            inbox,
            tmp_path / "session.json",
            lambda *_: None,
            input_dir=archive.parents[1],
        )

    sales = load_orders_from_excel(inbox / "orders" / "orders.xlsx")
    assert [sale.event_date for sale in sales] == [date(2025, 1, 5)]


def test_stockplan_account_is_available_with_no_confirmations(tmp_path: Path) -> None:
    session = tmp_path / "session.json"
    with (
        patch.object(etrade_common, "stockplan_page") as browser,
        patch.object(
            etrade_common,
            "fetch_history",
            return_value=(date(2025, 1, 1), {"encryptedEmployeeId": "account-a"}, {}),
        ) as history,
    ):
        assert etrade_common.stockplan_account(session) == "account-a"
    assert browser.call_args.kwargs["session_file"] == session
    assert history.call_args.kwargs["api_path"] == etrade_common.CONFIRMATIONS_API


def _two_confirmations() -> tuple[date, dict[str, str], dict[str, Any]]:
    """What fetch_history returns for two RSU confirmations on 2025-05-15."""
    data = {
        "confirmation": {
            "confirmations": [
                {"confirmationDate": "05/15/2025", "confirmationId": str(i)} for i in (1, 2)
            ]
        }
    }
    return date(2025, 1, 1), {"encryptedEmployeeId": "test"}, data


@pytest.mark.parametrize("timeouts", [1, 3])
def test_pdf_timeout_retries_and_continues(tmp_path: Path, timeouts: int) -> None:
    history = _two_confirmations()
    response = Mock(ok=True)
    response.body.return_value = b"%PDF-test"
    with (
        patch.object(etrade_common, "stockplan_page") as browser,
        patch.object(etrade_common, "fetch_history", return_value=history),
        patch.object(etrade_common, "REQUEST_DELAY_SECONDS", 0),
    ):
        page = browser.return_value.__enter__.return_value
        page.is_closed.return_value = False
        get = page.context.request.get
        get.side_effect = [PlaywrightTimeout("timeout") for _ in range(timeouts)] + [
            response,
            response,
        ]

        def download() -> list[Path]:
            return etrade_common.download_confirmations(
                benefit_type="RS", output_dir=tmp_path, filename_prefix="RSU", label="RSU"
            )

        if timeouts == 3:
            with pytest.raises(DownloadError, match="1 of 2"):
                download()
            assert not (tmp_path / "RSU_2025-05-15_1.pdf").exists()
        else:
            assert len(download()) == 2
            assert (tmp_path / "RSU_2025-05-15_1.pdf").exists()
        assert (tmp_path / "RSU_2025-05-15_2.pdf").read_bytes() == b"%PDF-test"


def test_browser_close_stops_pdf_retries_and_remaining_files(tmp_path: Path) -> None:
    history = _two_confirmations()
    with (
        patch.object(etrade_common, "stockplan_page") as browser,
        patch.object(etrade_common, "fetch_history", return_value=history),
    ):
        page = browser.return_value.__enter__.return_value
        page.is_closed.return_value = True
        page.context.request.get.side_effect = PlaywrightError("closed")
        with pytest.raises(SessionError, match="Browser closed"):
            etrade_common.download_confirmations(
                benefit_type="RS", output_dir=tmp_path, filename_prefix="RSU", label="RSU"
            )
        page.context.request.get.assert_called_once()
        page.wait_for_timeout.assert_not_called()


class FakeLoginBrowser:
    """Stands in for sync_playwright() in etrade_login: records how the context is made."""

    def __init__(self, logs_in: bool) -> None:
        self.logs_in = logs_in
        self.context_kwargs: dict[str, Any] = {}
        self.saved_to: str | None = None

    # sync_playwright() context manager and p.chromium.launch()
    def __call__(self) -> "FakeLoginBrowser":
        return self

    def __enter__(self) -> "FakeLoginBrowser":
        self.chromium = self
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def launch(self, **_: object) -> "FakeLoginBrowser":
        return self

    def new_context(self, **kwargs: Any) -> "FakeLoginBrowser":
        self.context_kwargs = kwargs
        return self

    def add_init_script(self, _script: str) -> None:
        pass

    def new_page(self) -> "FakeLoginBrowser":
        return self

    def goto(self, _url: str) -> None:
        pass

    def get_by_role(self, role: str, *, name: str, exact: bool) -> "FakeLoginBrowser":
        assert (role, name, exact) == ("button", "Download", True)
        return self

    def wait_for(self, *, state: str, timeout: int) -> None:
        assert state == "visible"
        if not self.logs_in:
            raise PlaywrightTimeout("not ready")

    def storage_state(self, path: str) -> None:
        self.saved_to = path

    def close(self) -> None:
        pass


class TestLogin:
    @pytest.fixture()
    def session(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
        monkeypatch.setattr("tax_engine.integrations.etrade.login.time.sleep", lambda _s: None)
        path = tmp_path / "etrade_session.json"
        path.write_text("{}")  # an old, possibly flagged session
        monkeypatch.setattr("tax_engine.integrations.etrade.login.SESSION_FILE", path)
        monkeypatch.setattr(
            etrade_login,
            "wait_for_login",
            lambda page, _section, _ready, _timeout, *, checkpoint=None: page.logs_in,
        )
        return path

    def test_starts_without_the_saved_session(
        self, monkeypatch: pytest.MonkeyPatch, session: Path
    ) -> None:
        fake = FakeLoginBrowser(logs_in=True)
        monkeypatch.setattr(etrade_login, "sync_playwright", fake)

        assert etrade_login.main() == 0

        assert "storage_state" not in fake.context_kwargs
        assert fake.saved_to == str(session)

    def test_timeout_fails_and_keeps_the_session_file(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        session: Path,
    ) -> None:
        fake = FakeLoginBrowser(logs_in=False)
        monkeypatch.setattr(etrade_login, "sync_playwright", fake)

        assert etrade_login.main() == 1

        assert "No login within" in capsys.readouterr().out
        assert fake.saved_to is None
        assert session.read_text() == "{}"
